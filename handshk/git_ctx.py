"""Bounded git helpers so agents share diffs instead of full files."""

from __future__ import annotations

import subprocess
from pathlib import Path


def _run_git(cwd: Path, args: list[str]) -> str | None:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def head_short(cwd: Path) -> str:
    """Return short HEAD commit hash, or empty string outside a git repo."""
    return _run_git(cwd, ["rev-parse", "--short", "HEAD"]) or ""


def diff_summary(cwd: Path, max_lines: int = 20) -> str:
    """Return compact summary of staged, unstaged, and untracked changes without double counting."""
    status = _run_git(cwd, ["status", "--short"])
    if status is None:
        return ""
    if not status:
        return "clean"

    lines: list[str] = []
    if head_short(cwd):
        tracked = _run_git(cwd, ["diff", "HEAD", "--stat"]) or ""
    else:
        tracked = _run_git(cwd, ["diff", "--cached", "--stat"]) or ""
    if tracked:
        lines.extend(tracked.splitlines())

    untracked = _run_git(cwd, ["ls-files", "--others", "--exclude-standard"]) or ""
    for path in untracked.splitlines():
        if path:
            lines.append(f"?? {path}")

    if not lines:
        lines = status.splitlines()

    if len(lines) > max_lines:
        return "\n".join([*lines[:max_lines], f"... (+{len(lines) - max_lines} more)"])
    return "\n".join(lines)


def worktree_repo(root: Path) -> Path | None:
    """Identify a worktree by its common Git directory, only at its top level."""
    top = _run_git(root, ["rev-parse", "--show-toplevel"])
    if not top or Path(top).resolve() != root:
        return None
    common = _run_git(root, ["rev-parse", "--git-common-dir"])
    return (root / common).resolve() if common else None


def branch_name(root: Path) -> str:
    return _run_git(root, ["symbolic-ref", "--short", "-q", "HEAD"]) or ""


def commit_exists(cwd: Path, rev: str) -> bool:
    """Return True if rev resolves to a commit object in cwd's git repository."""
    ref = (rev or "").strip()
    if not ref or ref.startswith("-"):
        return False
    return _run_git(cwd, ["cat-file", "-t", ref]) == "commit"


def changes_since(cwd: Path, rev: str, max_lines: int = 8) -> dict[str, object]:
    """Return bounded summary of commits/files changed since rev, flagging missing commits."""
    ref = (rev or "").strip()
    cur = head_short(cwd)
    if not ref or not commit_exists(cwd, ref):
        return {
            "base": ref,
            "current": cur,
            "exists": False,
            "files": [],
            "summary": "",
            "truncated": False,
        }
    cap = max(1, max_lines)
    raw_files = _run_git(cwd, ["diff", "--name-only", ref, "HEAD"]) or ""
    all_files = [ln.strip() for ln in raw_files.splitlines() if ln.strip()]
    stat = _run_git(cwd, ["diff", "--stat", ref, "HEAD"]) or ""
    stat_lines = [ln for ln in stat.splitlines() if ln.strip()]
    truncated = len(all_files) > cap or len(stat_lines) > cap
    return {
        "base": ref,
        "current": cur,
        "exists": True,
        "files": all_files[:cap],
        "summary": "\n".join(stat_lines[:cap]),
        "truncated": truncated,
    }
