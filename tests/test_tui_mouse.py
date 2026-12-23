"""Pointer navigation using real board data and terminal coordinates."""

import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from unittest.mock import Mock, patch

from handshk import tui
from handshk.store import Store


@unittest.skipIf(tui.curses is None, "requires curses")
class MouseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, _ = Store.init(Path(tmp.name))
        self.addCleanup(self.store.close_db)
        for i in range(10):
            self.store.add_task(f"Task {i}", files=["demo.txt"])
        self.store.send_message("a", "b", "First")
        self.store.send_message("b", "a", "Second")
        self.state = tui.TuiState(self.store)
        self.win = Mock()
        self.colors = defaultdict(int)

    def draw(self, width=150):
        self.win.getmaxyx.return_value = (30, width)
        self.state.targets.clear()
        self.hits, self.lanes = tui._draw_board(self.win, self.state, self.colors)
        tui._footer(self.win, self.state, self.colors, self.hits)

    def click(self, x, y):
        return tui._click(self.state, self.hits, self.lanes, x, y)

    def test_single_click_after_scroll_and_resize(self):
        self.draw()
        self.state.scroll_col(0, 3)
        self.draw()
        self.assertNotIn(ord("c"), [t[-1] for t in self.state.targets])
        top, bottom, left, right, col, index = self.hits[1]
        self.assertEqual(self.click(left - 1, top), -1)
        self.assertEqual(self.click(left, bottom + 1), -1)
        self.assertEqual(self.click(right, top), 10)
        self.assertEqual(self.state.row, index)
        self.assertEqual(self.click(self.lanes[2][2]+1, 1), 0)
        self.assertEqual(self.state.col, 2)
        self.draw(65)
        self.assertEqual(self.click(3, 1), 0)
        self.assertEqual(self.state.col, 0)
        self.assertEqual(self.state.row, index)
        self.assertEqual(self.click(60, 29), ord(">"))
        self.state.footer_page += 1
        self.draw(65)
        self.assertIn(10, [t[-1] for t in self.state.targets])

    def test_preview_and_ack_are_separate(self):
        self.draw()
        self.click(5, self.lanes[0][1] + 3)
        self.assertEqual(self.state.view, "message")
        self.assertEqual(self.state.selected_message()["body"], "First")
        self.assertEqual(self.store.counts()["unread"], 2)
        self.store.send_message("b", "a", "New")
        self.state.refresh()
        tui._handle_action(self.win, self.state, "a")
        self.assertEqual({m["body"] for m in self.store.inbox()}, {"Second", "New"})

    def test_archive_controls_are_read_only(self):
        self.state.view = "detail"
        task = self.state.selected_task()
        task["source"] = "archive"
        self.assertEqual(tui._actions(self.state), [("Esc", "Back"), ("f", "View files")])
        tui._handle_action(self.win, self.state, "c")
        self.assertEqual(self.store.counts()["in_progress"], 0)

    def test_native_press_release_duplicate_and_raw_wheel(self):
        c = tui.curses
        pointer = self.state.pointer
        flags = [c.BUTTON1_PRESSED, c.BUTTON1_RELEASED, c.BUTTON1_CLICKED]
        with patch.object(c, "getmouse", side_effect=[(0, 4, 5, 0, f) for f in flags]):
            self.assertEqual(pointer.read(self.win, c.KEY_MOUSE), (4, 5, 0))
            self.assertEqual(pointer.read(self.win, c.KEY_MOUSE), -1)
            self.assertEqual(pointer.read(self.win, c.KEY_MOUSE), -1)
        for report, expected in [("[<0;2;3M", (1, 2, 0)), ("[<0;2;3m", -1),
                                 ("[<65;9;3M", (8, 2, 1)), ("[<72;9;3M", (8, 2, -1))]:
            self.win.getch.side_effect = map(ord, report)
            self.assertEqual(pointer.read(self.win, 27), expected)

    def test_macos_mouse_modes_restore_on_exit(self):
        output = Mock()
        output.isatty.return_value = True
        with patch.object(tui.sys, "platform", "darwin"), patch.object(tui.sys, "stdout", output), \
             patch.object(tui.curses, "mousemask") as mousemask, \
             patch.object(tui, "_event_loop", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                tui._run_curses(self.win, self.store)

        mousemask.assert_not_called()
        self.win.refresh.assert_called_once()
        sequences = "".join(call.args[0] for call in output.write.call_args_list)
        self.assertEqual(sequences, "\033[?1007h\033[?1006h\033[?1002h\033[?1002l\033[?1006l\033[?1007l")

    def test_mouse_event_loop(self):
        c = tui.curses
        self.win.getmaxyx.return_value = (30, 150)
        # Second card, files, back twice, settings, toggle, save, search, cancel, quit.
        points = [(5, 9), (15, 29), (2, 29), (5, 29), (25, 29), (49, 11),
                  (49, 14), (13, 29), (144, 29), (3, 29)]
        self.win.getch.side_effect = [c.KEY_MOUSE] * (len(points) - 1)
        self.win.get_wch.side_effect = ["X", c.KEY_MOUSE]
        initial = self.store.archive_settings()[0]
        with patch.object(c, "getmouse", side_effect=[(0, x, y, 0, c.BUTTON1_PRESSED)
                                                     for x, y in points]), \
             patch.object(c, "curs_set"), patch.object(tui, "_init_colors", return_value=self.colors):
            self.assertEqual(tui._event_loop(self.win, self.store), 0)
        output = [call.args[2] for call in self.win.addstr.call_args_list]
        self.assertIn("demo.txt", output)
        self.assertIn("Done + archive: ", output)
        self.assertNotEqual(self.store.archive_settings()[0], initial)
