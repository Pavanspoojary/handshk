import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from handshk.cli import main
from handshk.dashboard import dashboard, render
from handshk.store import HandshkError, Store
from handshk.ui import Palette


class DashboardTests(unittest.TestCase):
    def test_multiple_boards_and_unlimited_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, second, link = [Path(tmp) / name for name in ("one", "two", "linked")]
            with Store.init(first)[0] as a, Store.init(second)[0] as b:
                link.joinpath(".handshk").mkdir(parents=True)
                link.joinpath(".handshk/state.db").symlink_to(a.path)
                for i in range(105):
                    a.add_task(str(i))
                b.add_task("another hs-1")
                a.add_task("wait", blocked_by=["hs-1"])
                a.claim_task("hs-1", "agent")
                for i in range(33):
                    a.send_message("x", "y", "review", "review", "hs-1")
                a.send_message("x", "y", "note", "note")
                buf = io.StringIO()
                with redirect_stdout(buf):
                    self.assertEqual(main(["dashboard", str(first), str(second), str(link),
                                           "--limit", "1", "--json"]), 0)
                one, two = json.loads(buf.getvalue())
                self.assertEqual(len(one["ready"]), 104)
                self.assertEqual(one["blocked"][0]["blockers"], ["hs-1"])
                self.assertEqual(two["ready"][0]["id"], "hs-1")
                self.assertEqual(len(one["unread_reviews"]), 33)
                self.assertEqual(a.counts()["unread"], 34)
                output = render(one, Palette(True), 1, 100)
                self.assertIn("+103 more", output)
                self.assertIn("Comparison is partial", output)
                with self.assertRaises(HandshkError):
                    dashboard([first / "missing"])

    def test_parallel_candidates_and_live_refresh(self):
        with tempfile.TemporaryDirectory() as tmp, Store.init(Path(tmp))[0] as board:
            for name, path in (("one", "a"), ("two", "a"), ("three", "a"),
                               ("four", "b"), ("five", "b")):
                board.add_task(name, files=[path])
            board.claim_task("hs-1", "x")
            board.claim_task("hs-2", "y")
            board.send_message("x", "y", "unsafe\033[2J", "review")
            view = dashboard([Path(tmp)])[0]
            self.assertEqual(view["active_overlaps"], {"a": ["hs-1", "hs-2"]})
            self.assertEqual([t["overlaps"] for t in view["ready"]],
                             [["hs-1", "hs-2"], [], ["hs-4"]])
            self.assertNotIn("\033", render(view, Palette(True), 10, 100))
            buf = io.StringIO()
            with redirect_stdout(buf), patch.object(buf, "isatty", return_value=True), \
                    patch("time.sleep", side_effect=[None, KeyboardInterrupt]):
                self.assertEqual(main(["dashboard", tmp, "--watch"]), 0)
            self.assertEqual(buf.getvalue().count("2 active"), 2)
            self.assertEqual(board.counts()["unread"], 1)
