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


def _truncate(text: str, width: int) -> str:
    if width <= 1:
        return text[: max(0, width)]
    if len(text) <= width:
        return text
    return text[: width - 1] + "~"


def _progress_bar(done: int, total: int, width: int = 12) -> str:
    if total <= 0:
        return f"[{'░' * width}] 0%"
    filled = round((done / total) * width)
    filled = max(0, min(width, filled))
    pct = round((done / total) * 100)
    return f"[{'█' * filled}{'░' * (width - filled)}] {pct}%"


def _board_columns(tasks: list[dict[str, Any]]) -> list[tuple[str, str, str, list[dict[str, Any]]]]:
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
        ("READY", "open", "○", ready),
        ("BLOCKED", "blocked", "◆", blocked),
        ("IN PROGRESS", "in_progress", "●", active),
        ("DONE", "done", "✓", done),
    ]


def _style_accent(text: str, style_key: str, pal: Palette) -> str:
    if style_key == "done":
        return pal._wrap(text, "green", "bold")
    if style_key == "in_progress":
        return pal._wrap(text, "magenta", "bold")
    if style_key == "blocked":
        return pal._wrap(text, "red", "bold")
    if style_key == "open":
        return pal._wrap(text, "cyan", "bold")
    return pal.bold(text)


def _card_box_lines(task: dict[str, Any], style_key: str, inner_w: int, pal: Palette) -> list[str]:
    """Render one rounded card box sized to inner_w (including its own borders)."""
    body_w = max(8, inner_w - 4)  # "| " + body + " |"
    border_w = body_w + 2
    prio_tag = f"P{task['priority']}"
    id_part = task["id"]
    gap = max(1, body_w - len(id_part) - len(prio_tag))
    top_text = _truncate(f"{id_part}{' ' * gap}{prio_tag}", body_w)
    top_styled = f"{pal.bold(id_part)}{' ' * gap}{pal.priority(task['priority'])}" if len(f"{id_part}{' ' * gap}{prio_tag}") <= body_w else pal.bold(top_text)

    title_lines = textwrap.wrap(task["title"], width=body_w)[:2] or [""]
    meta = ""
    if task.get("owner") and task["status"] == "in_progress":
        meta = f"@{task['owner']}"
    elif task.get("open_blockers"):
        meta = "wait: " + ",".join(task["open_blockers"])
    elif task["status"] == "done" and task.get("commit_ref"):
        meta = f"#{task['commit_ref']}"

    edge_color = "magenta" if style_key == "in_progress" else ("red" if style_key == "blocked" else ("green" if style_key == "done" else ("cyan" if style_key == "open" else "dim")))
    tl = pal._wrap("╭" + "─" * border_w + "╮", edge_color)
    bl = pal._wrap("╰" + "─" * border_w + "╯", edge_color)
    vl = pal._wrap("│", edge_color)

    rows = [tl, f"{vl} {top_styled} {vl}"]
    for ln in title_lines:
        rows.append(f"{vl} {ln.ljust(body_w)} {vl}")
    if meta:
        rows.append(f"{vl} {pal.dim(_truncate(meta, body_w).ljust(body_w))} {vl}")
    rows.append(bl)
    return rows


