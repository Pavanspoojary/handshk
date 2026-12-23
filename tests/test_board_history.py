"""Full-screen board history and task-only retention."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from handshk.dashboard import dashboard
from handshk.store import Store
from handshk.tui import TuiState


class BoardHistoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store, _ = Store.init(self.root)
        self.addCleanup(self.store.close_db)

    def completed(self, title):
        task = self.store.add_task(title)
        self.store.close_task(task["id"], "finished", commit_ref="a1b2c3d")
        self.store._conn.execute("UPDATE tasks SET updated_at='2020-01-01T00:00:00+00:00' WHERE id=?",
                                 (task["id"],))
        return task["id"]

    def test_done_paging_and_selection(self):
        for i in range(122):
            self.completed(f"Task {i}")
        new = self.store.add_task("Latest", priority=3)
        self.store.close_task(new["id"], "ok")
        state = TuiState(self.store)
        self.assertEqual(state.selected_task()["id"], new["id"])
        self.assertLess(len(state.columns[3]), 123)
        for _ in range(122):
            state.move_row(1)
        self.assertEqual(state.row, 122)
        self.assertEqual(len({t["id"] for t in state.columns[3]}), 123)
        previous = state.selected_task()["id"]
        with Store(self.root) as other:
            other.close_task(other.add_task("New arrival")["id"], "ok")
        self.assertTrue(state.refresh_if_changed())
        self.assertEqual(state.selected_task()["id"], previous)
        state.search("latest")
        self.assertEqual(state.selected_task()["id"], new["id"])
        state.search("")
        self.assertEqual(state.counts["done"], 124)

    def test_auto_retains_mail_review_and_graph_links(self):
        old = self.completed("Historical changes")
        pending = self.completed("Pending")
        unread = self.completed("Unread")
        dependent = self.store.add_task("Follow-up", blocked_by=[old])
        self.store.add_decision("Decision", "Reason", task_id=old)
        review = self.store.request_review(old, "b", "a")
        self.store.resolve_review(review["id"], "b", "approved")
        self.store.request_review(pending, "b", "a")
        for agent in ("a", "b"):
            self.store.inbox(recipient=agent, ack=True)
        self.store.send_message("a", "b", "keep me", task_id=unread)
        mail = self.store.inbox(include_read=True)
        self.assertEqual(self.store.archive_settings(), (False, 30))
        self.assertEqual(self.store.auto_archive(), 0)
        self.store.set_archive_settings(True, 7)
        with Store(self.root) as other:
            self.assertEqual(other.archive_settings(), (True, 7))
            self.assertEqual(other.auto_archive(), 1)
        self.assertEqual(self.store.inbox(include_read=True), mail)
        self.assertEqual(self.store.list_decisions()[0]["task_id"], old)
        self.assertEqual(self.store.get_task(dependent["id"])["blocked_by"], [old])
        self.assertEqual(self.store.pending_reviews()[0]["task_id"], pending)
        self.assertEqual(self.store._conn.execute("SELECT count(*) FROM reviews").fetchone()[0], 2)
        self.assertEqual(dashboard([self.root])[0]["done"], 2)
        self.assertEqual(self.store.counts()["done"], 2)
        self.assertEqual(self.store.search("Historical")["tasks"], [])
        for query in (old, "historical", "a1B2C3D"):
            matches = self.store.search_done(query)
            self.assertEqual([t["id"] for t in matches if t.get("source") == "archive"], [old])
        self.completed("Due tomorrow")
        self.assertEqual(self.store.auto_archive(), 0)
        self.assertEqual(self.store.integrity_check(), "ok")
        self.assertFalse(self.store._conn.execute("PRAGMA foreign_key_check").fetchall())

    def test_auto_retry_after_interruption(self):
        old = self.completed("Retry")
        self.store.set_archive_settings(True, 30)
        write = self.store._write_archive_atomic

        def interrupt(*args):
            write(*args)
            raise OSError("interrupted")

        with patch.object(self.store, "_write_archive_atomic", side_effect=interrupt):
            with self.assertRaises(OSError):
                self.store.auto_archive()
        self.assertEqual(self.store.get_task(old)["status"], "done")
        self.assertEqual(self.store.auto_archive(), 1)
        self.assertEqual(len(self.store.search_done("retry")), 1)
        self.assertEqual(len((self.store.path.parent / "archive.jsonl").read_text().splitlines()), 1)
