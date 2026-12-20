"""Unit tests for HANDSHK store, CLI, and stdio MCP server."""

from __future__ import annotations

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


class TestHandshkStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.store, created = Store.init(self.root)
        self.assertTrue(created)

    def tearDown(self) -> None:
        self.store.close_db()
        self._tmp.cleanup()

    def test_init_is_idempotent(self) -> None:
        again, created = Store.init(self.root)
        try:
            self.assertFalse(created)
            self.assertEqual(again.counts()["open"], 0)
        finally:
            again.close_db()

    def test_dependency_graph_and_unblock_on_close(self) -> None:
        t1 = self.store.add_task("Build auth API", priority=1)
        t2 = self.store.add_task("Build login UI", blocked_by=[t1["id"]], priority=2)

        self.assertEqual([t["id"] for t in self.store.ready_tasks()], [t1["id"]])

        with self.assertRaises(HandshkError):
            self.store.claim_task(t2["id"], "antigravity")

        claimed = self.store.claim_task(t1["id"], "antigravity")
        self.assertEqual(claimed["status"], "in_progress")
        self.assertEqual(claimed["owner"], "antigravity")

        with self.assertRaises(HandshkError):
            self.store.claim_task(t1["id"], "codex")

        # Same owner can re-claim cleanly.
        reclaimed = self.store.claim_task(t1["id"], "antigravity")
        self.assertEqual(reclaimed["owner"], "antigravity")

        closed = self.store.close_task(
            t1["id"],
            summary="Added /login and token issuance with tests.",
            files=["api/auth.py"],
            commit_ref="abc1234",
        )
        self.assertEqual(closed["status"], "done")
        self.assertEqual(closed["unblocked"], [t2["id"]])
        self.assertEqual([t["id"] for t in self.store.ready_tasks()], [t2["id"]])

    def test_close_requires_summary(self) -> None:
        t1 = self.store.add_task("Write tests")
        with self.assertRaises(HandshkError):
            self.store.close_task(t1["id"], summary="   ")

    def test_missing_blocker_rejected(self) -> None:
        with self.assertRaises(HandshkError):
            self.store.add_task("Orphan task", blocked_by=["hs-999"])

    def test_mailbox_peek_and_ack(self) -> None:
        t1 = self.store.add_task("Refactor parser")
        m1 = self.store.send_message(
            sender="codex",
            recipient="antigravity",
            body="Handle edge case for empty input.",
            kind="handoff",
            task_id=t1["id"],
        )
        self.store.send_message(
            sender="antigravity",
            recipient="codex",
            body="Ready for diff review.",
            kind="review",
            task_id=t1["id"],
        )

        # Peek does not mark read.
        peek1 = self.store.inbox(recipient="antigravity")
        self.assertEqual([m["id"] for m in peek1], [m1["id"]])
        self.assertIsNone(peek1[0]["read_at"])
        self.assertEqual(len(self.store.inbox(recipient="antigravity")), 1)

        # Ack marks read.
        acked = self.store.inbox(recipient="antigravity", ack=True)
        self.assertIsNotNone(acked[0]["read_at"])
        self.assertEqual(self.store.inbox(recipient="antigravity"), [])
        self.assertEqual(len(self.store.inbox(recipient="antigravity", include_read=True)), 1)

        # Other recipient still unread.
        self.assertEqual(len(self.store.inbox(recipient="codex")), 1)

    def test_prime_caps_output(self) -> None:
        for i in range(6):
            t = self.store.add_task(f"Task {i}")
            if i < 4:
                self.store.close_task(t["id"], summary=f"Done {i}")
        for i in range(5):
            self.store.send_message("codex", "antigravity", f"Note {i}", kind="note")

        brief = self.store.prime(agent="antigravity", limit=2)
        self.assertEqual(len(brief["ready"]), 2)
        self.assertEqual(len(brief["recent_done"]), 2)
        self.assertEqual(len(brief["unread"]), 2)
        self.assertEqual(brief["counts"]["unread"], 5)


class TestHandshkCliAndMcp(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._prev_cwd = Path.cwd()
        os.chdir(self.root)

    def tearDown(self) -> None:
        os.chdir(self._prev_cwd)
        self._tmp.cleanup()

    def _run_cli(self, *args: str) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(list(args))
        return code, buf.getvalue()

    def test_cli_round_trip(self) -> None:
        code, out = self._run_cli("init", "--json")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["created"])

        code, out = self._run_cli("add", "First task", "--priority", "1", "--json")
        self.assertEqual(code, 0)
        t1 = json.loads(out)["id"]

        code, out = self._run_cli("send", "Start with tests", "--from", "codex", "--to", "antigravity", "--task", t1, "--json")
        self.assertEqual(code, 0)

        code, out = self._run_cli("prime", "--for", "antigravity")
        self.assertEqual(code, 0)
        self.assertIn("HANDSHK |", out)
        self.assertIn(t1, out)
        self.assertIn("Start with tests", out)

    def test_mcp_protocol_flow(self) -> None:
        store, _ = Store.init(self.root)
        try:
            init_resp = handle_request(
                store, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            )
            self.assertEqual(init_resp["result"]["serverInfo"]["name"], "handshk")

            list_resp = handle_request(
                store, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
            )
            tool_names = {t["name"] for t in list_resp["result"]["tools"]}
            self.assertIn("handshk_prime", tool_names)
            self.assertIn("handshk_send", tool_names)

            add_resp = handle_request(
                store,
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "handshk_add", "arguments": {"title": "Via MCP"}},
                },
            )
            self.assertFalse(add_resp["result"]["isError"])
            created = json.loads(add_resp["result"]["content"][0]["text"])
            self.assertEqual(created["id"], "hs-1")

            # Notification returns None.
            self.assertIsNone(
                handle_request(store, {"jsonrpc": "2.0", "method": "notifications/initialized"})
            )

            # Error path surfaces cleanly.
            err_resp = handle_request(
                store,
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "handshk_claim", "arguments": {"task_id": "hs-404", "agent": "codex"}},
                },
            )
            self.assertTrue(err_resp["result"]["isError"])
        finally:
            store.close_db()


if __name__ == "__main__":
    unittest.main()