def _allocate_column_widths(usable: int, counts: list[int], gutter: int = 1) -> list[int]:
    """Allocate board width dynamically so populated columns expand cleanly."""
    n = len(counts)
    if n == 0:
        return []
    avail = max(n, usable - gutter * (n - 1))
    empty = [i for i, c in enumerate(counts) if c == 0]
    filled = [i for i, c in enumerate(counts) if c > 0]
    widths = [0] * n
    if not empty or not filled:
        base, rem = divmod(avail, n)
        for i in range(n):
            widths[i] = base + (1 if i < rem else 0)
        return widths
    min_empty = max(14, min(20, avail // (n + 2)))
    if min_empty * len(empty) + 22 * len(filled) > avail:
        base, rem = divmod(avail, n)
        for i in range(n):
            widths[i] = base + (1 if i < rem else 0)
        return widths
    for i in empty:
        widths[i] = min_empty
    remaining = avail - min_empty * len(empty)
    base, rem = divmod(remaining, len(filled))
    for idx, col_i in enumerate(filled):
        widths[col_i] = base + (1 if idx < rem else 0)
    return widths


def format_board(
    tasks: list[dict[str, Any]],
    unread: list[dict[str, Any]],
    counts: dict[str, int],
    pal: Palette,
    term_width: int | None = None,
) -> str:
    """Render a responsive, rounded-card 4-column Kanban board sized to the terminal."""
    width = term_width if term_width is not None else shutil.get_terminal_size((108, 24)).columns
    cols = _board_columns(tasks)
    total = counts.get("open", 0) + counts.get("in_progress", 0) + counts.get("done", 0)
    bar_w = 12 if width >= 110 else (8 if width >= 72 else 6)
    bar = _progress_bar(counts.get("done", 0), total, width=bar_w)
    bar_styled = pal.ok(bar) if counts.get("done", 0) == total and total > 0 else pal.dim(bar)

    stats = (
        f"ready:{counts['ready']}  blocked:{max(0, counts['open'] - counts['ready'])}  "
        f"active:{counts['in_progress']}  done:{counts['done']}  unread:{counts['unread']}"
    )
    out = [
        f"{pal.bold('HANDSHK')}  {bar_styled}  {pal.dim(stats)}",
    ]

    # Stacked fallback for narrow terminals.
    if width < 72:
        for label, style_key, glyph, items in cols:
            out.append("")
            out.append(_style_accent(f"{glyph} {label} ({len(items)})", style_key, pal))
            if not items:
                out.append(pal.dim("  (empty)"))
            else:
                card_w = max(18, width - 2)
                for t in items[:6]:
                    for ln in _card_box_lines(t, style_key, card_w, pal):
                        out.append(f"  {ln}")
        box_w = max(24, width)
    else:
        n_cols = len(cols)
        gutter = 1
        sep = " " * gutter
        usable = max(72, width)
        col_widths = _allocate_column_widths(usable, [len(items) for _, _, _, items in cols], gutter=gutter)
        box_w = sum(col_widths) + gutter * (n_cols - 1)

        col_tops: list[str] = []
        col_hdrs: list[str] = []
        col_divs: list[str] = []
        col_bots: list[str] = []
        col_bodies: list[list[str]] = []
        content_widths: list[int] = []

        for idx, (label, style_key, glyph, items) in enumerate(cols):
            col_w = col_widths[idx]
            inner_w = col_w - 2
            content_w = inner_w - 2
            content_widths.append(content_w)
            col_tops.append(pal.dim("╭" + "─" * inner_w + "╮"))
            col_divs.append(pal.dim("├" + "─" * inner_w + "┤"))
            col_bots.append(pal.dim("╰" + "─" * inner_w + "╯"))

            count_str = str(len(items))
            left = _truncate(f"{glyph} {label}", max(4, content_w - len(count_str) - 1))
            pad = max(1, content_w - len(left) - len(count_str))
            hdr_line = _style_accent(left, style_key, pal) + (" " * pad) + pal.dim(count_str)
            col_hdrs.append(f"{pal.dim('│')} {hdr_line} {pal.dim('│')}")

            body: list[str] = []
            if not items:
                body.append(pal.dim("no tasks".center(content_w)))
            else:
                for t_idx, t in enumerate(items[:5]):
                    if t_idx > 0:
                        body.append(" " * content_w)
                    body.extend(_card_box_lines(t, style_key, content_w, pal))
                if len(items) > 5:
                    body.append(pal.dim(f"+{len(items) - 5} more".center(content_w)))
            col_bodies.append(body)

        max_rows = max(len(b) for b in col_bodies)
        out.append(sep.join(col_tops))
        out.append(sep.join(col_hdrs))
        out.append(sep.join(col_divs))
        pipe = pal.dim("│")
        for r_idx in range(max_rows):
            row_cells: list[str] = []
            for c_idx in range(n_cols):
                cw = content_widths[c_idx]
                if r_idx < len(col_bodies[c_idx]):
                    row_cells.append(f"{pipe} {col_bodies[c_idx][r_idx]} {pipe}")
                else:
                    row_cells.append(f"{pipe} {' ' * cw} {pipe}")
            out.append(sep.join(row_cells))
        out.append(sep.join(col_bots))

    if unread:
        inner_mb = box_w - 2
        shown_unread = unread[:4]
        extra = max(0, len(unread) - len(shown_unread))
        mb_title = f" MAILBOX ({len(unread)} unread{f' +{extra} more' if extra else ''}) "
        top_fill = max(1, inner_mb - len(mb_title) - 1)
        out.append(pal.warn("╭─" + mb_title + "─" * top_fill + "╮"))
        for m in shown_unread:
            ref = f" ({m['task_id']})" if m.get("task_id") else ""
            raw = f"#{m['id']} [{m['kind']}] {m['sender']}->{m['recipient']}{ref}: {m['body']}"
            clipped = _truncate(raw, inner_mb - 2)
            pad = " " * max(0, inner_mb - 2 - len(clipped))
            out.append(f"{pal.warn('│')} {clipped}{pad} {pal.warn('│')}")
        out.append(pal.warn("╰" + "─" * inner_mb + "╯"))

    if pal.enabled:
        out.append(pal.dim("keys: handshk ui (interactive)  |  handshk add  |  handshk show <id>  |  handshk doctor"))
    return "\n".join(out)
