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
    """Return compact git diff --stat output capped at max_lines."""
    out = _run_git(cwd, ["diff", "--stat"])
    if out is None:
        return ""
    if not out:
        status = _run_git(cwd, ["status", "--short"]) or ""
        if not status:
            return "clean"
        lines = status.splitlines()
        head = lines[:max_lines]
        if len(lines) > max_lines:
            head.append(f"... (+{len(lines) - max_lines} more)")
        return "\n".join(head)
    lines = out.splitlines()
    if len(lines) > max_lines:
        return "\n".join([*lines[:max_lines], f"... (+{len(lines) - max_lines} more)"])
    return "\n".join(lines)
