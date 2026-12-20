"""TTY-aware, token-safe terminal formatting for HANDSHK."""

from __future__ import annotations

import os
import shutil
import sys
import textwrap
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


def _truncate(text: str, width: int) -> str:
    if width <= 1:
        return text[: max(0, width)]
    if len(text) <= width:
        return text
    return text[: width - 1] + "~"


def _board_columns(tasks: list[dict[str, Any]]) -> list[tuple[str, str, list[dict[str, Any]]]]:
    ready: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    active: list[dict[str, Any]] = []
    done: list[dict[str, Any]] = []
    for t in tasks:
        if t["status"] == "done":
            done.append(t)
        elif t["status"] == "in_progress":
            active.append(t)
        elif t.get("open_blockers"):
            blocked.append(t)
        else:
            ready.append(t)
    return [
        ("READY", "open", ready),
        ("BLOCKED", "blocked", blocked),
        ("IN PROGRESS", "in_progress", active),
        ("DONE", "done", done),
    ]


def _card_lines(task: dict[str, Any], inner_w: int) -> list[str]:
    top = _truncate(f"{task['id']} p{task['priority']}", inner_w)
    title = textwrap.wrap(task["title"], width=max(8, inner_w))[:2] or [""]
    lines = [top, *(_truncate(ln, inner_w) for ln in title)]
    if task.get("owner") and task["status"] == "in_progress":
        lines.append(_truncate(f"@{task['owner']}", inner_w))
    elif task.get("open_blockers"):
        lines.append(_truncate("wait:" + ",".join(task["open_blockers"]), inner_w))
    elif task["status"] == "done" and task.get("commit_ref"):
        lines.append(_truncate(task["commit_ref"], inner_w))
    return lines


def format_board(
    tasks: list[dict[str, Any]],
    unread: list[dict[str, Any]],
    counts: dict[str, int],
    pal: Palette,
    term_width: int | None = None,
) -> str:
    """Render a responsive 4-column Kanban board in the terminal."""
    width = term_width if term_width is not None else shutil.get_terminal_size((100, 24)).columns
    cols = _board_columns(tasks)
    header_stats = (
        f"ready:{counts['ready']}  active:{counts['in_progress']}  "
        f"open:{counts['open']}  done:{counts['done']}  unread:{counts['unread']}"
    )
    out = [f"{pal.bold('HANDSHK')}  {pal.dim(header_stats)}"]

    # Stacked fallback for narrow terminals.
    if width < 68:
        for label, style_key, items in cols:
            if style_key == "done":
                tag = pal.ok(f"{label} ({len(items)})")
            elif style_key == "blocked":
                tag = pal.warn(f"{label} ({len(items)})")
            else:
                tag = pal.bold(f"{label} ({len(items)})")
            out.append(tag)
            if not items:
                out.append(pal.dim("  (empty)"))
            else:
                for t in items[:6]:
                    out.append(format_task_line(t, pal))
    else:
        n_cols = len(cols)
        # Borders: +-(inner)-+-(inner)-+-(inner)-+-(inner)-+ => n_cols + 1 pipes
        usable = min(width, 132)
        col_w = max(14, (usable - (n_cols + 1)) // n_cols)
        inner_w = col_w - 2

        top_border = "+" + "+".join("-" * col_w for _ in cols) + "+"
        sep_border = "+" + "+".join("-" * col_w for _ in cols) + "+"

        headers = []
        for label, style_key, items in cols:
            raw = f"{label} ({len(items)})"
            padded = _truncate(raw, inner_w).center(inner_w)
            if style_key == "done":
                padded = pal.ok(padded)
            elif style_key == "blocked":
                padded = pal.warn(padded)
            else:
                padded = pal.bold(padded)
            headers.append(f" {padded} ")

        col_cells: list[list[str]] = []
        for _, style_key, items in cols:
            lines: list[str] = []
            if not items:
                lines.append(pal.dim("(empty)".ljust(inner_w)))
            else:
                for idx, t in enumerate(items[:5]):
                    if idx > 0:
                        lines.append(pal.dim("-" * inner_w))
                    for ln in _card_lines(t, inner_w):
                        padded = ln.ljust(inner_w)
                        if ln.startswith(t["id"] + " "):
                            padded = pal.bold(padded)
                        elif ln.startswith("wait:") or ln.startswith("@"):
                            padded = pal.dim(padded)
                        lines.append(padded)
                if len(items) > 5:
                    lines.append(pal.dim(f"+{len(items) - 5} more".ljust(inner_w)))
            col_cells.append(lines)

        height = max(len(c) for c in col_cells)
        out.append(pal.dim(top_border))
        out.append("|" + "|".join(headers) + "|")
        out.append(pal.dim(sep_border))
        for row_idx in range(height):
            row_parts = []
            for c_idx in range(n_cols):
                if row_idx < len(col_cells[c_idx]):
                    row_parts.append(f" {col_cells[c_idx][row_idx]} ")
                else:
                    row_parts.append(" " * col_w)
            out.append("|" + "|".join(row_parts) + "|")
        out.append(pal.dim(top_border))

    if unread:
        out.append(pal.bold("MAILBOX:"))
        out.extend(format_message_line(m, pal) for m in unread)
    if pal.enabled:
        out.append(pal.dim("Tip: run 'handshk ui' for interactive mode (keys + mouse)."))
    return "\n".join(out)
