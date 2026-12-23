"""Zero-dependency interactive terminal UI (curses) for HANDSHK."""

from __future__ import annotations

import sqlite3
import sys
import textwrap
import time
from dataclasses import dataclass, field
from typing import Any

try:
    import curses
except ImportError:  # pragma: no cover - platform dependent (e.g. Windows without windows-curses)
    curses = None  # type: ignore[assignment]

from .git_ctx import head_short
from .store import HandshkError, Store

from .board import (
    COL_META, clip as _clip, compute_column_widths, compute_visible_window,
    group_tasks, layout_with_lanes, cells,
)


PAGE = 50
SCROLL_DURATION = 0.09


@dataclass
class Pointer:
    """Normalize curses and raw SGR input, including across modal screens."""

    last: tuple[int, int, float] | None = None

    def read(self, win, key):
        if key == curses.KEY_MOUSE:
            try:
                _, x, y, _, flags = curses.getmouse()
            except curses.error:
                return -1
            if flags & curses.BUTTON4_PRESSED:
                return x, y, -1
            if flags & getattr(curses, "BUTTON5_PRESSED", 0):
                return x, y, 1
            if not flags & (curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED | curses.BUTTON1_DOUBLE_CLICKED):
                return -1
        elif key in (27, "\x1b"):
            report = _sgr_mouse(win)
            if report is None:
                return 27
            x, y, button = report
            # Shift, Meta, and Control are flags added to the button number.
            button &= ~28
            if button in (64, 65):
                return x, y, -1 if button == 64 else 1
            if button != 0:
                return -1
        else:
            return key

        # A second press must not activate a control beneath the previous screen.
        now = time.monotonic()
        previous = self.last
        self.last = (x, y, now)
        if previous and previous[:2] == (x, y) and now - previous[2] < 0.30:
            return -1
        return x, y, 0


def _button(win, targets, y, x, label, key, attr):
    height, width = win.getmaxyx()
    end = x + cells(label)
    if 0 <= y < height and 0 <= x and end < width:
        _safe_addstr(win, y, x, label, attr)
        targets.append((y, x, end, key))
    return end + 2


def _target(targets, x, y):
    return next((key for row, left, end, key in targets if row == y and left <= x < end), -1)


