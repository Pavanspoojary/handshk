"""Lightweight, opt-out auto-updater for HANDSHK."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from . import __version__

REGISTRY_URL = "https://registry.npmjs.org/handshk/latest"
CHECK_INTERVAL_SECONDS = 24 * 60 * 60
REQUEST_TIMEOUT_SECONDS = 2.0
INSTALL_TIMEOUT_SECONDS = 60.0

_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)")


def parse_version(raw: str) -> tuple[int, int, int] | None:
    """Parse leading X.Y.Z semver tuple from a version string."""
    match = _SEMVER_RE.match(raw.strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def is_newer(remote: str, current: str) -> bool:
    """Return True if remote semver is strictly newer than current."""
    r = parse_version(remote)
    c = parse_version(current)
    return bool(r and c and r > c)


def _cache_path() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return base / "handshk" / "update-check.json"


def _read_cache(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cache(path: Path, payload: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass


def fetch_latest_version(
    url: str = REGISTRY_URL,
    timeout: float = REQUEST_TIMEOUT_SECONDS,
) -> str | None:
    """Fetch latest published version string from npm registry."""
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": f"handshk/{__version__}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
            ver = data.get("version")
            return str(ver) if isinstance(ver, str) and parse_version(ver) else None
    except (OSError, ValueError, urllib.error.URLError):
        return None


def _detect_install_mode(repo_root: Path) -> str:
    parts = set(repo_root.parts)
    if "node_modules" in parts:
        return "npm"
    if (repo_root / ".git").exists():
        return "git"
    return "other"


def _apply_update(
    mode: str,
    repo_root: Path,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[bool, str]:
    """Apply update for npm or clean git checkout. Returns (updated, message)."""
    if mode == "npm":
        npm = shutil.which("npm")
        if not npm:
            return False, "npm not found on PATH"
        res = run_cmd(
            [npm, "install", "-g", "handshk@latest"],
            capture_output=True,
            text=True,
            timeout=INSTALL_TIMEOUT_SECONDS,
        )
        if res.returncode == 0:
            return True, "updated via npm"
        return False, (res.stderr or res.stdout or "npm update failed").strip().splitlines()[-1]

    if mode == "git":
        git = shutil.which("git")
        if not git:
            return False, "git not found on PATH"
        status = run_cmd(
            [git, "-C", str(repo_root), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if status.returncode != 0:
            return False, "git status failed"
        if status.stdout.strip():
            return False, "skipped git pull (working tree has local changes)"
        pull = run_cmd(
            [git, "-C", str(repo_root), "pull", "--ff-only"],
            capture_output=True,
            text=True,
            timeout=INSTALL_TIMEOUT_SECONDS,
        )
        if pull.returncode == 0:
            return True, "updated via git pull --ff-only"
        return False, (pull.stderr or pull.stdout or "git pull failed").strip().splitlines()[-1]

    return False, "run: npm install -g handshk@latest"


def maybe_auto_update(
    repo_root: Path,
    current_version: str = __version__,
    *,
    cache_path: Path | None = None,
    interval_seconds: int = CHECK_INTERVAL_SECONDS,
    fetcher: Callable[[], str | None] = fetch_latest_version,
    run_cmd: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    now_fn: Callable[[], float] = time.time,
    err_stream: Any = None,
) -> dict[str, Any]:
    """Check once per interval and auto-update when a newer release exists.

    Respects HANDSHK_NO_UPDATE=1 and CI env vars. Never raises.
    """
    stream = err_stream if err_stream is not None else sys.stderr
    if os.environ.get("HANDSHK_NO_UPDATE") in ("1", "true", "yes"):
        return {"status": "disabled"}
    if os.environ.get("CI") in ("1", "true"):
        return {"status": "ci"}

    cpath = cache_path or _cache_path()
    now = now_fn()
    cache = _read_cache(cpath)
    last_checked = float(cache.get("last_checked", 0) or 0)
    if last_checked > 0 and now - last_checked < interval_seconds:
        return {"status": "cached", "latest": cache.get("latest")}

    latest = fetcher()
    _write_cache(cpath, {"last_checked": now, "latest": latest or cache.get("latest")})
    if not latest:
        return {"status": "offline"}

    if not is_newer(latest, current_version):
        return {"status": "up_to_date", "latest": latest}

    mode = _detect_install_mode(repo_root)
    try:
        updated, note = _apply_update(mode, repo_root, run_cmd=run_cmd)
    except (OSError, subprocess.SubprocessError) as exc:
        updated, note = False, str(exc)

    if updated:
        print(
            f"handshk: auto-updated {current_version} -> {latest} ({note})",
            file=stream,
        )
        return {"status": "updated", "from": current_version, "to": latest, "note": note}

    print(
        f"handshk: update available {current_version} -> {latest} ({note})",
        file=stream,
    )
    return {"status": "available", "from": current_version, "to": latest, "note": note}
