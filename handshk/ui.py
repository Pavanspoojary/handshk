"""TTY-aware, token-safe terminal formatting for HANDSHK."""

from __future__ import annotations

import os
import shutil
import sys
from typing import Any

from .board import compute_column_widths as _allocate_column_widths, group_tasks, layout

_CODES = {
    "reset": "\033[0m",
    "bold": "\033[1m",
    "dim": "\033[2m",
    "red": "\033[31m",
    "green": "\033[32m",
    "yellow": "\033[33m",
    "cyan": "\033[36m",
    "magenta": "\033[35m",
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
            return self._wrap(status, "magenta", "bold")
        if status == "blocked":
            return self._wrap(status, "red")
        if status == "open":
            return self._wrap(status, "cyan")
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


def format_decision_line(dec: dict[str, Any], pal: Palette, indent: str = "  ") -> str:
    ref = f" ({dec['task_id']})" if dec.get("task_id") else ""
    sha = f" {pal.dim('[' + dec['commit_ref'] + ']')}" if dec.get("commit_ref") else ""
    src = f" {pal.dim('[' + dec['source'] + ']')}" if dec.get("source") else ""
    rat = str(dec.get("rationale", "")).replace("\n", " ")[:120]
    return f"{indent}d#{dec['id']}{src}{sha}{ref}: {dec['title']} -- {pal.dim(rat)}"


def format_review_line(rev: dict[str, Any], pal: Palette, indent: str = "  ") -> str:
    status_tag = f"[{rev['status']}]"
    styled = pal.warn(status_tag) if rev["status"] == "pending" else pal.ok(status_tag)
    title = f" {rev['task_title']}" if rev.get("task_title") else ""
    note = f": {rev['note']}" if rev.get("note") else ""
    return f"{indent}#{rev['id']} {styled} {rev['task_id']}{title} ({rev['requester']}->{rev['reviewer']}){note}"


def format_handoff_line(h: dict[str, Any], pal: Palette, indent: str = "  ") -> str:
    ref = f" ({h['task_id']})" if h.get("task_id") else ""
    stale_tag = f" {pal.warn('STALE')}" if h.get("stale") else ""
    outcome = f" [{h['review_outcome']}]" if h.get("review_outcome") else ""
    return (
        f"{indent}#{h['id']} [{h['stage']}]{outcome}{stale_tag} "
        f"{h['sender']}->{h['recipient']}{ref} ({h['age_hours']}h): {h['body']}"
    )


def format_prime(brief: dict[str, Any], diff: str, pal: Palette) -> str:
    c = brief["counts"]
    summary = (
        f"ready:{c['ready']} active:{c['in_progress']} open:{c['open']} "
        f"done:{c['done']} unread:{c['unread']}"
    )
    agent_tag = f" @{brief['agent']}" if brief.get("agent") else ""
    lines = [f"{pal.bold('HANDSHK')} | {summary}{agent_tag}"]
    if brief.get("owned"):
        lines.append(pal.bold("OWNED:"))
        lines.extend(format_task_line(t, pal) for t in brief["owned"])
    if brief.get("pending_reviews"):
        lines.append(pal.bold("PENDING REVIEWS:"))
        lines.extend(format_review_line(r, pal) for r in brief["pending_reviews"])
    if brief.get("stale_handoffs"):
        lines.append(pal.bold("STALE HANDOFFS:"))
        lines.extend(format_handoff_line(h, pal) for h in brief["stale_handoffs"])
    if brief.get("next_actions"):
        lines.append(pal.bold("NEXT ACTIONS:"))
        for act in brief["next_actions"]:
            lines.append(f"  - {act}")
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
    if brief.get("decisions"):
        lines.append(pal.bold("DECISIONS:"))
        lines.extend(format_decision_line(d, pal) for d in brief["decisions"])
    resume = brief.get("resume_context")
    if resume:
        chg = resume.get("changes_since")
        if chg:
            if chg["exists"]:
                files_txt = ", ".join(chg["files"]) if chg["files"] else "no file changes"
                lines.append(
                    f"{pal.bold('SINCE')} {pal.dim(chg['base'] + '..' + (chg['current'] or 'HEAD'))}: {files_txt}"
                )
            else:
                lines.append(
                    f"{pal.warn('MISSING REVISION:')} {chg['base']} not found in git history"
                )
        if resume.get("missing_evidence"):
            parts = [f"{e['id']}({','.join(e['reasons'])})" for e in resume["missing_evidence"]]
            lines.append(f"{pal.warn('MISSING EVIDENCE:')} {', '.join(parts)}")
        if resume.get("past_fixes"):
            lines.append(pal.bold("PAST FIXES:"))
            for fx in resume["past_fixes"]:
                src = f" {pal.dim('[' + fx['source'] + ']')}"
                sha = f" {pal.dim('[' + fx['commit_ref'] + ']')}" if fx.get("commit_ref") else ""
                lines.append(f"  {pal.bold(fx['id'])}{src}{sha}: {fx['title']} -- {fx['summary']}")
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
    if task.get("branch") or task.get("start_commit"):
        lines.append(f"Claimed on: {task['branch'] or 'detached'} @ {task['start_commit'] or 'unborn'}")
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


def format_board(
    tasks: list[dict[str, Any]],
    unread: list[dict[str, Any]],
    counts: dict[str, int],
    pal: Palette,
    term_width: int | None = None,
    term_height: int | None = None,
) -> str:
    size = shutil.get_terminal_size((108, 24))
    width = size.columns if term_width is None else term_width
    height = size.lines if term_height is None else term_height
    rows, _ = layout(group_tasks(tasks), unread, counts, width, height - 2)
    styles = {
        "header": ("bold",), "ready": ("cyan", "bold"), "blocked": ("red", "bold"),
        "in_progress": ("magenta", "bold"), "done": ("green", "bold"),
        "dim": ("dim",), "alert": ("red",), "mailbox_unread": ("yellow", "bold"),
    }
    return "\n".join("".join(pal._wrap(text, *styles.get(style, ())) for style, text in row)
                     for row in rows)