@dataclass
class TuiState:
    """Testable navigation and view state for the interactive board."""

    store: Store
    pointer: Pointer = field(default_factory=Pointer)
    targets: list = field(default_factory=list)
    footer_page: int = 0
    offset: int = 0
    detail_offset: int = 0
    col: int = 0
    row: int = 0
    col_scroll: list[int] = field(default_factory=lambda: [0, 0, 0, 0])
    positions: list[int] = field(default_factory=lambda: [0] * 4)
    follow_selection: bool = True
    query: str = ""
    inbox_row: int = 0
    view: str = "board"
    message_back: str = "inbox"
    status_msg: str = ""
    default_agent: str = "antigravity"
    tasks: list[dict[str, Any]] = field(default_factory=list)
    columns: list[list[dict[str, Any]]] = field(default_factory=lambda: [[], [], [], []])
    unread: list[dict[str, Any]] = field(default_factory=list)
    all_messages: list[dict[str, Any]] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    _data_version: int = -1

    def __post_init__(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        previous = self.selected_task()
        message = self.selected_message()
        self._data_version = self.store.data_version()
        self.counts = self.store.counts()
        active = self.counts["open"] + self.counts["in_progress"]
        depth = max(self.col_scroll[3], self.positions[3], self.row if self.col == 3 else 0) + PAGE
        self.tasks = self.store.list_tasks(limit=active + depth)
        self.columns = group_tasks(self.tasks)
        if self.query:
            self.columns[3] = self.store.search_done(self.query)
        self.unread = self.store.inbox(include_read=False, ack=False, limit=20, newest_first=True)
        self.all_messages = self.store.inbox(include_read=True, ack=False, limit=30, newest_first=True)
        if message and self.view in ("message", "inbox"):
            if not self.select_message(message["id"]):
                self.view = "inbox"
        if previous:
            index = next((i for i, task in enumerate(self.columns[self.col])
                          if task["id"] == previous["id"]), None)
            if index is not None:
                self.row = index
            elif self.view in ("detail", "files") or (self.view == "message" and self.message_back == "detail"):
                self.view = "board"
                self.set_flash("Task moved or archived. Select it again.")
        if not self.columns[self.col] and not self.query:
            self.col = next((i for i, items in enumerate(self.columns) if items), 0)
        self._clamp_row()

    def search(self, query: str) -> None:
        self.query = query.strip()
        self.follow_selection = True
        self.col = 3
        self.refresh()
        self.col_scroll[3] = self.positions[3] = self.row = 0
        self.status_msg = ""

    def refresh_if_changed(self) -> bool:
        """Refresh only when another connection committed to SQLite."""
        ver = self.store.data_version()
        if ver == self._data_version:
            return False
        self.refresh()
        return True

    def _clamp_row(self) -> None:
        while len(self.col_scroll) < len(COL_META):
            self.col_scroll.append(0)
        for ci, col_items in enumerate(self.columns):
            if not col_items:
                self.col_scroll[ci] = 0
            else:
                self.col_scroll[ci] = max(0, min(self.col_scroll[ci], len(col_items) - 1))
        items = self.columns[self.col]
        if not items:
            self.row = 0
        else:
            self.row = max(0, min(self.row, len(items) - 1))
        if not self.all_messages:
            self.inbox_row = 0
        else:
            self.inbox_row = max(0, min(self.inbox_row, len(self.all_messages) - 1))

    def move_col(self, delta: int) -> None:
        self.positions[self.col] = self.row
        self.col = (self.col + delta) % len(COL_META)
        self.row = self.positions[self.col]
        self.follow_selection = True
        self._clamp_row()

    def scroll_col(self, col_idx: int, delta: int) -> bool:
        """Independently scroll one column viewport without changing focus or selection."""
        ci = max(0, min(col_idx, len(COL_META) - 1))
        items = self.columns[ci]
        if not items:
            changed = self.col_scroll[ci] != 0
            self.col_scroll[ci] = 0
            return changed
        prev = self.col_scroll[ci]
        target = max(0, prev + delta)
        if (ci == 3 and not self.query and delta > 0
                and target + 10 >= len(items) and len(items) < self.counts["done"]):
            if self.refresh_if_changed():
                items = self.columns[ci]
                target = max(0, prev + delta)
            items.extend(self.store.recent_done(max(PAGE, target + 1 - len(items)), offset=len(items)))
        clamped = max(0, min(target, len(items) - 1))
        self.col_scroll[ci] = clamped
        if clamped != prev:
            self.follow_selection = False
            return True
        return False

    def move_row(self, delta: int) -> None:
        if self.view == "inbox":
            if not self.all_messages:
                self.inbox_row = 0
                return
            self.inbox_row = max(0, min(self.inbox_row + delta, len(self.all_messages) - 1))
            return
        items = self.columns[self.col]
        target = max(0, self.row + delta)
        if (self.col == 3 and not self.query and target + 10 >= len(items)
                and len(items) < self.counts["done"]):
            if self.refresh_if_changed():
                items = self.columns[self.col]
                target = max(0, self.row + delta)
            if self.col == 3:
                items.extend(self.store.recent_done(max(PAGE, target + 1 - len(items)), offset=len(items)))
        self.row = min(target, max(0, len(items) - 1))
        self.follow_selection = True

    def select_message(self, message_id: int) -> bool:
        for i, msg in enumerate(self.all_messages):
            if msg["id"] == message_id:
                self.inbox_row = i
                return True
        # A thread or unread preview can point beyond the latest inbox page.
        found = self.store.inbox(include_read=True, message_ids=[message_id])
        if not found:
            return False
        self.inbox_row = len(self.all_messages)
        self.all_messages.append(found[0])
        return True

    def selected_message(self) -> dict[str, Any] | None:
        if not self.all_messages or self.inbox_row >= len(self.all_messages):
            return None
        return self.all_messages[self.inbox_row]

    def ack_selected_message(self) -> list[dict[str, Any]]:
        msg = self.selected_message()
        if not msg:
            return []
        acked = self.store.ack_messages([msg["id"]], recipient=msg["recipient"])
        self.refresh()
        return acked

    def selected_task(self) -> dict[str, Any] | None:
        items = self.columns[self.col]
        if not items or self.row >= len(items):
            return None
        return items[self.row]

    def set_flash(self, text: str) -> None:
        self.status_msg = text


def _safe_addstr(win: curses.window, y: int, x: int, text: str, attr: int = 0) -> None:
    max_y, max_x = win.getmaxyx()
    if y < 0 or y >= max_y or x < 0 or x >= max_x:
        return
    clipped = _clip(text, max_x - x)
    if not clipped:
        return
    try:
        win.addstr(y, x, clipped, attr)
    except curses.error:
        pass


def _init_colors() -> dict[str, int]:
    pairs = {
        "default": 0,
        "header": curses.A_BOLD,
        "dim": curses.A_DIM,
        "selected": curses.A_BOLD,
        "selected_border": curses.A_BOLD,
        "ready": curses.A_BOLD,
        "blocked": curses.A_BOLD,
        "in_progress": curses.A_BOLD,
        "done": curses.A_BOLD,
        "alert": curses.A_BOLD,
        "keycap": curses.A_BOLD,
    }
    if not curses.has_colors():
        return pairs
    curses.start_color()
    try:
        curses.use_default_colors()
        bg = -1
    except curses.error:
        bg = 0
    curses.init_pair(1, curses.COLOR_CYAN, bg)
    curses.init_pair(2, curses.COLOR_YELLOW, bg)
    curses.init_pair(3, curses.COLOR_GREEN, bg)
    curses.init_pair(4, curses.COLOR_RED, bg)
    curses.init_pair(5, curses.COLOR_MAGENTA, bg)
    # 208 = vivid orange (#ff8700), distinct from cyan/red/purple/green/yellow.
    select_color = 208 if curses.COLORS >= 256 else curses.COLOR_WHITE
    curses.init_pair(6, select_color, bg)
    pairs["ready"] = curses.color_pair(1) | curses.A_BOLD
    pairs["in_progress"] = curses.color_pair(5) | curses.A_BOLD
    pairs["selected_border"] = curses.color_pair(6) | curses.A_BOLD
    pairs["blocked"] = curses.color_pair(4) | curses.A_BOLD
    pairs["mailbox_unread"] = curses.color_pair(2) | curses.A_BOLD
    pairs["done"] = curses.color_pair(3) | curses.A_BOLD
    pairs["alert"] = curses.color_pair(4) | curses.A_BOLD
    pairs["keycap"] = curses.color_pair(5) | curses.A_BOLD
    return pairs


def _prompt(stdscr: curses.window, pointer: Pointer, label: str, initial: str = "") -> str | None:
    """Single-line prompt at the bottom row. ESC cancels and returns None."""
    buf = list(initial)
    stdscr.timeout(-1)
    curses.curs_set(1)
    try:
        while True:
            max_y, max_x = stdscr.getmaxyx()
            stdscr.move(max_y - 1, 0)
            stdscr.clrtoeol()
            targets = []
            controls = 15 if max_x >= 20 else 0
            if controls:
                x = _button(stdscr, targets, max_y-1, max_x-controls, "[OK]", 10, curses.A_BOLD)
                _button(stdscr, targets, max_y-1, x, "[Cancel]", 27, curses.A_BOLD)
            space = max_x - controls - 1
            prefix = _clip(f"{label}: ", max(1, space - 6))
            _safe_addstr(stdscr, max_y - 1, 0, prefix, curses.A_BOLD)
            shown = "".join(buf)[-max(1, space - cells(prefix)):]
            _safe_addstr(stdscr, max_y - 1, cells(prefix), _clip(shown, space - cells(prefix)))
            stdscr.refresh()
            ch = pointer.read(stdscr, stdscr.get_wch())
            stdscr.timeout(-1)
            if isinstance(ch, tuple):
                x, y, wheel = ch
                ch = -1 if wheel else _target(targets, x, y)
            if ch in ("\n", "\r", 10, curses.KEY_ENTER):
                return "".join(buf).strip()
            if ch == 27:
                return None
            if ch in ("\x7f", "\b", curses.KEY_BACKSPACE):
                if buf:
                    buf.pop()
                continue
            if isinstance(ch, str) and ch.isprintable():
                buf.append(ch)
    except KeyboardInterrupt:
        return None
    finally:
        curses.curs_set(0)
        stdscr.timeout(1500)


def _draw_board(stdscr, state: TuiState, colors: dict[str, int], display_scroll=None):
    height, width = stdscr.getmaxyx()
    rows, hits, lanes = layout_with_lanes(
        state.columns, state.unread, state.counts, width - 1, height - 1 - bool(state.status_msg or state.query),
        selected=(state.col, state.row), scroll=state.col_scroll,
        query=state.query, follow_selection=state.follow_selection, display_scroll=display_scroll,
    )
    if lanes:
        top, bottom = lanes[0][:2]
        for _, _, x1, x2, ci in lanes:
            state.targets.append((top, x1, x2 + 1, ("lane", ci)))
        if top == 2:
            x = 0
            for ci, (_, text) in enumerate(rows[1]):
                state.targets.append((1, x, x + cells(text), ("lane", ci)))
                x += cells(text)
        mail = rows[0][-1][1]
        if mail:
            state.targets.append((0, width - 1 - cells(mail), width - 1, ord("i")))
        if bottom + 1 < len(rows):
            state.targets.append((bottom + 1, 0, width - 1, ord("i")))
            for y in range(bottom + 2, len(rows) - 1):
                msg = state.unread[y - bottom - 2]
                state.targets.append((y, 1, width - 2, ("preview", msg["id"])))
    for y, spans in enumerate(rows):
        x = 0
        for style, text in spans:
            attr = colors.get(style, 0)
            if style == "selected":
                attr = colors["selected_border"] | curses.A_REVERSE
            _safe_addstr(stdscr, y, x, text, attr)
            x += cells(text)
    return hits, lanes


def _draw_detail(stdscr: curses.window, state: TuiState, colors: dict[str, int]) -> None:
    max_y, max_x = stdscr.getmaxyx()
    task = state.selected_task()
    if not task:
        _safe_addstr(stdscr, 2, 2, "No task selected. Press Esc or q to return.", colors["dim"])
        return
    try:
        if task.get("source") == "archive":
            detail = {**task, "status": "archived · read only", "messages": []}
        else:
            detail = state.store.task_detail(task["id"])
    except HandshkError as exc:
        _safe_addstr(stdscr, 2, 2, f"error: {exc}", colors["alert"])
        return

    _safe_addstr(
        stdscr,
        0,
        0,
        f" {detail['id']}  [p{detail.get('priority', '-')}]  {detail['status'].upper()} ",
        colors["header"],
    )
    rows = [
        ("Title", detail["title"]),
        ("Owner", detail.get("owner") or "-"),
        ("Spec", detail.get("spec") or "-"),
        ("Blocked by", ", ".join(detail["blocked_by"]) if detail.get("blocked_by") else "-"),
        ("Blocks", ", ".join(detail["blocks"]) if detail.get("blocks") else "-"),
        ("Summary", detail.get("summary") or "-"),
        ("Files", ", ".join(detail["files"]) if detail.get("files") else "-"),
        ("Commit", detail.get("commit_ref") or "-"),
    ]
    lines = []
    for label, value in rows:
        key = ord("f") if label == "Files" and detail.get("files") else None
        for i, line in enumerate(textwrap.wrap(value, width=max(1, max_x - 16)) or ["-"]):
            lines.append((label if not i else "", line, key))
    messages = detail["messages"]
    if messages:
        lines.append(("MESSAGES", str(len(messages)), None))
        for m in messages:
            text = f"#{m['id']} [{m['kind']}] {m['sender']}->{m['recipient']}: {m['body']}"
            lines.append(("", text, ("preview", m["id"])))
    capacity = max(1, max_y - 4)
    state.detail_offset = max(0, min(state.detail_offset, len(lines) - capacity))
    for y, (label, line, key) in enumerate(lines[state.detail_offset:state.detail_offset+capacity], 2):
        if key:
            state.targets.append((y, 2, max_x, key))
        _safe_addstr(stdscr, y, 2, label, colors["dim"])
        _safe_addstr(stdscr, y, 2 if isinstance(key, tuple) else 14, line)


def _draw_inbox(stdscr: curses.window, state: TuiState, colors: dict[str, int]) -> None:
    max_y, _ = stdscr.getmaxyx()
    _safe_addstr(
        stdscr,
        0,
        0,
        f" MAILBOX  unread:{state.counts.get('unread', 0)}  shown:{len(state.all_messages)} ",
        colors["header"],
    )
    if not state.all_messages:
        _safe_addstr(stdscr, 2, 2, "Mailbox is empty.", colors["dim"])
        return
    y = 2
    start = max(0, state.inbox_row - max(1, max_y - 4) + 1)
    for idx, m in enumerate(state.all_messages[start:], start):
        if y >= max_y - 2:
            break
        state.targets.append((y, 1, stdscr.getmaxyx()[1], ("message", idx)))
        selected = idx == state.inbox_row
        prefix = "> " if selected else "  "
        ref = f" ({m['task_id']})" if m.get("task_id") else ""
        tag = "[read]" if m.get("read_at") else "[new]"
        attr = colors["dim"] if m.get("read_at") else colors.get("mailbox_unread", colors["header"])
        if selected:
            attr |= curses.A_REVERSE
        _safe_addstr(
            stdscr,
            y,
            1,
            f"{prefix}#{m['id']} {tag} [{m['kind']}] {m['sender']}->{m['recipient']}{ref}: {m['body']}",
            attr,
        )
        y += 1


def _actions(state, visible=True):
    task = state.selected_task()
    if state.view in ("inbox", "message"):
        actions = [("Esc", "Back")]
        msg = state.selected_message()
        if msg and not msg.get("read_at"):
            actions.append(("a", "Mark read"))
        if state.view == "inbox" and msg:
            actions.append(("Enter", "Open"))
        return actions + [("m", "Send")]
    if state.view == "files":
        return [("Esc", "Back"), ("k", "Up"), ("j", "Down")]
    if state.view == "detail":
        actions = [("Esc", "Back")]
        if task and task.get("files"):
            actions.append(("f", "View files"))
        if not task or task.get("source") == "archive":
            return actions
    else:
        actions = [("q", "Quit"), ("/", "Search"), ("s", "Settings"), ("i", "Mail"), ("a", "Add"), ("g", "Refresh")]
        if state.query:
            actions.insert(0, ("Esc", "Clear"))
        if task and not visible:
            return actions
        if task:
            actions.append(("Enter", "Open"))
    if task and task.get("source") != "archive":
        if task["status"] == "in_progress":
            actions.append(("r", "Release"))
        elif task["status"] == "open":
            if not task.get("open_blockers"):
                actions.append(("c", "Claim"))
            actions.append(("b", "Block"))
        if task["status"] in ("open", "in_progress") and not task.get("open_blockers"):
            actions.append(("d", "Close"))
    if not task or task.get("source") != "archive":
        actions.append(("m", "Message"))
    return actions


def _footer(win, state, colors, hits):
    height, width = win.getmaxyx()
    actions = _actions(state, any(h[-2:] == (state.col, state.row) for h in hits))
    pages = [[]]
    x = 1
    for key, name in actions:
        label = f"[{key}] {name}" if width >= 26 else f"[{key}]"
        if x + len(label) + 9 >= width and pages[-1]:
            pages.append([])
            x = 1
        code = 27 if key == "Esc" else 10 if key == "Enter" else ord(key)
        pages[-1].append((label, code))
        x += len(label) + 2
    x = 1
    for label, key in pages[state.footer_page % len(pages)]:
        x = _button(win, state.targets, height-1, x, label, key, colors["header"])
    if len(pages) > 1:
        _button(win, state.targets, height-1, width-9, "[>] More", ord(">"), colors["ready"])
    notice = state.status_msg
    if not notice and state.query and state.view == "board":
        notice = f"Results {len(state.columns[3])} · {state.query}"
    if notice:
        # Keep actions available even when the feedback needs a separate row.
        y = height - 2
        state.targets[:] = [t for t in state.targets if t[0] != y]
        _safe_addstr(win, y, 0, _clip(" " + notice, width-1).ljust(width-1), colors["ready"])


def _click(state, hits, lanes, x, y):
    """Resolve one rendered target, returning a key for shared keyboard actions."""
    action = _target(state.targets, x, y)
    if isinstance(action, tuple):
        kind, index = action
        if kind == "lane":
            state.move_col(index - state.col)
        elif kind == "preview":
            if not state.select_message(index):
                return -1
            state.message_back = state.view
            state.view = "message"
            state.offset = 0
        elif kind == "message":
            state.inbox_row = index
            return 10
        return 0
    if action != -1:
        return action
    for top, bottom, left, right, ci in lanes:
        if x == right and bottom - top >= 3 and top < y < bottom:
            visible = sum(h[4] == ci for h in hits)
            total = state.counts["done"] if ci == 3 and not state.query else len(state.columns[ci])
            if total > visible:
                position = round((y-top-1) * (total-visible) / max(1, bottom-top-2))
                state.scroll_col(ci, position - state.col_scroll[ci])
            return 0
    for top, bottom, left, right, ci, ri in hits:
        if top <= y <= bottom and left <= x <= right:
            state.move_col(ci - state.col)
            state.row = ri
            return 10
    return -1


def _draw_reader(win, state, colors):
    height, width = win.getmaxyx()
    if state.view == "message":
        msg = state.selected_message()
        if not msg:
            return
        title = f"#{msg['id']} [{msg['kind']}] {msg['sender']} → {msg['recipient']}  {msg.get('task_id') or ''}"
        content = msg["body"].splitlines()
    else:
        task = state.selected_task()
        if not task:
            return
        content = task.get("files") or []
        title = f"{task['id']} · Files ({len(content)})"
    lines = [line for part in content for line in (textwrap.wrap(part, max(1, width - 4)) or [""])]
    _safe_addstr(win, 0, 1, title, colors["header"])
    capacity = max(1, height - 4)
    state.offset = max(0, min(state.offset, len(lines) - capacity))
    for y, line in enumerate(lines[state.offset:state.offset+capacity], 2):
        _safe_addstr(win, y, 2, line)


def _handle_action(stdscr: curses.window, state: TuiState, key: str) -> None:
    task = state.selected_task()
    mail = state.view in ("inbox", "message")
    if task and task.get("source") == "archive" and not mail and (key != "a" or state.view == "detail"):
        state.set_flash("Archived tasks are read-only. Esc clears search.")
        return
    if key == "a" and mail:
        msg = state.selected_message()
        if not msg:
            state.set_flash("No message selected.")
            return
        acked = state.ack_selected_message()
        if acked:
            state.set_flash(f"Marked #{msg['id']} read for {msg['recipient']}.")
        else:
            state.set_flash(f"#{msg['id']} already read.")
        return

    if key == "a":
        title = _prompt(stdscr, state.pointer, "New task title")
        if not title:
            state.set_flash("Cancelled.")
            return
        prio_raw = _prompt(stdscr, state.pointer, "Priority (1=high, 2=normal, 3=low)", "2")
        if prio_raw is None:
            return
        prio = int(prio_raw) if prio_raw in ("1", "2", "3") else 2
        blocker_raw = _prompt(stdscr, state.pointer, "Blocked by IDs (comma-sep, optional)")
        if blocker_raw is None:
            return
        blockers = [b.strip() for b in (blocker_raw or "").split(",") if b.strip()]
        created = state.store.add_task(title, blocked_by=blockers, priority=prio)
        state.refresh()
        state.set_flash(f"Added {created['id']}: {created['title']}")
        return

    if key == "m":
        to_agent = _prompt(stdscr, state.pointer, "Send to (e.g. codex, antigravity)", "codex")
        if not to_agent:
            state.set_flash("Cancelled.")
            return
        body = _prompt(stdscr, state.pointer, "Message")
        if not body:
            state.set_flash("Cancelled.")
            return
        kind_raw = _prompt(stdscr, state.pointer, "Kind (handoff/question/review/note)", "handoff")
        if kind_raw is None:
            return
        kind = kind_raw if kind_raw in ("handoff", "question", "review", "note") else "handoff"
        msg = state.store.send_message(
            sender="user",
            recipient=to_agent,
            body=body,
            kind=kind,
            task_id=(state.selected_message() or {}).get("task_id") if mail else (task or {}).get("id"),
        )
        state.refresh()
        state.set_flash(f"Sent #{msg['id']} [{msg['kind']}] -> {msg['recipient']}")
        return

    if not task:
        state.set_flash("No task selected.")
        return

    if key == "c":
        agent = _prompt(stdscr, state.pointer, "Claim as agent", state.default_agent)
        if not agent:
            state.set_flash("Cancelled.")
            return
        claimed = state.store.claim_task(task["id"], agent)
        state.default_agent = agent
        state.view = "board"
        state.refresh()
        overlaps = ", ".join(t["id"] for t in claimed.get("overlaps", []))
        warning = f" | File overlap: {overlaps}" if overlaps else ""
        state.set_flash(f"Claimed {claimed['id']} as {claimed['owner']}{warning}")
    elif key == "r":
        released = state.store.release_task(task["id"])
        state.view = "board"
        state.refresh()
        state.set_flash(f"Released {released['id']} back to READY")
    elif key in ("d", "x"):
        summary = _prompt(stdscr, state.pointer, f"Close {task['id']} summary")
        if not summary:
            state.set_flash("Closing summary required.")
            return
        closed = state.store.close_task(
            task["id"],
            summary=summary,
            commit_ref=head_short(state.store.root),
        )
        state.view = "board"
        state.refresh()
        extra = f" | unblocked: {', '.join(closed['unblocked'])}" if closed["unblocked"] else ""
        state.set_flash(f"Closed {closed['id']}{extra}")
    elif key == "b":
        blocker = _prompt(stdscr, state.pointer, f"Block {task['id']} by task ID")
        if not blocker:
            state.set_flash("Cancelled.")
            return
        state.store.add_blocker(task["id"], blocker)
        state.view = "board"
        state.refresh()
        state.set_flash(f"{task['id']} now blocked by {blocker}")


def _settings(win, state, colors):
    auto, days = state.store.archive_settings()
    win.timeout(-1)
    try:
        while True:
            win.erase()
            height, width = win.getmaxyx()
            x = max(0, (width - 54) // 2)
            y = max(0, (height - 10) // 2)
            targets = []
            _safe_addstr(win, y, x, "Archive settings", colors["ready"])
            _button(win, targets, y+1, x, f"[Space] Mode  {'Auto' if auto else 'Manual'}", 32, colors["header"])
            _button(win, targets, y+2, x, f"[d] Age  {days} days", ord("d"), colors["header"])
            _button(win, targets, y+3, x, "[a] Archive now", ord("a"), colors["header"])
            right = _button(win, targets, y+4, x, "[Enter] Save", 10, colors["ready"])
            if right + 12 >= width:
                right = x
            cancel_y = y + 5 if right == x else y + 4
            _button(win, targets, cancel_y, right, "[Esc] Cancel", 27, colors["header"])
            _safe_addstr(win, y+6, x, "Only completed tasks. Messages stay live.", colors["dim"])
            _safe_addstr(win, y+7, x, "Auto checks on launch, at most once per day.", colors["dim"])
            win.refresh()
            key = state.pointer.read(win, win.getch())
            win.timeout(-1)
            if isinstance(key, tuple):
                mx, my, wheel = key
                key = -1 if wheel else _target(targets, mx, my)
            if key in (27, ord("q")):
                return
            if key in (10, 13, curses.KEY_ENTER):
                state.store.set_archive_settings(auto, days)
                state.set_flash("Archive settings saved.")
                return
            if key in (32, curses.KEY_LEFT, curses.KEY_RIGHT):
                auto = not auto
            elif key == ord("d"):
                value = _prompt(win, state.pointer, "Days (1-36500)")
                win.timeout(-1)
                if value and value.isdecimal() and len(value) <= 5 and 1 <= int(value) <= 36500:
                    days = int(value)
            elif key == ord("a"):
                preview = state.store.archive(days, dry_run=True, tasks_only=True)
                count = preview["archived_tasks"]
                if not count:
                    state.set_flash("No eligible completed tasks.")
                    return
                answer = _prompt(win, state.pointer, f"Archive {count} tasks? Type yes")
                if answer == "yes":
                    result = state.store.archive(days, tasks_only=True)
                    state.refresh()
                    state.set_flash(f"Archived {result['archived_tasks']} tasks.")
                return
    finally:
        win.timeout(1500)


def _sgr_mouse(win):
    """Decode SGR reports that curses leaves in the input stream."""
    win.timeout(35)
    try:
        first = win.getch()
        if first != ord("["):
            if first >= 0:
                curses.ungetch(first)
            return None
        if win.getch() != ord("<"):
            return None
        payload = ""
        for _ in range(32):
            key = win.getch()
            if key in (ord("M"), ord("m")):
                if key == ord("M"):
                    button, x, y = map(int, payload.split(";"))
                    return x - 1, y - 1, button
                break
            if key < 0 or chr(key) not in "0123456789;":
                break
            payload += chr(key)
    except ValueError:
        pass
    finally:
        win.timeout(1500)
    return (-1, -1, -1)


def _run_curses(stdscr: curses.window, store: Store) -> int:
    # The system curses on macOS can negotiate legacy mouse mode and drop wheel-down.
    tty = sys.stdout.isatty()
    manual_mouse = sys.platform == "darwin" and tty
    if not manual_mouse:
        curses.mousemask(curses.ALL_MOUSE_EVENTS)
    try:
        if manual_mouse:
            stdscr.refresh()
            # Send wheel input as cursor keys when the terminal permits alternate scrolling.
            print("\033[?1007h\033[?1006h\033[?1002h", end="", flush=True)
        elif tty:
            print("\033[?1000h\033[?1006h", end="", flush=True)
        return _event_loop(stdscr, store)
    finally:
        if manual_mouse:
            print("\033[?1002l\033[?1006l\033[?1007l", end="", flush=True)
        else:
            if tty:
                print("\033[?1006l\033[?1000l", end="", flush=True)
            curses.mousemask(0)


def _event_loop(stdscr: curses.window, store: Store) -> int:
    curses.curs_set(0)
    stdscr.keypad(True)
    if hasattr(curses, "set_escdelay"):
        curses.set_escdelay(80)
    stdscr.timeout(1500)
    colors = _init_colors()
    state = TuiState(store=store)
    try:
        archived = store.auto_archive()
        if archived:
            state.refresh()
            state.set_flash(f"Archived {archived} completed tasks.")
    except (OSError, sqlite3.Error, ValueError, HandshkError) as exc:
        state.set_flash(f"Auto archive failed: {exc}")
    hits: list[tuple[int, int, int, int, int, int]] = []
    lane_bounds: list[tuple[int, int, int, int, int]] = []
    dirty = True
    scroll_motion: dict[int, tuple[float, float]] = {}
    displayed_scroll: dict[int, float] = {}
    next_frame = 0.0

    while True:
        now = time.monotonic()
        if scroll_motion and now >= next_frame:
            dirty = True
        if dirty:
            stdscr.erase()
            state.targets.clear()
            hits, lane_bounds = [], []
            if state.view == "board":
                displayed_scroll.clear()
                for column, (start, started_at) in list(scroll_motion.items()):
                    fraction = (now - started_at) / SCROLL_DURATION
                    target = state.col_scroll[column]
                    if fraction >= 1 or start == target:
                        del scroll_motion[column]
                    else:
                        displayed_scroll[column] = start + (target - start) * fraction
                hits, lane_bounds = _draw_board(stdscr, state, colors, displayed_scroll)
                next_frame = now + 0.016
            elif state.view == "detail":
                _draw_detail(stdscr, state, colors)
            elif state.view in ("files", "message"):
                _draw_reader(stdscr, state, colors)
            else:
                _draw_inbox(stdscr, state, colors)
            _footer(stdscr, state, colors, hits)
            stdscr.refresh()
            dirty = False

        try:
            stdscr.timeout(16 if scroll_motion else 1500)
            ch = stdscr.getch()
        except KeyboardInterrupt:
            return 0

        if ch == -1:
            if scroll_motion:
                continue
            if state.refresh_if_changed():
                dirty = True
            continue

        if ch == curses.KEY_RESIZE:
            scroll_motion.clear()
            state.footer_page = 0
            dirty = True
            continue

        ch = state.pointer.read(stdscr, ch)
        if isinstance(ch, tuple):
            mx, my, wheel = ch
            if wheel:
                if state.view == "inbox":
                    state.move_row(wheel)
                    dirty = True
                elif state.view == "detail":
                    state.detail_offset += wheel
                    dirty = True
                elif state.view in ("files", "message"):
                    state.offset += wheel
                    dirty = True
                elif state.view == "board":
                    column = state.col
                    for y1, y2, x1, x2, ci in lane_bounds:
                        if y1 <= my <= y2 and x1 <= mx <= x2:
                            if state.columns[ci]:
                                column = ci
                            break
                    start = displayed_scroll.get(column, state.col_scroll[column])
                    if state.scroll_col(column, wheel):
                        scroll_motion[column] = (start, time.monotonic())
                        dirty = True
                continue
            ch = _click(state, hits, lane_bounds, mx, my)
        if ch == -1:
            continue
        if scroll_motion:
            scroll_motion.clear()
            dirty = True
        if ch == ord(">"):
            state.pointer.last = None
            state.footer_page += 1
            dirty = True
            continue
        state.footer_page = 0
        if ch == 0:
            state.status_msg = ""
            dirty = True
            continue
        if ch in (ord("q"), 27):
            if state.view != "board":
                state.view = {"files": "detail", "message": state.message_back}.get(state.view, "board")
                state.set_flash("")
                dirty = True
                continue
            if state.query and ch == 27:
                state.search("")
                dirty = True
                continue
            return 0

        try:
            state.status_msg = ""
            if ch == ord("f") and state.view == "detail":
                state.view = "files"
                state.offset = 0
                dirty = True
            elif state.view == "detail" and ch in (ord("j"), curses.KEY_DOWN, ord("k"), curses.KEY_UP):
                state.detail_offset += 1 if ch in (ord("j"), curses.KEY_DOWN) else -1
                dirty = True
            elif state.view in ("files", "message"):
                if state.view == "message" and ch in (ord("a"), ord("m")):
                    _handle_action(stdscr, state, chr(ch))
                    dirty = True
                elif ch in (ord("j"), curses.KEY_DOWN, ord("k"), curses.KEY_UP):
                    state.offset += 1 if ch in (ord("j"), curses.KEY_DOWN) else -1
                    dirty = True
            elif ch == ord("s") and state.view == "board":
                _settings(stdscr, state, colors)
                dirty = True
            elif ch == ord("/") and state.view == "board":
                query = _prompt(stdscr, state.pointer, "Done + archive", state.query)
                if query is not None:
                    state.search(query)
                dirty = True
            elif ch in (curses.KEY_NPAGE, curses.KEY_PPAGE) and state.view == "board":
                step = max(1, sum(h[4] == state.col for h in hits))
                state.move_row(step if ch == curses.KEY_NPAGE else -step)
                dirty = True
            elif ch in (curses.KEY_RIGHT, ord("l")) and state.view == "board":
                state.move_col(1)
                dirty = True
            elif ch in (curses.KEY_LEFT, ord("h")) and state.view == "board":
                state.move_col(-1)
                dirty = True
            elif ch in (curses.KEY_DOWN, ord("j")) and state.view in ("board", "inbox"):
                state.move_row(1)
                dirty = True
            elif ch in (curses.KEY_UP, ord("k")) and state.view in ("board", "inbox"):
                state.move_row(-1)
                dirty = True
            elif ch in (ord("\n"), ord("\r"), curses.KEY_ENTER) and state.view == "board":
                if state.selected_task():
                    state.view = "detail"
                    state.detail_offset = 0
                    dirty = True
            elif ch in (10, 13, curses.KEY_ENTER) and state.view == "inbox" and state.selected_message():
                state.message_back = "inbox"
                state.view = "message"
                state.offset = 0
                dirty = True
            elif ch == ord("i"):
                state.view = "board" if state.view == "inbox" else "inbox"
                dirty = True
            elif ch in (ord("g"), ord("R")):
                state.refresh()
                state.set_flash("Refreshed.")
                dirty = True
            elif ch in (ord("a"), ord("c"), ord("r"), ord("d"), ord("x"), ord("b"), ord("m")):
                if state.view == "inbox" and ch not in (ord("a"), ord("m")):
                    continue
                _handle_action(stdscr, state, chr(ch))
                dirty = True
        except (HandshkError, OSError, sqlite3.Error, ValueError) as exc:
            state.set_flash(f"error: {exc}")
            dirty = True


def run_tui(store: Store) -> int:
    """Launch the interactive curses UI."""
    if curses is None:
        raise HandshkError(
            "Interactive UI requires curses (unavailable in this Python build). "
            "Use 'handshk board' or install windows-curses on Windows."
        )
    try:
        return curses.wrapper(_run_curses, store)
    except KeyboardInterrupt:
        return 0
    except curses.error as exc:
        raise HandshkError(f"Terminal cannot open full-screen mode ({exc}). Use handshk board.") from exc
