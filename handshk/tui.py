"""Zero-dependency interactive terminal UI (curses) for HANDSHK."""

from __future__ import annotations

import curses
import textwrap
from dataclasses import dataclass, field
from typing import Any

from .git_ctx import head_short
from .store import HandshkError, Store

COL_META = (
    ("READY", "ready"),
    ("BLOCKED", "blocked"),
    ("IN PROGRESS", "in_progress"),
    ("DONE", "done"),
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
    view: str = "board"  # "board" | "detail" | "inbox"
    status_msg: str = "Arrows/hjkl move | a add | c claim | r release | d close | m msg | i inbox | q quit"
    default_agent: str = "antigravity"
    tasks: list[dict[str, Any]] = field(default_factory=list)
    columns: list[list[dict[str, Any]]] = field(default_factory=lambda: [[], [], [], []])
    unread: list[dict[str, Any]] = field(default_factory=list)
    all_messages: list[dict[str, Any]] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        self.tasks = self.store.list_tasks(limit=100)
        self.columns = group_tasks(self.tasks)
        self.unread = self.store.inbox(include_read=False, ack=False, limit=20)
        self.all_messages = self.store.inbox(include_read=True, ack=False, limit=30)
        self.counts = self.store.counts()
        self.col = max(0, min(self.col, len(COL_META) - 1))
        self._clamp_row()

    def _clamp_row(self) -> None:
        items = self.columns[self.col]
        if not items:
            self.row = 0
        else:
            self.row = max(0, min(self.row, len(items) - 1))

    def move_col(self, delta: int) -> None:
        self.col = (self.col + delta) % len(COL_META)
        self._clamp_row()

    def move_row(self, delta: int) -> None:
        items = self.columns[self.col]
        if not items:
            self.row = 0
            return
        self.row = max(0, min(self.row + delta, len(items) - 1))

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
        "selected": curses.A_REVERSE | curses.A_BOLD,
        "ready": curses.A_BOLD,
        "blocked": curses.A_BOLD,
        "in_progress": curses.A_BOLD,
        "done": curses.A_BOLD,
        "alert": curses.A_BOLD,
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
    pairs["in_progress"] = curses.color_pair(1) | curses.A_BOLD
    pairs["blocked"] = curses.color_pair(2) | curses.A_BOLD
    pairs["done"] = curses.color_pair(3) | curses.A_BOLD
    pairs["alert"] = curses.color_pair(4) | curses.A_BOLD
    return pairs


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


def _draw_board(
    stdscr: curses.window,
    state: TuiState,
    colors: dict[str, int],
) -> list[tuple[int, int, int, int, int, int]]:
    """Draw 4-column board. Returns clickable hit boxes (y1,y2,x1,x2,col,row)."""
    max_y, max_x = stdscr.getmaxyx()
    hits: list[tuple[int, int, int, int, int, int]] = []
    c = state.counts
    title = (
        f" HANDSHK  ready:{c.get('ready', 0)}  active:{c.get('in_progress', 0)}  "
        f"open:{c.get('open', 0)}  done:{c.get('done', 0)}  unread:{c.get('unread', 0)} "
    )
    _safe_addstr(stdscr, 0, 0, title, colors["header"])

    if max_x < 60 or max_y < 10:
        _safe_addstr(stdscr, 2, 1, "Terminal too small. Resize to at least 60x10.", colors["alert"])
        return hits

    n_cols = len(COL_META)
    col_w = max(14, (max_x - 1) // n_cols)
    inner_w = col_w - 2
    board_top = 2
    mailbox_h = 3 if state.unread and max_y >= 16 else 1
    board_bottom = max_y - mailbox_h - 3

    for ci, (label, key) in enumerate(COL_META):
        x = ci * col_w
        items = state.columns[ci]
        hdr_text = f" {label} ({len(items)}) ".center(col_w - 1)
        hdr_attr = colors[key]
        if ci == state.col:
            hdr_attr |= curses.A_UNDERLINE
        _safe_addstr(stdscr, board_top, x, hdr_text, hdr_attr)
        _safe_addstr(stdscr, board_top + 1, x, "-" * (col_w - 1), colors["dim"])

        y = board_top + 2
        if not items:
            _safe_addstr(stdscr, y, x + 1, "(empty)", colors["dim"])
        else:
            for ri, task in enumerate(items):
                if y + 2 >= board_bottom:
                    _safe_addstr(stdscr, board_bottom - 1, x + 1, f"+{len(items) - ri} more", colors["dim"])
                    break
                selected = ci == state.col and ri == state.row
                card_attr = colors["selected"] if selected else 0
                id_line = f"{task['id']} p{task['priority']}"
                if task.get("owner") and task["status"] == "in_progress":
                    id_line += f" @{task['owner']}"
                elif task.get("open_blockers"):
                    id_line += f" wait:{','.join(task['open_blockers'])}"
                elif task["status"] == "done" and task.get("commit_ref"):
                    id_line += f" {task['commit_ref']}"
                title_lines = textwrap.wrap(task["title"], width=max(8, inner_w))[:2] or [""]
                lines = [id_line, *title_lines]
                for offset, ln in enumerate(lines):
                    _safe_addstr(
                        stdscr,
                        y + offset,
                        x + 1,
                        _clip(ln, inner_w).ljust(inner_w),
                        card_attr if selected else (colors[key] if offset == 0 else 0),
                    )
                hits.append((y, y + len(lines) - 1, x, x + col_w - 1, ci, ri))
                y += len(lines) + 1

        # Draw column separator
        if ci < n_cols - 1:
            sep_x = x + col_w - 1
            for sy in range(board_top, board_bottom):
                _safe_addstr(stdscr, sy, sep_x, "|", colors["dim"])

    # Mailbox strip
    mb_y = board_bottom + 1
    if state.unread and max_y >= 16:
        _safe_addstr(stdscr, mb_y, 1, f"MAILBOX ({len(state.unread)} unread) - press i to open", colors["blocked"])
        for idx, m in enumerate(state.unread[:2]):
            ref = f" ({m['task_id']})" if m.get("task_id") else ""
            _safe_addstr(
                stdscr,
                mb_y + 1 + idx,
                2,
                f"#{m['id']} [{m['kind']}] {m['sender']}->{m['recipient']}{ref}: {m['body']}",
                0,
            )
    else:
        _safe_addstr(stdscr, mb_y, 1, "MAILBOX: no unread messages (press i for history, m to send)", colors["dim"])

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
        f" MAILBOX  unread:{state.counts.get('unread', 0)}  total:{len(state.all_messages)}  (a ack all | m send | Esc/q back) ",
        colors["header"],
    )
    if not state.all_messages:
        _safe_addstr(stdscr, 2, 2, "Mailbox is empty.", colors["dim"])
        return
    y = 2
    for m in reversed(state.all_messages):
        if y >= max_y - 2:
            break
        ref = f" ({m['task_id']})" if m.get("task_id") else ""
        tag = "[read]" if m.get("read_at") else "[new]"
        attr = colors["dim"] if m.get("read_at") else colors["blocked"]
        _safe_addstr(
            stdscr,
            y,
            2,
            f"#{m['id']} {tag} [{m['kind']}] {m['sender']}->{m['recipient']}{ref}: {m['body']}",
            attr,
        )
        y += 1


def _handle_action(stdscr: curses.window, state: TuiState, key: str) -> None:
    task = state.selected_task()
    if key == "a" and state.view == "inbox":
        acked = state.store.inbox(include_read=False, ack=True, limit=100)
        state.refresh()
        state.set_flash(f"Marked {len(acked)} message(s) read.")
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
        state.set_flash(f"Claimed {claimed['id']} as {claimed['owner']}")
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
    curses.mousemask(curses.ALL_MOUSE_EVENTS | curses.REPORT_MOUSE_POSITION)
    stdscr.keypad(True)
    stdscr.timeout(1500)
    colors = _init_colors()
    state = TuiState(store=store)
    hits: list[tuple[int, int, int, int, int, int]] = []

    while True:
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

        try:
            ch = stdscr.getch()
        except KeyboardInterrupt:
            return 0

        if ch == -1:
            state.refresh()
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
                        break
            continue

        if ch in (ord("q"), 27):
            if state.view != "board":
                state.view = "board"
                state.set_flash("Back to board.")
                continue
            return 0

        try:
            if ch in (curses.KEY_RIGHT, ord("l")) and state.view == "board":
                state.move_col(1)
            elif ch in (curses.KEY_LEFT, ord("h")) and state.view == "board":
                state.move_col(-1)
            elif ch in (curses.KEY_DOWN, ord("j")) and state.view == "board":
                state.move_row(1)
            elif ch in (curses.KEY_UP, ord("k")) and state.view == "board":
                state.move_row(-1)
            elif ch in (ord("\n"), ord("\r"), curses.KEY_ENTER) and state.view == "board":
                if state.selected_task():
                    state.view = "detail"
            elif ch == ord("i"):
                state.view = "board" if state.view == "inbox" else "inbox"
            elif ch in (ord("g"), ord("R")):
                state.refresh()
                state.set_flash("Refreshed.")
            elif ch in (ord("a"), ord("c"), ord("r"), ord("d"), ord("x"), ord("b"), ord("m")):
                _handle_action(stdscr, state, chr(ch))
        except HandshkError as exc:
            state.set_flash(f"error: {exc}")


def run_tui(store: Store) -> int:
    """Launch the interactive curses UI."""
    return curses.wrapper(_run_curses, store)
