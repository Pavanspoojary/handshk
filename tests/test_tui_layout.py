"""Tests for responsive Kanban board layout across terminal widths."""

from __future__ import annotations

import unittest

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

    def test_static_allocator_matches_tui_allocator(self) -> None:
        for usable in (72, 108, 150, 180):
            for counts in ([0, 0, 0, 12], [3, 1, 2, 5], [0, 2, 0, 8]):
                self.assertEqual(
                    _allocate_column_widths(usable, counts, gutter=1),
                    compute_column_widths(usable, counts, gutter=1),
                )


if __name__ == "__main__":
    unittest.main()
