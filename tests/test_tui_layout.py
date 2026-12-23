"""Tests for responsive Kanban board layout across terminal widths."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from handshk.board import cells, group_tasks, layout, layout_with_lanes
from handshk.tui import TuiState, _draw_board

from handshk.tui import compute_column_widths
from handshk.ui import Palette, _allocate_column_widths, format_board


def _make_task(tid: str, status: str = "done", title: str = "Sample task title") -> dict:
    return {
        "id": tid,
        "title": title,
        "status": status,
        "priority": 1,
        "owner": "antigravity" if status == "in_progress" else None,
        "open_blockers": [],
        "commit_ref": "abc1234" if status == "done" else "",
    }


class ResponsiveLayoutTests(unittest.TestCase):
    def test_wheel_animation_moves_each_lane_by_one_line_with_matching_click_bounds(self):
        columns = [[_make_task(f"hs-{lane * 20 + i}") for i in range(12)] for lane in range(4)]
        counts = dict(ready=12, open=24, in_progress=12, done=12, unread=0)
        for lane in range(4):
            with self.subTest(lane=lane):
                scroll = [0] * 4
                _, original, lanes = layout_with_lanes(
                    columns, [], counts, 140, 24, selected=(0, 0), scroll=scroll,
                )
                scroll[lane] = 1
                rows, middle, _ = layout_with_lanes(
                    columns, [], counts, 140, 24, selected=(0, 0), scroll=scroll,
                    follow_selection=False, display_scroll={lane: 1 / 6},
                )
                self.assertEqual(scroll[lane], 1)
                self.assertEqual([h for h in middle if h[4] != lane],
                                 [h for h in original if h[4] != lane])
                first, second = [h for h in middle if h[4] == lane][:2]
                self.assertEqual(first[0], lanes[lane][0] + 1)
                self.assertEqual(second[0], next(h[0] for h in original if h[-2:] == (lane, 1)) - 1)
                self.assertTrue(all(lanes[lane][0] < h[0] <= h[1] < lanes[lane][1]
                                    for h in middle if h[4] == lane))
                self.assertEqual(len(rows), 24)

    def test_tui_column_widths_fill_exact_terminal_width(self) -> None:
        for usable in (72, 80, 100, 120, 160, 198):
            for counts in ([0, 0, 0, 14], [2, 0, 2, 10], [1, 1, 1, 1], [0, 0, 0, 0]):
                widths = compute_column_widths(usable, counts, gutter=1)
                self.assertEqual(sum(widths) + 3, usable, f"usable={usable} counts={counts}")
                self.assertTrue(all(w >= 14 for w in widths))

    def test_empty_columns_yield_space_without_overstretching(self) -> None:
        widths = compute_column_widths(205, [0, 0, 0, 14], gutter=1)
        # Populated column is wider than empty columns, but stays balanced (no 140-col ribbon).
        self.assertGreater(widths[3], widths[0])
        self.assertLessEqual(widths[3], 72)
        self.assertGreaterEqual(widths[0], 40)
        self.assertEqual(sum(widths) + 3, 205)

        w160 = compute_column_widths(160, [0, 0, 0, 14], gutter=1)
        self.assertGreater(w160[3], w160[0])
        self.assertLessEqual(w160[3], 60)

    def test_static_board_aligns_columns_and_mailbox_flush(self) -> None:
        pal = Palette(force_no_color=True)
        tasks = [
            _make_task("hs-1", status="done", title="Restore session memory and decisions across archives"),
            _make_task("hs-2", status="done", title="Coordinate agent handoffs and personal reviews"),
        ]
        unread = [
            {"id": 1, "kind": "review", "sender": "antigravity", "recipient": "codex", "task_id": "hs-1", "body": "Ready for review"}
        ]
        counts = {"open": 0, "ready": 0, "in_progress": 0, "done": 2, "unread": 1}

        for width in (80, 120, 165):
            rendered = format_board(tasks, unread, counts, pal=pal, term_width=width)
            lines = rendered.splitlines()
            # Top column border line and mailbox top border line must match exact width.
            col_top = lines[1]
            mb_top = next(ln for ln in lines if ln.startswith("╭─ MAILBOX"))
            self.assertEqual(len(col_top), width, f"col width mismatch at {width}")
            self.assertEqual(len(mb_top), width, f"mailbox width mismatch at {width}")

        # Narrow stacked view renders cleanly without column overflow.
        narrow = format_board(tasks, unread, counts, pal=pal, term_width=52)
        self.assertIn("✓ DONE (2)", narrow)
        self.assertNotIn("╭───", narrow.splitlines()[1])

    def test_done_stays_vertical_and_fits_short_terminals(self) -> None:
        tasks = [_make_task(f"hs-{n}", title="Archive " + "界" * 40) for n in range(14)]
        counts = dict(open=0, ready=0, in_progress=0, done=14, unread=3)
        messages = [dict(id=i, sender="a", recipient="b", kind="review", body="ok") for i in range(3)]
        for width, height in ((205, 64), (108, 24), (80, 24)):
            board = format_board(tasks, messages, counts, Palette(True), width, height)
            self.assertGreater(board.count("hs-"), 0)
            self.assertTrue(all(line.count("hs-") <= 1 for line in board.splitlines()))
            self.assertIn("DONE", board)
            self.assertIn("READY", board)
            self.assertNotIn("no tasks", board)
            self.assertIn("MAILBOX", board)
            self.assertLessEqual(len(board.splitlines()), height - 2)
            self.assertTrue(all(cells(line) <= width for line in board.splitlines()))
            if width == 205:
                self.assertEqual(board.splitlines()[1].count("╭"), 4)

    def test_mixed_lanes_fit_and_keep_selection_visible(self) -> None:
        tasks = [_make_task(f"hs-{n}", ("open", "blocked", "in_progress", "done")[n % 4],
                            "表 é" * 20 + "\n") for n in range(48)]
        counts = dict(open=24, ready=12, in_progress=12, done=12, unread=0)
        cols = group_tasks(tasks)
        scroll = [0] * 4
        for width, height in ((205, 50), (99, 8), (80, 12), (32, 6), (12, 4), (155, 32)):
            rows, hits = layout(cols, [], counts, width, height, selected=(2, 11), scroll=scroll)
            self.assertLessEqual(len(rows), height)
            self.assertTrue(all(sum(cells(text) for _, text in row) <= width for row in rows))
            self.assertIn((2, 11), [h[-2:] for h in hits])
            for top, bottom, left, right, ci, ri in hits:
                self.assertTrue(0 <= top <= bottom < height)
                self.assertTrue(0 <= left <= right < width)
                self.assertIn(cols[ci][ri]["id"], "".join(text for line in rows[top:bottom+1] for _, text in line))

    def test_navigation_reflows_on_resize(self) -> None:
        store = Mock()
        store.list_tasks.return_value = [_make_task(f"hs-{n}") for n in range(14)]
        store.inbox.return_value = []
        store.counts.return_value = dict(open=0, ready=0, in_progress=0, done=14, unread=0)
        state = TuiState(store)
        self.assertEqual(state.col, 3)
        win = Mock()
        win.getmaxyx.return_value = (48, 205)
        _draw_board(win, state, {"selected_border": 0})
        state.move_col(1)
        self.assertEqual(state.col, 0)
        state.move_col(-1)
        state.move_row(5)
        self.assertEqual(state.row, 5)
        win.getmaxyx.return_value = (7, 35)
        hits, _ = _draw_board(win, state, {"selected_border": 0})
        self.assertIn((3, 5), [h[-2:] for h in hits])
        state.move_row(1)
        self.assertEqual(state.row, 6)

    def test_layout_with_lanes_covers_all_columns_and_scrollbar(self) -> None:
        tasks = [
            _make_task(f"hs-{n}", ("open", "blocked", "in_progress", "done")[n % 4])
            for n in range(40)
        ]
        counts = dict(open=20, ready=10, in_progress=10, done=10, unread=0)
        cols = group_tasks(tasks)
        scroll = [0, 0, 0, 0]
        rows, _, lanes = layout_with_lanes(cols, [], counts, 140, 24, selected=(0, 0), scroll=scroll)
        self.assertEqual([ln[4] for ln in lanes], [0, 1, 2, 3])
        for y1, y2, x1, x2, _ in lanes:
            self.assertTrue(0 <= y1 <= y2 < 24)
            self.assertTrue(0 <= x1 <= x2 < 140)
        # Overflowing columns render scrollbar thumb on their right border.
        rendered = "\n".join("".join(t for _, t in row) for row in rows)
        self.assertIn("┃", rendered)

        # When all cards fit, no scrollbar thumb is rendered.
        small = [_make_task("hs-1", "open")]
        s_rows, _, s_lanes = layout_with_lanes(
            group_tasks(small), [], dict(open=1, ready=1, in_progress=0, done=0, unread=0),
            140, 24, selected=(0, 0), scroll=[0, 0, 0, 0],
        )
        self.assertEqual([ln[4] for ln in s_lanes], [0, 1, 2, 3])
        s_rendered = "\n".join("".join(t for _, t in row) for row in s_rows)
        self.assertNotIn("┃", s_rendered)

    def test_independent_scroll_col_and_follow_selection(self) -> None:
        tasks = [
            _make_task(f"hs-{n}", ("open", "blocked", "in_progress", "done")[n % 4])
            for n in range(48)
        ]
        store = Mock()
        store.list_tasks.return_value = tasks
        store.inbox.return_value = []
        store.counts.return_value = dict(open=24, ready=12, in_progress=12, done=12, unread=0)
        state = TuiState(store)
        state.col = 0
        state.row = 0

        # Scrolling up at top is a clamped no-op.
        self.assertFalse(state.scroll_col(0, -1))
        self.assertEqual(state.col_scroll[0], 0)

        # Scroll column 3 independently without changing active column or row.
        self.assertTrue(state.scroll_col(3, 4))
        self.assertEqual(state.col, 0)
        self.assertEqual(state.row, 0)
        self.assertEqual(state.col_scroll[3], 4)
        self.assertFalse(state.follow_selection)

        # Viewport stays at scroll=4 when follow_selection=False even on active column.
        state.scroll_col(0, 3)
        self.assertEqual(state.col_scroll[0], 3)
        layout_with_lanes(
            state.columns, [], state.counts, 140, 20,
            selected=(state.col, state.row), scroll=state.col_scroll,
            follow_selection=state.follow_selection,
        )
        self.assertEqual(state.col_scroll[0], 3)

        # Keyboard navigation re-enables follow_selection.
        state.move_row(1)
        self.assertTrue(state.follow_selection)

    def test_static_allocator_matches_tui_allocator(self) -> None:
        for usable in (72, 108, 150, 180):
            for counts in ([0, 0, 0, 12], [3, 1, 2, 5], [0, 2, 0, 8]):
                self.assertEqual(
                    _allocate_column_widths(usable, counts, gutter=1),
                    compute_column_widths(usable, counts, gutter=1),
                )


if __name__ == "__main__":
    unittest.main()
