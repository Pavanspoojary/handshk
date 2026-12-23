"""Zero-dependency interactive terminal UI (curses) for HANDSHK."""

from __future__ import annotations

import textwrap
from dataclasses import dataclass, field
from typing import Any

try:
    import curses
except ImportError:  # pragma: no cover - platform dependent (e.g. Windows without windows-curses)
    curses = None  # type: ignore[assignment]

from .git_ctx import head_short
from .store import HandshkError, Store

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
        elif t.get("open_blockers"):
            blocked.append(t)
        else:
            ready.append(t)
    return [ready, blocked, active, done]


@dataclass
class TuiState:
    """Testable navigation and view state for the interactive board."""

    store: Store
    col: int = 0
    row: int = 0
    col_scroll: list[int] = field(default_factory=lambda: [0, 0, 0, 0])
    inbox_row: int = 0
    view: str = "board"  # "board" | "detail" | "inbox"
    status_msg: str = "[arrows] move  [a] add  [c] claim  [d] close  [r] release  [b] block  [m] msg  [i] inbox  [Enter] open  [q] quit"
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
        self.tasks = self.store.list_tasks(limit=100)
        self.columns = group_tasks(self.tasks)
        self.unread = self.store.inbox(include_read=False, ack=False, limit=20, newest_first=True)
        self.all_messages = self.store.inbox(include_read=True, ack=False, limit=30, newest_first=True)
        self.counts = self.store.counts()
        self._data_version = self.store.data_version()
        self.col = max(0, min(self.col, len(COL_META) - 1))
        self._clamp_row()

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
        self.col = (self.col + delta) % len(COL_META)
        self._clamp_row()

    def move_row(self, delta: int) -> None:
        if self.view == "inbox":
            if not self.all_messages:
                self.inbox_row = 0
                return
            self.inbox_row = max(0, min(self.inbox_row + delta, len(self.all_messages) - 1))
            return
        items = self.columns[self.col]
        if not items:
            self.row = 0
            return
        self.row = max(0, min(self.row + delta, len(items) - 1))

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


