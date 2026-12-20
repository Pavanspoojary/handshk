"""TTY-aware, token-safe terminal formatting for HANDSHK."""

from __future__ import annotations

import os
import sys
from typing import Any

_CODES = {
    "reset": "\033[0m",
    "bold": "\033[1m",
    "dim": "\033[2m",
    "red": "\033[31m",
    "green": "\033[32m",
    "yellow": "\033[33m",
    "cyan": "\033[36m",
}


class Palette:
    """Emits ANSI styling only on interactive TTYs without NO_COLOR."""

    def __init__(self, force_no_color: bool = False) -> None:
        self.enabled = (
            not force_no_color
            and not os.environ.get("NO_COLOR")
            and sys.stdout.isatty()
        )

    def _wrap(self, text: str, *styles: str) -> str:
        if not self.enabled or not styles:
            return text
        prefix = "".join(_CODES[s] for s in styles)
        return f"{prefix}{text}{_CODES['reset']}"

    def bold(self, text: str) -> str:
        return self._wrap(text, "bold")

    def dim(self, text: str) -> str:
        return self._wrap(text, "dim")

    def status(self, status: str) -> str:
        if status == "done":
            return self._wrap(status, "green")
        if status == "in_progress":
            return self._wrap(status, "cyan", "bold")
        if status == "blocked":
            return self._wrap(status, "yellow")
        return self._wrap(status, "dim")

    def priority(self, prio: int) -> str:
        tag = f"p{prio}"
        if prio == 1:
            return self._wrap(tag, "red", "bold")
        if prio == 3:
            return self._wrap(tag, "dim")
        return tag

    def ok(self, text: str) -> str:
        return self._wrap(text, "green")

    def warn(self, text: str) -> str:
        return self._wrap(text, "yellow")


def format_task_line(task: dict[str, Any], pal: Palette, indent: str = "  ") -> str:
    owner = f" {pal.dim('@' + task['owner'])}" if task.get("owner") else ""
    blockers = (
        f" {pal.warn('[blocked: ' + ','.join(task['open_blockers']) + ']')}"
        if task.get("open_blockers")
        else ""
    )
    tid = pal.bold(task["id"])
    prio = pal.priority(task["priority"])
    st = pal.status(task["status"])
    return f"{indent}{tid} [{prio}] {st}{owner}: {task['title']}{blockers}"


def format_message_line(msg: dict[str, Any], pal: Palette, indent: str = "  ") -> str:
    ref = f" ({msg['task_id']})" if msg.get("task_id") else ""
    read_tag = f" {pal.dim('[read]')}" if msg.get("read_at") else ""
    kind_text = f"[{msg['kind']}]"
    kind = pal.warn(kind_text) if msg["kind"] in ("handoff", "question", "review") else pal.dim(kind_text)
    header = f"#{msg['id']} {kind}{read_tag} {msg['sender']}->{msg['recipient']}{ref}"
    return f"{indent}{header}: {msg['body']}"


def format_prime(brief: dict[str, Any], diff: str, pal: Palette) -> str:
    c = brief["counts"]
    summary = (
        f"ready:{c['ready']} active:{c['in_progress']} open:{c['open']} "
        f"done:{c['done']} unread:{c['unread']}"
    )
    lines = [f"{pal.bold('HANDSHK')} | {summary}"]
    if brief["active"]:
        lines.append(pal.bold("ACTIVE:"))
        lines.extend(format_task_line(t, pal) for t in brief["active"])
    if brief["ready"]:
        lines.append(pal.bold("READY:"))
        lines.extend(format_task_line(t, pal) for t in brief["ready"])
    if brief["unread"]:
        lines.append(pal.bold("UNREAD:"))
        lines.extend(format_message_line(m, pal) for m in brief["unread"])
    if brief["recent_done"]:
        lines.append(pal.bold("RECENT DONE:"))
        for t in brief["recent_done"]:
            sha = f" {pal.dim('[' + t['commit_ref'] + ']')}" if t.get("commit_ref") else ""
            body = t["summary"].replace("\n", " ")[:140]
            lines.append(f"  {pal.bold(t['id'])}{sha}: {t['title']} -- {body}")
    if diff:
        lines.append(pal.bold("DIFF:"))
        for line in diff.splitlines():
            lines.append(f"  {pal.dim(line)}")
    return "\n".join(lines)


def format_task_detail(task: dict[str, Any], pal: Palette) -> str:
    lines = [
        f"{pal.bold(task['id'])}  [{pal.priority(task['priority'])}]  {pal.status(task['status'])}",
        f"Title:      {task['title']}",
    ]
    if task.get("owner"):
        lines.append(f"Owner:      {task['owner']}")
    if task.get("spec"):
        lines.append(f"Spec:       {task['spec']}")
    if task.get("blocked_by"):
        open_set = set(task.get("open_blockers") or [])
        parts = [
            f"{b}*" if b in open_set else b for b in task["blocked_by"]
        ]
        lines.append(f"Blocked by: {', '.join(parts)}")
    if task.get("blocks"):
        lines.append(f"Blocks:     {', '.join(task['blocks'])}")
    if task.get("summary"):
        lines.append(f"Summary:    {task['summary']}")
    if task.get("files"):
        lines.append(f"Files:      {', '.join(task['files'])}")
    if task.get("commit_ref"):
        lines.append(f"Commit:     {task['commit_ref']}")
    if task.get("messages"):
        lines.append(pal.bold("Messages:"))
        lines.extend(format_message_line(m, pal) for m in task["messages"])
    return "\n".join(lines)


def format_log(tasks: list[dict[str, Any]], pal: Palette) -> str:
    if not tasks:
        return "No completed tasks yet."
    lines = []
    for t in tasks:
        sha = f" {pal.dim('[' + t['commit_ref'] + ']')}" if t.get("commit_ref") else ""
        files = f" {pal.dim('(' + ', '.join(t['files']) + ')')}" if t.get("files") else ""
        body = t["summary"].replace("\n", " ")[:160]
        lines.append(f"{pal.bold(t['id'])}{sha}  {t['title']}{files}\n  {pal.dim(body)}")
    return "\n".join(lines)
