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