def _clip(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width == 1:
        return text[:1]
    return text[: width - 1] + "~"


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


def _progress_bar(done: int, total: int, width: int = 12) -> str:
    if total <= 0:
        return f"[{'░' * width}] 0%"
    filled = max(0, min(width, round((done / total) * width)))
    pct = round((done / total) * 100)
    return f"[{'█' * filled}{'░' * (width - filled)}] {pct}%"


def _draw_box(
    win: curses.window,
    y: int,
    x: int,
    h: int,
    w: int,
    attr: int,
    title: str = "",
    title_attr: int = 0,
) -> None:
    if h < 2 or w < 4:
        return
    inner = w - 2
    if title:
        label = _clip(f" {title} ", inner - 2)
        fill = max(0, inner - 1 - len(label))
        _safe_addstr(win, y, x, "╭─", attr)
        _safe_addstr(win, y, x + 2, label, title_attr or attr)
        _safe_addstr(win, y, x + 2 + len(label), "─" * fill + "╮", attr)
    else:
        _safe_addstr(win, y, x, "╭" + "─" * inner + "╮", attr)
    for row in range(y + 1, y + h - 1):
        _safe_addstr(win, row, x, "│", attr)
        _safe_addstr(win, row, x + w - 1, "│", attr)
    _safe_addstr(win, y + h - 1, x, "╰" + "─" * inner + "╯", attr)


def _prompt(stdscr: curses.window, label: str, initial: str = "") -> str | None:
    """Single-line prompt at the bottom row. ESC cancels and returns None."""
    max_y, max_x = stdscr.getmaxyx()
    buf = list(initial)
    stdscr.timeout(-1)
    curses.curs_set(1)
    try:
        while True:
            stdscr.move(max_y - 1, 0)
            stdscr.clrtoeol()
            prefix = f"{label}: "
            _safe_addstr(stdscr, max_y - 1, 0, prefix, curses.A_BOLD)
            visible_w = max(1, max_x - len(prefix) - 1)
            shown = "".join(buf)[-visible_w:]
            _safe_addstr(stdscr, max_y - 1, len(prefix), shown)
            stdscr.refresh()
            ch = stdscr.get_wch()
            if ch in ("\n", "\r"):
                return "".join(buf).strip()
            if ch == "\x1b":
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


def compute_column_widths(
    usable: int,
    counts: list[int],
    gutter: int = 1,
) -> list[int]:
    """Allocate terminal width dynamically so populated columns get more room."""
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

    # Keep empty columns compact but readable; give surplus width to active columns.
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


def _card_layout(task: dict[str, Any], body_w: int, max_title_lines: int = 2) -> tuple[list[str], str, int]:
    """Return (wrapped_title_lines, meta_line, card_height) for a task card."""
    title_lines = textwrap.wrap(task["title"], width=max(8, body_w))[:max_title_lines] or [""]
    if len(title_lines) == max_title_lines and len(task["title"]) > sum(len(ln) for ln in title_lines) + max_title_lines:
        title_lines[-1] = _clip(title_lines[-1], max(8, body_w))
    meta = ""
    if task.get("owner") and task["status"] == "in_progress":
        meta = f"@{task['owner']}"
    elif task.get("open_blockers"):
        meta = "wait: " + ",".join(task["open_blockers"])
    elif task["status"] == "done" and task.get("commit_ref"):
        meta = f"#{task['commit_ref']}"
    card_h = 2 + 1 + len(title_lines) + (1 if meta else 0)
    return title_lines, meta, card_h


def compute_visible_window(
    heights: list[int],
    available_h: int,
    start: int,
    selected_row: int | None,
) -> tuple[int, int]:
    """Compute [start, end) slice of card indices keeping selected_row visible."""
    n = len(heights)
    if n == 0:
        return 0, 0
    start = max(0, min(start, n - 1))

    def span_height(lo: int, hi: int) -> int:
        # Card heights plus 1 blank row gap between consecutive cards.
        return sum(heights[lo : hi + 1]) + max(0, hi - lo)

    if selected_row is not None:
        sel = max(0, min(selected_row, n - 1))
        if sel < start:
            start = sel
        while start < sel and span_height(start, sel) > available_h:
            start += 1

    end = start
    used = 0
    while end < n:
        extra = heights[end] + (1 if end > start else 0)
        if end > start and used + extra > available_h:
            break
        used += extra
        end += 1
    return start, end


def _draw_compact_board(
    stdscr: curses.window,
    state: TuiState,
    colors: dict[str, int],
    max_y: int,
    max_x: int,
) -> list[tuple[int, int, int, int, int, int]]:
    """Single-column tabbed board for narrow terminals (< 72 cols)."""
    hits: list[tuple[int, int, int, int, int, int]] = []
    tab_x = 1
    for ci, (label, key, glyph) in enumerate(COL_META):
        short = "PROG" if key == "in_progress" else label.split()[0]
        tab = f" {glyph}{short}:{len(state.columns[ci])} "
        active = ci == state.col
        attr = (colors[key] | curses.A_REVERSE) if active else colors["dim"]
        if tab_x + len(tab) < max_x:
            _safe_addstr(stdscr, 2, tab_x, tab, attr)
        tab_x += len(tab) + 1

    board_x = 1
    board_top = 3
    board_w = max(20, max_x - 2)
    mb_h = 3 if max_y >= 16 else 0
    board_h = max(6, max_y - board_top - mb_h - 1)
    board_bottom = board_top + board_h
    label, key, glyph = COL_META[state.col]
    items = state.columns[state.col]
    _draw_box(stdscr, board_top, board_x, board_h, board_w, colors[key], title=f"{glyph} {label} ({len(items)})", title_attr=colors[key])

    y = board_top + 1
    card_w = board_w - 4
    body_w = max(8, card_w - 4)
    if not items:
        _safe_addstr(stdscr, y + 1, board_x + 2, "no tasks".center(card_w), colors["dim"])
    else:
        layouts = [_card_layout(task, body_w, max_title_lines=2) for task in items]
        heights = [layout[2] for layout in layouts]
        available_h = max(1, (board_bottom - 2) - y)
        prev_start = state.col_scroll[state.col] if state.col < len(state.col_scroll) else 0
        start, end = compute_visible_window(heights, available_h, prev_start, state.row)
        if state.col < len(state.col_scroll):
            state.col_scroll[state.col] = start
        for ri in range(start, end):
            task = items[ri]
            title_lines, meta, card_h = layouts[ri]
            selected = ri == state.row
            edge_attr = colors["selected_border"] if selected else colors[key]
            _draw_box(stdscr, y, board_x + 2, card_h, card_w, edge_attr)
            marker = "▸ " if selected else ""
            id_text = f"{marker}{task['id']}"
            prio_text = f"P{task['priority']}"
            gap = max(1, body_w - len(id_text) - len(prio_text))
            _safe_addstr(stdscr, y + 1, board_x + 4, _clip(id_text, body_w - len(prio_text) - 1), (colors["selected_border"] | curses.A_REVERSE) if selected else colors["header"])
            _safe_addstr(stdscr, y + 1, board_x + 4 + min(body_w - len(prio_text), len(id_text) + gap), prio_text, colors["alert"] if task["priority"] == 1 else colors["dim"])
            for offset, ln in enumerate(title_lines):
                _safe_addstr(stdscr, y + 2 + offset, board_x + 4, _clip(ln, body_w), curses.A_BOLD if selected else 0)
            if meta:
                _safe_addstr(stdscr, y + 2 + len(title_lines), board_x + 4, _clip(meta, body_w), colors["dim"])
            hits.append((y, y + card_h - 1, board_x + 2, board_x + 2 + card_w - 1, state.col, ri))
            y += card_h + 1
        if end < len(items):
            _safe_addstr(stdscr, board_bottom - 2, board_x + 2, f"+{len(items) - end} more".center(card_w), colors["dim"])

    if mb_h >= 3:
        mb_attr = colors.get("mailbox_unread", colors["header"]) if state.unread else colors["dim"]
        mb_title = f"MAILBOX ({len(state.unread)}) [i]" if state.unread else "MAILBOX [i]"
        _draw_box(stdscr, board_bottom, board_x, mb_h, board_w, mb_attr, title=mb_title, title_attr=mb_attr)
        line = state.unread[0]["body"] if state.unread else "No unread messages."
        _safe_addstr(stdscr, board_bottom + 1, board_x + 2, _clip(line, board_w - 4), 0 if state.unread else colors["dim"])
    return hits


def _draw_board(
    stdscr: curses.window,
    state: TuiState,
    colors: dict[str, int],
) -> list[tuple[int, int, int, int, int, int]]:
    """Draw responsive rounded-card Kanban board filling the terminal width."""
    max_y, max_x = stdscr.getmaxyx()
    hits: list[tuple[int, int, int, int, int, int]] = []
    c = state.counts
    total = c.get("open", 0) + c.get("in_progress", 0) + c.get("done", 0)
    bar_w = 12 if max_x >= 110 else (8 if max_x >= 72 else 6)
    bar = _progress_bar(c.get("done", 0), total, width=bar_w)
    blocked_n = max(0, c.get("open", 0) - c.get("ready", 0))
    _safe_addstr(stdscr, 0, 1, "HANDSHK", colors["header"])
    _safe_addstr(
        stdscr,
        0,
        10,
        bar,
        colors["done"] if total > 0 and c.get("done", 0) == total else colors["in_progress"],
    )
    stats = (
        f"ready:{c.get('ready', 0)}  blocked:{blocked_n}  "
        f"active:{c.get('in_progress', 0)}  done:{c.get('done', 0)}  "
        f"unread:{c.get('unread', 0)}"
    )
    _safe_addstr(stdscr, 0, 10 + len(bar) + 2, stats, colors["dim"])
    size_tag = f"{max_x}x{max_y}"
    if max_x >= len(stats) + len(bar) + 24:
        _safe_addstr(stdscr, 0, max_x - len(size_tag) - 1, size_tag, colors["dim"])

    if max_x < 40 or max_y < 12:
        _safe_addstr(stdscr, 2, 1, "Terminal too small. Resize to at least 40x12.", colors["alert"])
        return hits

    if max_x < 72:
        return _draw_compact_board(stdscr, state, colors, max_y, max_x)

    n_cols = len(COL_META)
    gutter = 1
    board_x = 1
    usable = max_x - 2
    col_widths = compute_column_widths(usable, [len(state.columns[i]) for i in range(n_cols)], gutter=gutter)
    total_board_w = sum(col_widths) + gutter * (n_cols - 1)
    board_top = 1
    if state.unread:
        if max_y >= 34 and len(state.unread) >= 3:
            mb_h = 6
            mb_rows = 3
        elif max_y >= 20:
            mb_h = 5
            mb_rows = 2
        else:
            mb_h = 3
            mb_rows = 1
    else:
        mb_h = 3
        mb_rows = 0
    board_h = max(8, max_y - board_top - mb_h - 1)
    board_bottom = board_top + board_h

    x = board_x
    for ci, (label, key, glyph) in enumerate(COL_META):
        col_w = col_widths[ci]
        items = state.columns[ci]
        col_active = ci == state.col
        col_border_attr = colors[key] if col_active else colors["dim"]
        _draw_box(stdscr, board_top, x, board_h, col_w, col_border_attr)

        # Column header inside top section
        count_str = str(len(items))
        left = f"{glyph} {label}"
        inner = col_w - 4
        pad = max(1, inner - len(left) - len(count_str))
        _safe_addstr(stdscr, board_top + 1, x + 2, _clip(left, max(4, inner - len(count_str) - 1)), colors[key] | (curses.A_UNDERLINE if col_active else 0))
        _safe_addstr(stdscr, board_top + 1, x + 2 + min(inner - len(count_str), len(left) + pad), count_str, colors["dim"])
        _safe_addstr(stdscr, board_top + 2, x, "├" + "─" * (col_w - 2) + "┤", col_border_attr)

        y = board_top + 3
        card_w = col_w - 4
        body_w = max(8, card_w - 4)
        if not items:
            _safe_addstr(stdscr, y + 1, x + 2, "no tasks".center(card_w), colors["dim"])
            x += col_w + gutter
            continue

        title_cap = 3 if body_w >= 44 and max_y >= 28 else 2
        layouts = [_card_layout(task, body_w, max_title_lines=title_cap) for task in items]
        heights = [layout[2] for layout in layouts]
        # Reserve 1 row at bottom inside the column for "+N more".
        available_h = max(1, (board_bottom - 2) - y)
        prev_start = state.col_scroll[ci] if ci < len(state.col_scroll) else 0
        start, end = compute_visible_window(
            heights,
            available_h,
            prev_start,
            state.row if col_active else None,
        )
        if ci < len(state.col_scroll):
            state.col_scroll[ci] = start

        if start > 0:
            above_tag = f" +{start} above "
            if len(above_tag) < col_w - 4:
                _safe_addstr(stdscr, board_top + 2, x + 2, above_tag, colors["dim"])

        for ri in range(start, end):
            task = items[ri]
            title_lines, meta, card_h = layouts[ri]
            selected = col_active and ri == state.row
            edge_attr = colors["selected_border"] if selected else colors[key]
            _draw_box(stdscr, y, x + 2, card_h, card_w, edge_attr)

            marker = "▸ " if selected else ""
            id_text = f"{marker}{task['id']}"
            prio_text = f"P{task['priority']}"
            gap = max(1, body_w - len(id_text) - len(prio_text))
            _safe_addstr(
                stdscr,
                y + 1,
                x + 4,
                _clip(id_text, body_w - len(prio_text) - 1),
                (colors["selected_border"] | curses.A_REVERSE) if selected else colors["header"],
            )
            _safe_addstr(
                stdscr,
                y + 1,
                x + 4 + min(body_w - len(prio_text), len(id_text) + gap),
                prio_text,
                colors["alert"] if task["priority"] == 1 else colors["dim"],
            )

            for offset, ln in enumerate(title_lines):
                _safe_addstr(
                    stdscr,
                    y + 2 + offset,
                    x + 4,
                    _clip(ln, body_w),
                    curses.A_BOLD if selected else 0,
                )
            if meta:
                _safe_addstr(
                    stdscr,
                    y + 2 + len(title_lines),
                    x + 4,
                    _clip(meta, body_w),
                    colors["dim"],
                )

            hits.append((y, y + card_h - 1, x + 2, x + 2 + card_w - 1, ci, ri))
            y += card_h + 1

        if end < len(items):
            _safe_addstr(
                stdscr,
                board_bottom - 2,
                x + 2,
                f"+{len(items) - end} more".center(card_w),
                colors["dim"],
            )
        x += col_w + gutter

    # Rounded mailbox drawer aligned flush with the 4-column grid.
    mb_y = board_bottom
    mb_attr = colors.get("mailbox_unread", colors["header"]) if state.unread else colors["dim"]
    extra_unread = max(0, len(state.unread) - mb_rows)
    more_tag = f" (+{extra_unread} more)" if extra_unread else ""
    mb_title = (
        f"MAILBOX ({len(state.unread)} unread{more_tag}) - [i] open  [m] send"
        if state.unread
        else "MAILBOX (empty) - [i] history  [m] send"
    )
    _draw_box(stdscr, mb_y, board_x, mb_h, total_board_w, mb_attr, title=mb_title, title_attr=mb_attr)
    if state.unread and mb_rows >= 1:
        for idx, m in enumerate(state.unread[:mb_rows]):
            ref = f" ({m['task_id']})" if m.get("task_id") else ""
            _safe_addstr(
                stdscr,
                mb_y + 1 + idx,
                board_x + 2,
                _clip(f"#{m['id']} [{m['kind']}] {m['sender']}->{m['recipient']}{ref}: {m['body']}", total_board_w - 4),
                0,
            )
    else:
        _safe_addstr(
            stdscr,
            mb_y + 1,
            board_x + 2,
            "No unread messages.",
            colors["dim"],
        )

    return hits


def _draw_detail(stdscr: curses.window, state: TuiState, colors: dict[str, int]) -> None:
    max_y, max_x = stdscr.getmaxyx()
    task = state.selected_task()
    if not task:
        _safe_addstr(stdscr, 2, 2, "No task selected. Press Esc or q to return.", colors["dim"])
        return
    try:
        detail = state.store.task_detail(task["id"])
    except HandshkError as exc:
        _safe_addstr(stdscr, 2, 2, f"error: {exc}", colors["alert"])
        return

    _safe_addstr(
        stdscr,
        0,
        0,
        f" {detail['id']}  [p{detail['priority']}]  {detail['status'].upper()}  (Esc/q back) ",
        colors["header"],
    )
    y = 2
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
    for label, value in rows:
        if y >= max_y - 3:
            break
        _safe_addstr(stdscr, y, 2, f"{label:<12}", colors["dim"])
        for ln in textwrap.wrap(value, width=max(10, max_x - 16)) or ["-"]:
            if y >= max_y - 3:
                break
            _safe_addstr(stdscr, y, 14, ln)
            y += 1

    y += 1
    if y < max_y - 2:
        _safe_addstr(stdscr, y, 2, f"MESSAGES ({len(detail['messages'])})", colors["header"])
        y += 1
        for m in detail["messages"]:
            if y >= max_y - 2:
                break
            _safe_addstr(stdscr, y, 4, f"#{m['id']} [{m['kind']}] {m['sender']}->{m['recipient']}: {m['body']}")
            y += 1


def _draw_inbox(stdscr: curses.window, state: TuiState, colors: dict[str, int]) -> None:
    max_y, _ = stdscr.getmaxyx()
    _safe_addstr(
        stdscr,
        0,
        0,
        f" MAILBOX  unread:{state.counts.get('unread', 0)}  shown:{len(state.all_messages)}  (j/k select | a ack selected | m send | Esc/q back) ",
        colors["header"],
    )
    if not state.all_messages:
        _safe_addstr(stdscr, 2, 2, "Mailbox is empty.", colors["dim"])
        return
    y = 2
    for idx, m in enumerate(state.all_messages):
        if y >= max_y - 2:
            break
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


def _handle_action(stdscr: curses.window, state: TuiState, key: str) -> None:
    task = state.selected_task()
    if key == "a" and state.view == "inbox":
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
        title = _prompt(stdscr, "New task title")
        if not title:
            state.set_flash("Cancelled.")
            return
        prio_raw = _prompt(stdscr, "Priority (1=high, 2=normal, 3=low)", "2")
        prio = int(prio_raw) if prio_raw in ("1", "2", "3") else 2
        blocker_raw = _prompt(stdscr, "Blocked by IDs (comma-sep, optional)")
        blockers = [b.strip() for b in (blocker_raw or "").split(",") if b.strip()]
        created = state.store.add_task(title, blocked_by=blockers, priority=prio)
        state.refresh()
        state.set_flash(f"Added {created['id']}: {created['title']}")
        return

    if key == "m":
        to_agent = _prompt(stdscr, "Send to (e.g. codex, antigravity)", "codex")
        if not to_agent:
            state.set_flash("Cancelled.")
            return
        body = _prompt(stdscr, "Message")
        if not body:
            state.set_flash("Cancelled.")
            return
        kind_raw = _prompt(stdscr, "Kind (handoff/question/review/note)", "handoff")
        kind = kind_raw if kind_raw in ("handoff", "question", "review", "note") else "handoff"
        msg = state.store.send_message(
            sender="user",
            recipient=to_agent,
            body=body,
            kind=kind,
            task_id=task["id"] if task else None,
        )
        state.refresh()
        state.set_flash(f"Sent #{msg['id']} [{msg['kind']}] -> {msg['recipient']}")
        return

    if not task:
        state.set_flash("No task selected.")
        return

    if key == "c":
        agent = _prompt(stdscr, "Claim as agent", state.default_agent)
        if not agent:
            state.set_flash("Cancelled.")
            return
        claimed = state.store.claim_task(task["id"], agent)
        state.default_agent = agent
        state.refresh()
        overlaps = ", ".join(t["id"] for t in claimed.get("overlaps", []))
        warning = f" | File overlap: {overlaps}" if overlaps else ""
        state.set_flash(f"Claimed {claimed['id']} as {claimed['owner']}{warning}")
    elif key == "r":
        released = state.store.release_task(task["id"])
        state.refresh()
        state.set_flash(f"Released {released['id']} back to READY")
    elif key in ("d", "x"):
        summary = _prompt(stdscr, f"Close {task['id']} summary")
        if not summary:
            state.set_flash("Closing summary required.")
            return
        closed = state.store.close_task(
            task["id"],
            summary=summary,
            commit_ref=head_short(state.store.root),
        )
        state.refresh()
        extra = f" | unblocked: {', '.join(closed['unblocked'])}" if closed["unblocked"] else ""
        state.set_flash(f"Closed {closed['id']}{extra}")
    elif key == "b":
        blocker = _prompt(stdscr, f"Block {task['id']} by task ID")
        if not blocker:
            state.set_flash("Cancelled.")
            return
        state.store.add_blocker(task["id"], blocker)
        state.refresh()
        state.set_flash(f"{task['id']} now blocked by {blocker}")


def _run_curses(stdscr: curses.window, store: Store) -> int:
    curses.curs_set(0)
    curses.mousemask(curses.ALL_MOUSE_EVENTS)
    stdscr.keypad(True)
    stdscr.timeout(1500)
    colors = _init_colors()
    state = TuiState(store=store)
    hits: list[tuple[int, int, int, int, int, int]] = []
    dirty = True

    while True:
        if dirty:
            stdscr.erase()
            max_y, _ = stdscr.getmaxyx()
            if state.view == "board":
                hits = _draw_board(stdscr, state, colors)
            elif state.view == "detail":
                hits = []
                _draw_detail(stdscr, state, colors)
            else:
                hits = []
                _draw_inbox(stdscr, state, colors)

            _safe_addstr(stdscr, max_y - 1, 0, f" {state.status_msg} ", colors["dim"])
            stdscr.refresh()
            dirty = False

        try:
            ch = stdscr.getch()
        except KeyboardInterrupt:
            return 0

        if ch == -1:
            if state.refresh_if_changed():
                dirty = True
            continue

        if ch == curses.KEY_RESIZE:
            dirty = True
            continue

        if ch == curses.KEY_MOUSE:
            if state.view != "board":
                continue
            try:
                _, mx, my, _, bstate = curses.getmouse()
            except curses.error:
                continue
            if bstate & (curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED | curses.BUTTON1_DOUBLE_CLICKED):
                for y1, y2, x1, x2, ci, ri in hits:
                    if y1 <= my <= y2 and x1 <= mx <= x2:
                        already = ci == state.col and ri == state.row
                        state.col = ci
                        state.row = ri
                        if already or (bstate & curses.BUTTON1_DOUBLE_CLICKED):
                            state.view = "detail"
                        dirty = True
                        break
            continue

        if ch in (ord("q"), 27):
            if state.view != "board":
                state.view = "board"
                state.set_flash(
                    "[arrows] move  [a] add  [c] claim  [d] close  [r] release  [b] block  [m] msg  [i] inbox  [Enter] open  [q] quit"
                )
                dirty = True
                continue
            return 0

        try:
            if ch in (curses.KEY_RIGHT, ord("l")) and state.view == "board":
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
                    dirty = True
            elif ch == ord("i"):
                state.view = "board" if state.view == "inbox" else "inbox"
                dirty = True
            elif ch in (ord("g"), ord("R")):
                state.refresh()
                state.set_flash("Refreshed.")
                dirty = True
            elif ch in (ord("a"), ord("c"), ord("r"), ord("d"), ord("x"), ord("b"), ord("m")):
                _handle_action(stdscr, state, chr(ch))
                dirty = True
        except HandshkError as exc:
            state.set_flash(f"error: {exc}")
            dirty = True


def run_tui(store: Store) -> int:
    """Launch the interactive curses UI."""
    if curses is None:
        raise HandshkError(
            "Interactive UI requires curses (unavailable in this Python build). "
            "Use 'handshk board' or install windows-curses on Windows."
        )
    return curses.wrapper(_run_curses, store)
