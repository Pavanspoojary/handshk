"""Tests for handoff lifecycle tracking, explicit reviews, and personalized prime (hs-16)."""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from handshk.cli import main as cli_main
from handshk.mcp_server import handle_request
from handshk.store import HandshkError, Store


def _old_iso(hours_ago: float) -> str:
    ts = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours_ago)
    return ts.replace(microsecond=0).isoformat()


class CoordinationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.store, _ = Store.init(self.root)
        self._orig_cwd = Path.cwd()
        os.chdir(self.root)

    def tearDown(self) -> None:
        os.chdir(self._orig_cwd)
        self.store.close_db()
        self._tmp.cleanup()

    def _run_cli(self, *args: str) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(["--no-color", *args])
        return code, buf.getvalue()

    def test_handoff_distinguishes_delivered_read_claimed_completed_reviewed(self) -> None:
        t1 = self.store.add_task("Task delivered")
        t2 = self.store.add_task("Task read only")
        t3 = self.store.add_task("Task claimed")
        t4 = self.store.add_task("Task completed")
        t5 = self.store.add_task("Task reviewed")

        m1 = self.store.send_message("codex", "antigravity", "Pick up t1", task_id=t1["id"])
        m2 = self.store.send_message("codex", "antigravity", "Pick up t2", task_id=t2["id"])
        self.store.send_message("codex", "antigravity", "Pick up t3", task_id=t3["id"])
        self.store.send_message("codex", "antigravity", "Pick up t4", task_id=t4["id"])
        self.store.send_message("codex", "antigravity", "Pick up t5", task_id=t5["id"])

        # m2 read without claiming
        self.store.inbox(recipient="antigravity", message_ids=[m2["id"]], ack=True)
        # t3 claimed
        self.store.claim_task(t3["id"], agent="antigravity")
        # t4 completed without review
        self.store.claim_task(t4["id"], agent="antigravity")
        self.store.close_task(t4["id"], summary="Done t4", agent="antigravity")
        # t5 completed and reviewed
        self.store.claim_task(t5["id"], agent="antigravity")
        closed5 = self.store.close_task(t5["id"], summary="Done t5", agent="antigravity", review_by="codex")

        by_id = {
            h["id"]: h
            for h in self.store.handoff_status(recipient="antigravity", include_completed=True)
        }
        self.assertEqual(by_id[m1["id"]]["stage"], "delivered_unread")
        self.assertFalse(by_id[m1["id"]]["read"])
        self.assertFalse(by_id[m1["id"]]["claimed"])

        self.assertEqual(by_id[m2["id"]]["stage"], "read_unclaimed")
        self.assertTrue(by_id[m2["id"]]["read"])
        self.assertFalse(by_id[m2["id"]]["claimed"])

        self.assertEqual(by_id[m2["id"] + 1]["stage"], "claimed")
        self.assertTrue(by_id[m2["id"] + 1]["claimed"])
        self.assertFalse(by_id[m2["id"] + 1]["completed"])

        self.assertEqual(by_id[m2["id"] + 2]["stage"], "completed")
        self.assertTrue(by_id[m2["id"] + 2]["completed"])
        self.assertIsNone(by_id[m2["id"] + 2]["review_outcome"])

        self.assertEqual(by_id[m2["id"] + 3]["stage"], "awaiting_review")
        self.assertEqual(by_id[m2["id"] + 3]["review_outcome"], "pending")

        rev = self.store.resolve_review(
            closed5["review"]["id"], reviewer="codex", outcome="approved", note="Looks good"
        )
        self.assertEqual(rev["status"], "approved")

        after = {
            h["id"]: h
            for h in self.store.handoff_status(recipient="antigravity", include_completed=True)
        }
        self.assertEqual(after[m2["id"] + 3]["stage"], "reviewed")
        self.assertEqual(after[m2["id"] + 3]["review_outcome"], "approved")

        # Completed and reviewed handoffs are hidden by default.
        active_stages = {h["stage"] for h in self.store.handoff_status(recipient="antigravity")}
        self.assertNotIn("completed", active_stages)
        self.assertNotIn("reviewed", active_stages)

    def test_stale_handoffs_and_two_agent_isolation(self) -> None:
        t_ag = self.store.add_task("AG task", priority=1)
        t_cx = self.store.add_task("CX task", priority=1)

        m_old = self.store.send_message("codex", "antigravity", "Old handoff", task_id=t_ag["id"])
        self.store._conn.execute(
            "UPDATE messages SET created_at = ? WHERE id = ?",
            (_old_iso(48), m_old["id"]),
        )
        # Read without claim, still stale!
        self.store.inbox(recipient="antigravity", message_ids=[m_old["id"]], ack=True)

        self.store.claim_task(t_cx["id"], agent="codex")
        self.store.send_message("antigravity", "codex", "Fresh note", kind="note")
        rev = self.store.request_review(t_cx["id"], reviewer="antigravity", requester="codex", note="Check diff")

        ag_brief = self.store.prime(agent="antigravity", limit=3, stale_hours=24)
        cx_brief = self.store.prime(agent="codex", limit=3, stale_hours=24)

        self.assertEqual(ag_brief["agent"], "antigravity")
        self.assertEqual(len(ag_brief["owned"]), 0)
        self.assertEqual([r["id"] for r in ag_brief["pending_reviews"]], [rev["id"]])
        self.assertEqual([h["id"] for h in ag_brief["stale_handoffs"]], [m_old["id"]])
        self.assertTrue(any("review #" in a for a in ag_brief["next_actions"]))
        self.assertTrue(any("stale handoff" in a for a in ag_brief["next_actions"]))

        self.assertEqual(cx_brief["agent"], "codex")
        self.assertEqual([t["id"] for t in cx_brief["owned"]], [t_cx["id"]])
        self.assertEqual(cx_brief["pending_reviews"], [])
        self.assertEqual(cx_brief["stale_handoffs"], [])

    def test_more_than_three_competing_tasks_bounded_by_limit(self) -> None:
        tasks = [self.store.add_task(f"Competing {i}", priority=1) for i in range(5)]
        for t in tasks:
            m = self.store.send_message("codex", "antigravity", f"Handle {t['id']}", task_id=t["id"])
            self.store._conn.execute(
                "UPDATE messages SET created_at = ? WHERE id = ?",
                (_old_iso(30), m["id"]),
            )
        review_tasks = [self.store.add_task(f"Review {i}", priority=1) for i in range(4)]
        for t in review_tasks:
            self.store.request_review(t["id"], reviewer="antigravity", requester="codex", note="Review")

        brief = self.store.prime(agent="antigravity", limit=3, stale_hours=24)
        self.assertEqual(len(brief["ready"]), 3)
        self.assertEqual(len(brief["pending_reviews"]), 3)
        self.assertEqual(len(brief["stale_handoffs"]), 3)
        self.assertEqual(len(brief["next_actions"]), 3)
        self.assertEqual(len(brief["unread"]), 3)

    def test_review_validation_and_changes_requested_notification(self) -> None:
        t = self.store.add_task("Fix parser")
        self.store.claim_task(t["id"], agent="antigravity")
        closed = self.store.close_task(t["id"], summary="Patched parser", agent="antigravity", review_by="codex")
        rev_id = closed["review"]["id"]

        with self.assertRaises(HandshkError):
            self.store.resolve_review(rev_id, reviewer="antigravity", outcome="approved")

        resolved = self.store.resolve_review(
            rev_id, reviewer="codex", outcome="changes_requested", note="Add edge test"
        )
        self.assertEqual(resolved["status"], "changes_requested")
        self.assertIsNotNone(resolved["resolved_at"])

        with self.assertRaises(HandshkError):
            self.store.resolve_review(rev_id, reviewer="codex", outcome="approved")

        inbox = self.store.inbox(recipient="antigravity", include_read=False)
        self.assertTrue(any("[changes_requested]" in m["body"] and "Add edge test" in m["body"] for m in inbox))

    def test_cli_and_mcp_parity(self) -> None:
        t = self.store.add_task("CLI MCP task")
        code, _ = self._run_cli("claim", t["id"], "--as", "antigravity")
        self.assertEqual(code, 0)
        code, close_out = self._run_cli(
            "close", t["id"], "--summary", "Shipped", "--as", "antigravity", "--review-by", "codex", "--json"
        )
        self.assertEqual(code, 0)
        closed = json.loads(close_out)
        rev_id = closed["review"]["id"]

        code, prime_out = self._run_cli("prime", "--for", "codex", "--json")
        self.assertEqual(code, 0)
        brief = json.loads(prime_out)
        self.assertEqual([r["id"] for r in brief["pending_reviews"]], [rev_id])

        code, prime_text = self._run_cli("prime", "--for", "codex")
        self.assertEqual(code, 0)
        self.assertIn("PENDING REVIEWS:", prime_text)
        self.assertIn("NEXT ACTIONS:", prime_text)

        mcp_list = handle_request(
            self.store,
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "handshk_review", "arguments": {"action": "list", "reviewer": "codex"}}},
        )
        self.assertFalse(mcp_list["result"]["isError"])
        revs = json.loads(mcp_list["result"]["content"][0]["text"])
        self.assertEqual([r["id"] for r in revs], [rev_id])

        mcp_resolve = handle_request(
            self.store,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "handshk_review",
                    "arguments": {"action": "resolve", "review_id": rev_id, "reviewer": "codex", "outcome": "approved", "note": "LGTM"},
                },
            },
        )
        self.assertFalse(mcp_resolve["result"]["isError"])
        self.assertEqual(json.loads(mcp_resolve["result"]["content"][0]["text"])["status"], "approved")

        mcp_handoffs = handle_request(
            self.store,
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "handshk_handoffs", "arguments": {"include_completed": True}}},
        )
        self.assertFalse(mcp_handoffs["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
