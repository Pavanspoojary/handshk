"""Shared cell layout for the snapshot and interactive Kanban boards."""

from __future__ import annotations

import unicodedata
from typing import Any

COL_META = (
    ("READY", "ready", "○"),
    ("BLOCKED", "blocked", "◆"),
    ("IN PROGRESS", "in_progress", "●"),
    ("DONE", "done", "✓"),
)


def group_tasks(tasks: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Partition tasks into READY, BLOCKED, IN PROGRESS, DONE columns."""
    ready: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    active: list[dict[str, Any]] = []
    done: list[dict[str, Any]] = []
    for t in tasks:
        if t["status"] == "done":
            done.append(t)
        elif t["status"] == "in_progress":
            active.append(t)
        elif t["status"] == "blocked" or t.get("open_blockers"):
            blocked.append(t)
        else:
            ready.append(t)
    return [ready, blocked, active, done]


def _progress_bar(done: int, total: int, width: int = 12) -> str:
    if total <= 0:
        return f"[{'░' * width}] 0%"
    filled = round((done / total) * width)
    filled = max(0, min(width, filled))
    pct = round((done / total) * 100)
    return f"[{'█' * filled}{'░' * (width - filled)}] {pct}%"


def compute_column_widths(
    usable: int,
    counts: list[int],
    gutter: int = 1,
) -> list[int]:
    """Allocate terminal width proportionally so populated columns get more room without stretching."""
    n = len(counts)
    if n == 0:
        return []
    avail = max(n, usable - gutter * (n - 1))
    has_empty = any(c == 0 for c in counts)
    has_filled = any(c > 0 for c in counts)
    if not has_empty or not has_filled or avail < n * 21:
        weights = [1.0] * n
    else:
        weights = [1.5 if c > 0 else 1.0 for c in counts]

    total_w = sum(weights)
    raw = [(w / total_w) * avail for w in weights]
    widths = [max(1, int(x)) for x in raw]
    diff = avail - sum(widths)
    order = sorted(range(n), key=lambda i: raw[i] - int(raw[i]), reverse=True)
    idx = 0
    step = 1 if diff > 0 else -1
    for _ in range(abs(diff)):
        target = order[idx % n]
        if step < 0 and widths[target] <= 1:
            idx += 1
            continue
        widths[target] += step
        idx += 1
    return widths


def compute_visible_window(
    heights: list[int],
    available_h: int,
    start: int,
    selected_row: int | None,
    gap: int = 1,
) -> tuple[int, int]:
    """Compute [start, end) slice of card indices keeping selected_row visible."""
    n = len(heights)
    if n == 0:
        return 0, 0
    start = max(0, min(start, n - 1))

    def span_height(lo: int, hi: int) -> int:
        return sum(heights[lo : hi + 1]) + gap * (hi - lo)

    if selected_row is not None:
        sel = max(0, min(selected_row, n - 1))
        if sel < start:
            start = sel
        while start < sel and span_height(start, sel) > available_h:
            start += 1

    end = start
    used = 0
    while end < n:
        extra = heights[end] + (gap if end > start else 0)
        if end > start and used + extra > available_h:
            break
        used += extra
        end += 1
    return start, end


def cells(text: str) -> int:
    """Terminal cells for ordinary, combining and wide characters."""
    return sum(0 if unicodedata.combining(c) else
               2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def clip(text: str, width: int) -> str:
    if width <= 0:
        return ""
    text = "".join(c if c.isprintable() else " " for c in text)
    if cells(text) <= width:
        return text
    used = 0
    for i, char in enumerate(text):
        used += cells(char)
        if used >= width:
            return text[:i] + "…"
    return text


def _fit(text: str, width: int) -> str:
    text = clip(text, width)
    return text + " " * (width - cells(text))


def _card(task: dict, width: int, height: int, selected: bool, style: str):
    tid = ("▸ " if selected else "") + task["id"]
    detail = ""
    if task.get("source") == "archive":
        detail = "ARCHIVE"
    elif task.get("open_blockers"):
        detail = "wait " + ",".join(task["open_blockers"])
    elif task.get("commit_ref"):
        detail = "#" + task["commit_ref"]
    elif task.get("owner"):
        detail = "@" + task["owner"]
    title = " ".join(task["title"].split())
    priority = f"p{task['priority']}"
    if task.get("source") == "archive" and (width < 22 or height == 1):
        tid, detail = "[A] " + tid, ""
    label = clip(tid, width - 3)
    if height == 1:
        suffix = f"  {detail}" if detail and width >= 56 else ""
        if cells(suffix) >= width // 3:
            suffix = ""
        body = _fit("  " + title, width - cells(label) - cells(suffix))
        return [[("selected" if selected else style, label),
                 ("header" if selected else "default", body),
                 ("dim", suffix)]]
    extra = _fit("  " + detail, width - cells(label) - len(priority))
    rows = [[("selected" if selected else style, label), ("dim", extra),
             ("alert" if task["priority"] == 1 else "dim", priority)]]
    for line in range(1, height):
        if line < height - 1 and cells(title) > width:
            part = clip(title, width)[:-1]
            split = part.rfind(" ")
            if split > width // 2:
                part = part[:split]
            title = title[len(part):].lstrip()
        else:
            part, title = title, ""
        rows.append([("header" if selected else "default", _fit(part, width))])
    return rows


def _lane(
    ci,
    items,
    total,
    width,
    height,
    selected,
    scroll,
    x,
    y,
    framed,
    *,
    follow_selection: bool = True,
    display_start: float | None = None,
):
    label, style, glyph = COL_META[ci]
    room = height - (2 if framed else 1)
    boxed = framed and room >= 10 and width >= 22
    body = width - (4 if framed else 2) - (4 if boxed else 0)
    card_h = 3 if room >= 7 and body >= 16 else 2 if room >= 2 else 1
    card_h += 2 if boxed else 0
    gap = int(room >= 5 and (not boxed or room >= 11))
    capacity = max(1, (room + gap) // (card_h + gap))
    win_selected = selected if follow_selection else None
    start, end = compute_visible_window(
        [card_h] * len(items), room,
        min(scroll[ci], max(0, len(items) - capacity)), win_selected, gap)
    scroll[ci] = start
    pitch = card_h + gap
    available = room
    skipped_lines = 0
    if display_start is not None and room > 0 and items:
        # Keep the header and footer fixed while clipping cards to the viewport.
        offset = round(max(0, min(display_start, len(items) - capacity)) * pitch)
        start, skipped_lines = divmod(offset, pitch)
        available = min(room, capacity * pitch - gap)
        end = min(len(items), start + (skipped_lines + available + pitch - 1) // pitch)
    title = f"{glyph} {label} ({total})"
    if start or end < total:
        short = "ACTIVE" if ci == 2 else label
        title = f"{short} {start + 1}–{end}/{total}" if end else title
    if framed:
        title = clip(title, width - 5)
        title = "╭─ " + title + " " + "─" * (width - cells(title) - 5) + "╮"
    rows = [[("selected_border" if selected is not None else style, _fit(title, width))]]
    hits = []
    edge = "│" if framed else ""
    if not items and room:
        msg = "No tasks" if not total else "Outside limit"
        rows.append([("dim", edge + msg.center(width - 2 * len(edge)) + edge)])
    for ri in range(start, end):
        if ri > start and gap:
            rows.append([("dim", edge + " " * (width - 2 * len(edge)) + edge)])
        top = y + len(rows) - skipped_lines
        inset = 2 if framed else 1
        visible_top = max(y + 1, top)
        visible_bottom = min(y + available, top + card_h - 1)
        if visible_top <= visible_bottom:
            hits.append((visible_top, visible_bottom, x + inset, x + width - 1 - inset, ci, ri))
        border = "selected_border" if ri == selected else "dim"
        if boxed:
            rows.append([("dim", "│ "), (border, "╭" + "─" * (body + 2) + "╮"), ("dim", " │")])
        for line in _card(items[ri], body, card_h - (2 if boxed else 0), ri == selected, style):
            if boxed:
                line = [(border, "│ "), *line, (border, " │")]
            rows.append([("dim", edge + " "), *line, ("dim", " " + edge)])
        if boxed:
            rows.append([("dim", "│ "), (border, "╰" + "─" * (body + 2) + "╯"), ("dim", " │")])
    if display_start is not None:
        rows[1:] = rows[1 + skipped_lines:1 + skipped_lines + available]
    if framed:
        blank = [("dim", "│" + " " * (width - 2) + "│")]
        rows.extend([blank] * (height - len(rows) - 1))
        rows.append([("dim", "╰" + "─" * (width - 2) + "╯")])
        # Draw a compact right-border scrollbar thumb when the column overflows.
        visible = end - start
        item_total = max(len(items), total)
        if item_total > visible and visible > 0 and room > 0:
            thumb_h = max(1, round(room * visible / item_total))
            max_start = max(1, item_total - visible)
            thumb_off = min(room - thumb_h, round((room - thumb_h) * start / max_start))
            thumb_style = "selected_border" if selected is not None else style
            for r_i in range(thumb_off, thumb_off + thumb_h):
                row_idx = 1 + r_i
                if 1 <= row_idx < len(rows) - 1 and rows[row_idx]:
                    last_style, last_text = rows[row_idx][-1]
                    if last_text.endswith("│"):
                        prefix = last_text[:-1]
                        if prefix:
                            rows[row_idx][-1] = (last_style, prefix)
                            rows[row_idx].append((thumb_style, "┃"))
                        else:
                            rows[row_idx][-1] = (thumb_style, "┃")
    return rows, hits


def layout_with_lanes(
    columns,
    unread,
    counts,
    width,
    height,
    *,
    selected=None,
    scroll=None,
    query="",
    follow_selection: bool = True,
    display_scroll=None,
):
    """Return (rows, hits, lanes) where each lane is (y1, y2, x1, x2, col_idx)."""
    width, height = max(1, width), max(1, height)
    totals = [counts["ready"], max(0, counts["open"] - counts["ready"]),
              counts["in_progress"], counts["done"]]
    bar = _progress_bar(totals[3], sum(totals), 10 if width >= 80 else 5)
    mail = f"{counts['unread']} unread"
    mail_label = mail
    title = f"HANDSHK  {bar}  {totals[3]}/{sum(totals)} done"
    if width < len(title) + len(mail) + 2:
        title = f"HANDSHK  {totals[3]}/{sum(totals)}"
    if width < len(title) + len(mail) + 1:
        mail = ""
    rows = [[("header", _fit(title, width - len(mail))),
             ("mailbox_unread" if unread else "dim", mail)]]
    hits = []
    lane_bounds = []
    if width < 12 or height < 3:
        return rows, hits, lane_bounds
    scroll = scroll if scroll is not None else [0] * 4
    interactive = selected is not None
    if query:
        totals[3] = len(columns[3])
    narrow = width < 92
    stacked = narrow and not interactive
    if narrow and interactive and height >= 5:
        tabs = []
        for i, (label, style, _) in enumerate(COL_META):
            name = "Active" if i == 2 else label.title()
            if width < 48:
                name = name[0]
            tabs.append(("selected" if i == selected[0] else style,
                         _fit(f"{name} {totals[i]}", width // 4)))
        rows.append(tabs)
    lanes = [selected[0]] if narrow and interactive else list(range(4))
    mail_rows = min(3, len(unread), max(0, (height - 12) // 4))
    if width < 32 or stacked and height < 18:
        mail_rows = 0
    mailbox_h = mail_rows + 2 if mail_rows else int(interactive and height >= 8)
    budget = height - len(rows) - mailbox_h
    if stacked:
        for ci in lanes:
            if budget < 1:
                break
            if budget == 1:
                rows.append([("dim", clip(f"{COL_META[ci][0]} ({totals[ci]})", width))])
                break
            # Reserve a heading and a card for each remaining populated lane.
            reserve = sum(1 + bool(c) for c in columns[ci+1:])
            available = max(2, budget - reserve)
            lane_top = len(rows)
            panel, _ = _lane(ci, columns[ci], totals[ci], width, available,
                             None, scroll, 0, lane_top, False,
                             follow_selection=follow_selection)
            if not columns[ci]:
                panel = panel[:1]
            lane_bounds.append((lane_top, lane_top + len(panel) - 1, 0, width - 1, ci))
            rows.extend(panel)
            budget -= len(panel)
    else:
        widths = compute_column_widths(width, [1] * len(lanes))
        if not interactive:
            budget = min(budget, max(4, 1 + 4 * max(map(len, columns))))
        panels = []
        x = 0
        lane_top = len(rows)
        for ci, w in zip(lanes, widths):
            focus = selected[1] if interactive and selected[0] == ci else None
            panel, bounds = _lane(ci, columns[ci], totals[ci], w, budget,
                                  focus, scroll, x, lane_top, budget >= 4,
                                  follow_selection=follow_selection,
                                  display_start=display_scroll.get(ci) if display_scroll else None)
            panels.append(panel)
            hits.extend(bounds)
            lane_bounds.append((lane_top, lane_top + budget - 1, x, x + w - 1, ci))
            x += w + 1
        for line in range(budget):
            spans = []
            for panel, w in zip(panels, widths):
                if spans:
                    spans.append(("default", " "))
                spans.extend(panel[line] if line < len(panel) else [("default", " " * w)])
            rows.append(spans)
    if mailbox_h == 1:
        rows.append([("mailbox_unread", clip(f"[i] Mailbox · {mail_label}", width))])
    elif mail_rows:
        title = clip(f"╭─ MAILBOX ({mail_label})  [i] Open ", width - 1)
        rows.append([("mailbox_unread", title + "─" * (width - cells(title) - 1) + "╮")])
        for m in unread[:mail_rows]:
            ref = f" {m['task_id']}" if m.get("task_id") else ""
            prefix = f"#{m['id']} {m['sender']} → {m['recipient']}{ref} · {m['kind']}  "
            if cells(prefix) > width // 2:
                prefix = f"#{m['id']}{ref}  "
            rows.append([("dim", "│ "), ("default", _fit(prefix + m["body"], width - 4)), ("dim", " │")])
        rows.append([("dim", "╰" + "─" * (width - 2) + "╯")])
    return rows, hits, lane_bounds


def layout(columns, unread, counts, width, height, *, selected=None, scroll=None, query="", follow_selection: bool = True):
    """One vertical stack per status. Never split a lane into horizontal tiles."""
    rows, hits, _ = layout_with_lanes(
        columns, unread, counts, width, height,
        selected=selected, scroll=scroll, query=query,
        follow_selection=follow_selection,
    )
    return rows, hits
