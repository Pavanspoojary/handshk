"""Unit tests for HANDSHK store, CLI, and stdio MCP server."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from handshk.cli import _run_setup, main as cli_main
from handshk.mcp_server import handle_request
from handshk.store import HandshkError, Store
from handshk.tui import TuiState, compute_visible_window, group_tasks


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

    def test_block_cycle_release_and_reply(self) -> None:
        t1 = self.store.add_task("Step A")
        t2 = self.store.add_task("Step B")
        self.store.add_blocker(t2["id"], t1["id"])
        with self.assertRaises(HandshkError):
            self.store.add_blocker(t1["id"], t2["id"])

        self.store.claim_task(t1["id"], "antigravity")
        released = self.store.release_task(t1["id"])
        self.assertEqual(released["status"], "open")
        self.assertIsNone(released["owner"])

        msg = self.store.send_message("codex", "antigravity", "Check edge case", task_id=t1["id"])
        reply = self.store.reply_message(msg["id"], sender="antigravity", body="Handled.")
        self.assertEqual(reply["recipient"], "codex")
        self.assertEqual(reply["task_id"], t1["id"])

        detail = self.store.task_detail(t1["id"])
        self.assertEqual(detail["blocks"], [t2["id"]])
        self.assertEqual(len(detail["messages"]), 2)
        self.assertEqual(self.store.integrity_check(), "ok")

    def test_fts_search_tasks_messages_and_safe_queries(self) -> None:
        t1 = self.store.add_task("Fix OAuth callback", spec="Handle state mismatch")
        self.store.close_task(
            t1["id"],
            summary="Validated nonce before token exchange",
            files=["api/auth-callback.py"],
        )
        t2 = self.store.add_task("Build footer links")
        self.store.send_message("codex", "antigravity", "Check auth-callback edge case", task_id=t1["id"])

        hits = self.store.search("auth-callback", limit=5)
        self.assertEqual(hits["engine"], "fts5")
        self.assertEqual([t["id"] for t in hits["tasks"]], [t1["id"]])
        self.assertEqual(len(hits["messages"]), 1)

        # Punctuated/empty-token edge cases do not crash.
        self.assertEqual(self.store.search("nonce", limit=5)["tasks"][0]["id"], t1["id"])
        self.assertEqual(self.store.search("nonexistent_xyz")["tasks"], [])
        self.assertNotIn(t2["id"], [t["id"] for t in self.store.search("oauth")["tasks"]])

        # Punctuation-only query falls back to LIKE and accurately reports engine="like".
        pct_task = self.store.add_task("100% literal match")
        self.store.add_task("1000 unrelated task")
        und_task = self.store.add_task("foo_bar literal")
        self.store.add_task("fooxbar unrelated")
        bs_task = self.store.add_task(r"path\to\file")
        self.store.add_task("pathXtoXfile unrelated")
        self.store.send_message("codex", "antigravity", "Coverage 100% ok")
        self.store.send_message("codex", "antigravity", "Coverage 1000 ok")

        pct_hit = self.store.search("%", limit=5)
        self.assertEqual(pct_hit["engine"], "like")
        self.assertEqual([t["id"] for t in pct_hit["tasks"]], [pct_task["id"]])
        self.assertEqual(len(pct_hit["messages"]), 1)

        # Forced unavailable FTS5 reports backend='like' and escapes %, _, and \.
        self.store._fts_enabled = False
        self.assertEqual(self.store.search_backend, "like")
        self.assertEqual([t["id"] for t in self.store.search("100%", limit=5)["tasks"]], [pct_task["id"]])
        self.assertEqual([t["id"] for t in self.store.search("foo_bar", limit=5)["tasks"]], [und_task["id"]])
        self.assertEqual([t["id"] for t in self.store.search(r"path\to\file", limit=5)["tasks"]], [bs_task["id"]])
        # Ordinary query & limit respected on LIKE fallback.
        self.assertEqual(len(self.store.search("literal", limit=1)["tasks"]), 1)
        self.assertEqual(self.store.search("literal", limit=1)["engine"], "like")

    def test_archive_dry_run_and_jsonl_compaction(self) -> None:
        old_t = self.store.add_task("Old finished task")
        self.store.close_task(old_t["id"], summary="Done long ago")
        active_t = self.store.add_task("Still active")
        self.store.claim_task(active_t["id"], "antigravity")
        m_old = self.store.send_message("codex", "antigravity", "Old read note")
        self.store.inbox(recipient="antigravity", ack=True)
        self.store.send_message("codex", "antigravity", "Fresh unread note")

        dry = self.store.archive(older_than_days=0, dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["archived_tasks"], 1)
        self.assertEqual(dry["archived_messages"], 1)
        # Dry run deletes nothing.
        self.assertEqual(self.store.counts()["done"], 1)

        res = self.store.archive(older_than_days=0, dry_run=False)
        self.assertEqual(res["archived_tasks"], 1)
        self.assertEqual(res["archived_messages"], 1)
        self.assertEqual(self.store.counts()["done"], 0)
        self.assertEqual(self.store.counts()["in_progress"], 1)
        self.assertEqual(self.store.counts()["unread"], 1)
        archive_file = Path(res["archive_path"])
        lines = [json.loads(ln) for ln in archive_file.read_text(encoding="utf-8").splitlines()]
        self.assertEqual({ln["type"] for ln in lines}, {"task", "message"})
        self.assertEqual(lines[1]["data"]["id"], m_old["id"])
        # FTS index stays in sync after archival delete.
        self.assertEqual(self.store.search("Old finished")["tasks"], [])

    def test_archive_interrupt_retry_and_unread_task_context(self) -> None:
        done_with_unread = self.store.add_task("Closed with unread mail")
        self.store.close_task(done_with_unread["id"], summary="Done but mail unread")
        unread_msg = self.store.send_message(
            "codex", "antigravity", "Follow-up still unread", task_id=done_with_unread["id"]
        )

        done_clean = self.store.add_task("Closed cleanly")
        self.store.close_task(done_clean["id"], summary="Ready to archive")
        read_msg = self.store.send_message("codex", "antigravity", "Old read msg")
        self.store.ack_messages([read_msg["id"]], recipient="antigravity")

        archive_path = self.root / ".handshk" / "archive.jsonl"

        # 1. Inject failure during append (before os.replace): no corruption, no DB loss.
        with mock.patch("handshk.store.os.replace", side_effect=OSError("disk interrupted")):
            with self.assertRaises(OSError):
                self.store.archive(older_than_days=0)
        self.assertFalse(archive_path.exists())
        self.assertEqual(self.store.counts()["done"], 2)
        self.assertEqual(self.store.counts()["unread"], 1)
        self.assertEqual(list((self.root / ".handshk").glob(".archive-*.tmp")), [])

        # 2. Simulate crash after JSONL replace and before DB COMMIT via failed commit hook.
        orig_write = self.store._write_archive_atomic

        def write_then_crash(path: Path, records: list[dict]) -> None:
            orig_write(path, records)
            raise RuntimeError("crash before commit")

        with mock.patch.object(self.store, "_write_archive_atomic", side_effect=write_then_crash):
            with self.assertRaises(RuntimeError):
                self.store.archive(older_than_days=0)
        # Archive file has valid records, DB still has rows due to rollback.
        self.assertTrue(archive_path.is_file())
        self.assertEqual(self.store.counts()["done"], 2)

        # 3. Retry twice: deduplicates JSONL, removes archived rows, preserves unread context.
        res1 = self.store.archive(older_than_days=0)
        res2 = self.store.archive(older_than_days=0)
        self.assertEqual(res1["archived_tasks"], 1)
        self.assertEqual(res1["archived_messages"], 1)
        self.assertEqual(res2["archived_tasks"], 0)
        self.assertEqual(res2["archived_messages"], 0)

        lines = [json.loads(ln) for ln in archive_path.read_text(encoding="utf-8").splitlines()]
        keys = [(ln["type"], ln["data"]["id"]) for ln in lines]
        self.assertEqual(len(keys), 2)
        self.assertEqual(set(keys), {("task", done_clean["id"]), ("message", read_msg["id"])})

        # Unread message and its referenced task are both retained with intact task_id.
        still_unread = self.store.inbox(recipient="antigravity")
        self.assertEqual([m["id"] for m in still_unread], [unread_msg["id"]])
        self.assertEqual(still_unread[0]["task_id"], done_with_unread["id"])
        self.assertEqual(self.store.get_task(done_with_unread["id"])["status"], "done")

    def test_atomic_claims_ids_and_blocker_cycles(self) -> None:
        t1 = self.store.add_task("Claim race target")
        blocker = self.store.add_task("Blocker")
        blocked = self.store.add_task("Blocked target", blocked_by=[blocker["id"]])
        ta = self.store.add_task("Node A")
        tb = self.store.add_task("Node B")

        # Blocked claim fails.
        with self.assertRaises(HandshkError):
            self.store.claim_task(blocked["id"], "a1")

        # Competing claims via independent connections yield one winner.
        start = threading.Barrier(2)
        claim_results: list[tuple[str, str]] = []
        lock = threading.Lock()

        def try_claim(agent: str) -> None:
            with Store(self.root) as conn:
                start.wait()
                try:
                    owner = conn.claim_task(t1["id"], agent)["owner"]
                    with lock:
                        claim_results.append(("ok", owner))
                except HandshkError as exc:
                    with lock:
                        claim_results.append(("err", str(exc)))

        th1 = threading.Thread(target=try_claim, args=("a1",))
        th2 = threading.Thread(target=try_claim, args=("a2",))
        th1.start()
        th2.start()
        th1.join()
        th2.join()

        winners = [r[1] for r in claim_results if r[0] == "ok"]
        errors = [r[1] for r in claim_results if r[0] == "err"]
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(errors), 1)
        self.assertEqual(self.store.get_task(t1["id"])["owner"], winners[0])
        # Same-owner retry succeeds.
        self.assertEqual(self.store.claim_task(t1["id"], winners[0])["owner"], winners[0])

        # Concurrent adds allocate unique IDs with zero collisions.
        add_start = threading.Barrier(8)
        created_ids: list[str] = []
        add_errors: list[Exception] = []

        def do_add(idx: int) -> None:
            with Store(self.root) as conn:
                add_start.wait()
                try:
                    tid = conn.add_task(f"Concurrent {idx}")["id"]
                    with lock:
                        created_ids.append(tid)
                except Exception as exc:
                    with lock:
                        add_errors.append(exc)

        adders = [threading.Thread(target=do_add, args=(i,)) for i in range(8)]
        for th in adders:
            th.start()
        for th in adders:
            th.join()
        self.assertEqual(add_errors, [])
        self.assertEqual(len(created_ids), 8)
        self.assertEqual(len(set(created_ids)), 8)

        # Opposing dependency inserts cannot create a cycle.
        cycle_start = threading.Barrier(2)
        cycle_outcomes: list[str] = []

        def link_edge(src: str, blk: str) -> None:
            with Store(self.root) as conn:
                cycle_start.wait()
                try:
                    conn.add_blocker(src, blk)
                    with lock:
                        cycle_outcomes.append("ok")
                except HandshkError:
                    with lock:
                        cycle_outcomes.append("cycle")

        ct1 = threading.Thread(target=link_edge, args=(ta["id"], tb["id"]))
        ct2 = threading.Thread(target=link_edge, args=(tb["id"], ta["id"]))
        ct1.start()
        ct2.start()
        ct1.join()
        ct2.join()
        self.assertEqual(sorted(cycle_outcomes), ["cycle", "ok"])
        a_blocked = tb["id"] in self.store.get_task(ta["id"])["blocked_by"]
        b_blocked = ta["id"] in self.store.get_task(tb["id"])["blocked_by"]
        self.assertNotEqual(a_blocked, b_blocked)

    def test_close_guards_blocked_and_repeated_closes(self) -> None:
        blk = self.store.add_task("Prerequisite")
        mid = self.store.add_task("Middle", blocked_by=[blk["id"]])
        leaf = self.store.add_task("Leaf", blocked_by=[mid["id"]])

        # Blocked close fails and leaves state and dependents unchanged.
        with self.assertRaises(HandshkError):
            self.store.close_task(mid["id"], summary="Too early", files=["bad.py"], commit_ref="000")
        mid_after = self.store.get_task(mid["id"])
        self.assertEqual(mid_after["status"], "open")
        self.assertEqual(mid_after["summary"], "")
        self.assertEqual(mid_after["files"], [])
        self.assertEqual(mid_after["commit_ref"], "")
        self.assertEqual(self.store.ready_tasks()[0]["id"], blk["id"])
        self.assertIn(mid["id"], self.store.get_task(leaf["id"])["open_blockers"])

        # Unclaimed unblocked close succeeds and unlocks dependent.
        done_blk = self.store.close_task(
            blk["id"], summary="First close", files=["a.py"], commit_ref="aaa111"
        )
        self.assertEqual(done_blk["unblocked"], [mid["id"]])
        self.assertEqual(self.store.ready_tasks()[0]["id"], mid["id"])

        # Repeated close fails and preserves first summary, files, and commit.
        with self.assertRaises(HandshkError):
            self.store.close_task(
                blk["id"], summary="Overwrite attempt", files=["b.py"], commit_ref="bbb222"
            )
        kept = self.store.get_task(blk["id"])
        self.assertEqual(kept["summary"], "First close")
        self.assertEqual(kept["files"], ["a.py"])
        self.assertEqual(kept["commit_ref"], "aaa111")

        # Competing closes on unblocked task yield one winner preserving first metadata.
        barrier = threading.Barrier(2)
        lock = threading.Lock()
        outcomes: list[tuple[str, str]] = []

        def race_close(label: str, fpath: str, sha: str) -> None:
            with Store(self.root) as conn:
                barrier.wait()
                try:
                    conn.close_task(mid["id"], summary=label, files=[fpath], commit_ref=sha)
                    with lock:
                        outcomes.append(("ok", label))
                except HandshkError:
                    with lock:
                        outcomes.append(("err", label))

        t1 = threading.Thread(target=race_close, args=("winner-1", "m1.py", "111"))
        t2 = threading.Thread(target=race_close, args=("winner-2", "m2.py", "222"))
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        winners = [x[1] for x in outcomes if x[0] == "ok"]
        self.assertEqual(len(winners), 1)
        mid_done = self.store.get_task(mid["id"])
        self.assertEqual(mid_done["summary"], winners[0])
        self.assertEqual(self.store.ready_tasks()[0]["id"], leaf["id"])

    def test_blocked_filter_block_guards_ownership_and_data_version(self) -> None:
        t1 = self.store.add_task("Base task")
        t2 = self.store.add_task("Waiting task", blocked_by=[t1["id"]])

        # list --status blocked now surfaces open tasks with open blockers.
        blocked = self.store.list_tasks(status="blocked")
        self.assertEqual([t["id"] for t in blocked], [t2["id"]])

        # Claiming t1 prevents blocking t1 while in_progress.
        self.store.claim_task(t1["id"], "antigravity")
        with self.assertRaises(HandshkError):
            self.store.add_blocker(t1["id"], t2["id"])

        # Ownership check rejects release/close by a different agent.
        with self.assertRaises(HandshkError):
            self.store.release_task(t1["id"], agent="codex")
        with self.assertRaises(HandshkError):
            self.store.close_task(t1["id"], summary="Hijack", agent="codex")

        # Owner can release and re-claim, then close cleanly.
        self.assertEqual(self.store.release_task(t1["id"], agent="antigravity")["status"], "open")
        self.store.claim_task(t1["id"], "antigravity")
        closed = self.store.close_task(t1["id"], summary="Done by owner", agent="antigravity")
        self.assertEqual(closed["status"], "done")

        # Closing t1 unblocks t2 so list --status blocked is now empty.
        self.assertEqual(self.store.list_tasks(status="blocked"), [])

        # Blocking a done task is rejected.
        with self.assertRaises(HandshkError):
            self.store.add_blocker(t1["id"], t2["id"])

        # refresh_if_changed skips reload when no external commit occurred, updates on external commit.
        state = TuiState(store=self.store)
        self.assertFalse(state.refresh_if_changed())
        with Store(self.root) as other:
            other.add_task("External task")
        self.assertTrue(state.refresh_if_changed())
        self.assertTrue(any(t["title"] == "External task" for t in state.tasks))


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
        self.assertNotIn("\033[", out)

    def test_cli_bare_show_block_release_reply_log_doctor(self) -> None:
        # Bare invocation before init prints helpful guide.
        code, out = self._run_cli()
        self.assertEqual(code, 0)
        self.assertIn("handshk init", out)

        self._run_cli("init")
        _, a_out = self._run_cli("add", "Task A", "--spec", "spec A", "--json")
        _, b_out = self._run_cli("add", "Task B", "--json")
        ta = json.loads(a_out)["id"]
        tb = json.loads(b_out)["id"]

        self.assertEqual(self._run_cli("block", tb, "--by", ta)[0], 0)
        self.assertEqual(self._run_cli("claim", ta, "--as", "antigravity")[0], 0)
        self.assertEqual(self._run_cli("release", ta)[0], 0)

        _, m_out = self._run_cli("send", "Ping", "--from", "codex", "--to", "antigravity", "--task", ta, "--json")
        mid = str(json.loads(m_out)["id"])
        self.assertEqual(self._run_cli("reply", mid, "Pong", "--from", "antigravity")[0], 0)

        code, show_out = self._run_cli("show", ta)
        self.assertEqual(code, 0)
        self.assertIn("spec A", show_out)
        self.assertIn("Pong", show_out)

        self.assertEqual(self._run_cli("close", ta, "--summary", "Shipped A")[0], 0)
        code, log_out = self._run_cli("log")
        self.assertEqual(code, 0)
        self.assertIn("Shipped A", log_out)

        # Bare invocation after init renders visual Kanban board.
        code, bare_out = self._run_cli()
        self.assertEqual(code, 0)
        self.assertIn("HANDSHK", bare_out)
        self.assertIn("READY", bare_out)
        self.assertIn("DONE", bare_out)

        # Narrow width stacks columns cleanly instead of breaking borders.
        code, narrow_out = self._run_cli("board", "--width", "50")
        self.assertEqual(code, 0)
        self.assertIn("IN PROGRESS (0)", narrow_out)

        # Wide width draws 4 rounded columns side by side.
        code, wide_out = self._run_cli("board", "--width", "100")
        self.assertEqual(code, 0)
        self.assertIn("BLOCKED", wide_out)
        self.assertIn("╭", wide_out)
        self.assertIn("╰", wide_out)

        code, doc_out = self._run_cli("doctor", "--json")
        self.assertEqual(code, 0)
        doc = json.loads(doc_out)
        self.assertTrue(doc["store"]["initialized"])
        self.assertEqual(doc["store"]["integrity"], "ok")
        self.assertIn(doc["store"]["search_backend"], ("fts5", "like"))

        code, s_out = self._run_cli("search", "Shipped", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(s_out)["tasks"][0]["id"], ta)

        # Task with unread mail is retained so unread messages keep task_id context.
        code, a_out = self._run_cli("archive", "--days", "0", "--dry-run", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(a_out)["archived_tasks"], 0)
        self._run_cli("inbox", "--for", "antigravity", "--ids", mid, "--ack", "--json")
        self._run_cli("inbox", "--for", "codex", "--ack", "--json")
        code, a_out = self._run_cli("archive", "--days", "0", "--dry-run", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(a_out)["archived_tasks"], 1)
        self.assertEqual(json.loads(a_out)["archived_messages"], 2)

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
            self.assertIn("handshk_search", tool_names)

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

    def test_setup_links_bins_and_detected_skills(self) -> None:
        with tempfile.TemporaryDirectory() as fake_home_raw:
            fake_home = Path(fake_home_raw)
            (fake_home / ".codex").mkdir()
            (fake_home / ".gemini" / "config").mkdir(parents=True)
            (fake_home / ".gemini" / "antigravity").mkdir(parents=True)
            (fake_home / ".cursor").mkdir()
            (fake_home / ".config" / "opencode").mkdir(parents=True)

            result = _run_setup(home=fake_home, init_cwd=True)
            self.assertTrue((fake_home / ".local" / "bin" / "handshk").is_symlink())
            self.assertTrue((fake_home / ".local" / "bin" / "handshake").is_symlink())
            self.assertTrue((fake_home / ".agents" / "skills" / "handshk" / "SKILL.md").is_file())
            self.assertTrue((fake_home / ".codex" / "skills" / "handshk" / "SKILL.md").is_file())
            self.assertTrue((fake_home / ".gemini" / "skills" / "handshk" / "SKILL.md").is_file())
            self.assertTrue((fake_home / ".gemini" / "config" / "skills" / "handshk" / "SKILL.md").is_file())
            self.assertTrue((fake_home / ".gemini" / "antigravity" / "skills" / "handshk" / "SKILL.md").is_file())
            self.assertTrue((fake_home / ".cursor" / "skills" / "handshk" / "SKILL.md").is_file())
            self.assertTrue((fake_home / ".config" / "opencode" / "skills" / "handshk" / "SKILL.md").is_file())
            # Undetected agent homes are not created unnecessarily.
            self.assertFalse((fake_home / ".claude").exists())
            self.assertFalse((fake_home / ".qwen").exists())
            self.assertFalse((fake_home / ".copilot").exists())
            self.assertIsNotNone(result["initialized_db"])

    def test_installers_protect_unrelated_files_dirs_and_symlinks(self) -> None:
        repo = Path(__file__).resolve().parent.parent
        # 1. Python _run_setup: fresh, rerun, file, dir, unrelated symlink.
        with tempfile.TemporaryDirectory() as raw:
            home = Path(raw).resolve()
            bin_dir = home / ".local" / "bin"
            bin_dir.mkdir(parents=True)
            (home / ".codex" / "skills").mkdir(parents=True)
            (home / ".cursor" / "skills").mkdir(parents=True)
            (home / ".qwen" / "skills").mkdir(parents=True)

            # Conflicts
            unrelated_bin = bin_dir / "handshk"
            unrelated_bin.write_text("keep-me", encoding="utf-8")
            unrelated_dir = home / ".codex" / "skills" / "handshk"
            unrelated_dir.mkdir()
            (unrelated_dir / "marker.txt").write_text("dir-data", encoding="utf-8")
            other_target = home / "other-skill"
            other_target.mkdir()
            unrelated_link = home / ".cursor" / "skills" / "handshk"
            unrelated_link.symlink_to(other_target)
            unrelated_file = home / ".qwen" / "skills" / "handshk"
            unrelated_file.write_text("file-data", encoding="utf-8")

            res1 = _run_setup(home=home, bin_dir=bin_dir)
            self.assertEqual(unrelated_bin.read_text(encoding="utf-8"), "keep-me")
            self.assertEqual((unrelated_dir / "marker.txt").read_text(encoding="utf-8"), "dir-data")
            self.assertEqual(unrelated_link.readlink(), other_target)
            self.assertEqual(unrelated_file.read_text(encoding="utf-8"), "file-data")
            self.assertTrue((bin_dir / "handshake").is_symlink())
            self.assertTrue((home / ".agents" / "skills" / "handshk" / "SKILL.md").is_file())
            self.assertGreaterEqual(len(res1["conflicts"]), 4)

            # Managed rerun succeeds cleanly while preserving conflicts.
            res2 = _run_setup(home=home, bin_dir=bin_dir)
            self.assertIn(str(bin_dir / "handshake"), res2["bins"])
            self.assertIn(str(home / ".agents" / "skills" / "handshk"), res2["skills"])
            self.assertGreaterEqual(len(res2["conflicts"]), 4)

        # 2. npm scripts/postinstall.js
        with tempfile.TemporaryDirectory() as raw:
            home = Path(raw)
            (home / ".codex" / "skills").mkdir(parents=True)
            (home / ".cursor" / "skills").mkdir(parents=True)
            (home / ".qwen" / "skills").mkdir(parents=True)
            other_target = home / "other"
            other_target.mkdir()
            (home / ".codex" / "skills" / "handshk").mkdir()
            (home / ".cursor" / "skills" / "handshk").symlink_to(other_target)
            (home / ".qwen" / "skills" / "handshk").write_text("keep", encoding="utf-8")

            env = {**os.environ, "HOME": str(home)}
            p1 = subprocess.run(
                ["node", str(repo / "scripts" / "postinstall.js")],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            p2 = subprocess.run(
                ["node", str(repo / "scripts" / "postinstall.js")],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("conflict skipped", p1.stderr)
            self.assertIn("linked skill", p2.stdout)
            self.assertTrue((home / ".codex" / "skills" / "handshk").is_dir())
            self.assertFalse((home / ".codex" / "skills" / "handshk").is_symlink())
            self.assertEqual((home / ".cursor" / "skills" / "handshk").readlink(), other_target)
            self.assertEqual((home / ".qwen" / "skills" / "handshk").read_text(encoding="utf-8"), "keep")
            self.assertTrue((home / ".agents" / "skills" / "handshk" / "SKILL.md").is_file())

        # 3. install.sh
        with tempfile.TemporaryDirectory() as raw:
            home = Path(raw)
            bin_dir = home / "bin"
            bin_dir.mkdir()
            (home / ".codex" / "skills").mkdir(parents=True)
            (home / ".cursor" / "skills").mkdir(parents=True)
            (home / ".qwen" / "skills").mkdir(parents=True)
            other_target = home / "other"
            other_target.mkdir()
            (bin_dir / "handshk").write_text("keep-bin", encoding="utf-8")
            (home / ".codex" / "skills" / "handshk").mkdir()
            (home / ".cursor" / "skills" / "handshk").symlink_to(other_target)
            (home / ".qwen" / "skills" / "handshk").write_text("keep-skill", encoding="utf-8")

            env = {**os.environ, "HOME": str(home), "HANDSHK_BIN_DIR": str(bin_dir)}
            s1 = subprocess.run(
                ["bash", str(repo / "install.sh")],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            s2 = subprocess.run(
                ["bash", str(repo / "install.sh")],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("Conflict skipped", s1.stderr)
            self.assertIn("Linked skill", s2.stdout)
            self.assertEqual((bin_dir / "handshk").read_text(encoding="utf-8"), "keep-bin")
            self.assertTrue((bin_dir / "handshake").is_symlink())
            self.assertTrue((home / ".codex" / "skills" / "handshk").is_dir())
            self.assertFalse((home / ".codex" / "skills" / "handshk").is_symlink())
            self.assertEqual((home / ".cursor" / "skills" / "handshk").readlink(), other_target)
            self.assertEqual((home / ".qwen" / "skills" / "handshk").read_text(encoding="utf-8"), "keep-skill")
            self.assertTrue((home / ".agents" / "skills" / "handshk" / "SKILL.md").is_file())

    def test_tui_state_navigation_and_grouping(self) -> None:
        store, _ = Store.init(self.root)
        try:
            t1 = store.add_task("Ready task")
            t2 = store.add_task("Blocked task", blocked_by=[t1["id"]])
            t3 = store.add_task("Active task")
            t4 = store.add_task("Done task")
            store.claim_task(t3["id"], "antigravity")
            store.close_task(t4["id"], summary="Finished")

            cols = group_tasks(store.list_tasks(limit=20))
            self.assertEqual([t["id"] for t in cols[0]], [t1["id"]])
            self.assertEqual([t["id"] for t in cols[1]], [t2["id"]])
            self.assertEqual([t["id"] for t in cols[2]], [t3["id"]])
            self.assertEqual([t["id"] for t in cols[3]], [t4["id"]])

            state = TuiState(store=store)
            self.assertEqual(state.selected_task()["id"], t1["id"])
            state.move_col(1)
            self.assertEqual(state.selected_task()["id"], t2["id"])
            state.move_col(1)
            self.assertEqual(state.selected_task()["id"], t3["id"])
            state.move_col(2)  # wraps back to READY
            self.assertEqual(state.selected_task()["id"], t1["id"])
        finally:
            store.close_db()

    def test_tui_column_scroll_window_steps_one_by_one(self) -> None:
        # 10 cards of height 6 with 1-row gaps: 7 cards fit in 7*6 + 6 = 48 rows.
        heights = [6] * 10
        available_h = 48
        start = 0

        # Initially cards 0..6 visible (3 hidden below).
        start, end = compute_visible_window(heights, available_h, start, 6)
        self.assertEqual((start, end), (0, 7))
        self.assertEqual(len(heights) - end, 3)

        # Stepping cursor down reveals hidden cards one by one: +2, +1, +0.
        start, end = compute_visible_window(heights, available_h, start, 7)
        self.assertEqual((start, end), (1, 8))
        self.assertEqual(len(heights) - end, 2)

        start, end = compute_visible_window(heights, available_h, start, 8)
        self.assertEqual((start, end), (2, 9))
        self.assertEqual(len(heights) - end, 1)

        start, end = compute_visible_window(heights, available_h, start, 9)
        self.assertEqual((start, end), (3, 10))
        self.assertEqual(len(heights) - end, 0)

        # Moving cursor back up scrolls window up cleanly.
        start, end = compute_visible_window(heights, available_h, start, 2)
        self.assertEqual((start, end), (2, 9))
        start, end = compute_visible_window(heights, available_h, start, 0)
        self.assertEqual((start, end), (0, 7))

    def test_scoped_ack_across_tui_cli_and_mcp(self) -> None:
        store, _ = Store.init(self.root)
        try:
            # Two agents with >100 unread messages each.
            a_ids = [
                store.send_message("codex", "antigravity", f"msg-a-{i}")["id"]
                for i in range(110)
            ]
            b_ids = [
                store.send_message("antigravity", "codex", f"msg-b-{i}")["id"]
                for i in range(110)
            ]

            # Unscoped ack is rejected across store, CLI, and MCP.
            with self.assertRaises(HandshkError):
                store.inbox(ack=True, limit=10)
            self.assertEqual(self._run_cli("inbox", "--ack")[0], 1)
            mcp_err = handle_request(
                store,
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {"name": "handshk_inbox", "arguments": {"ack": True}},
                },
            )
            self.assertTrue(mcp_err["result"]["isError"])

            # TUI shows newest messages and acks only the single selected message.
            state = TuiState(store=store)
            state.view = "inbox"
            self.assertEqual(state.selected_message()["id"], b_ids[-1])
            state.move_row(1)
            target = state.selected_message()
            self.assertEqual(target["id"], b_ids[-2])
            acked_tui = state.ack_selected_message()
            self.assertEqual([m["id"] for m in acked_tui], [b_ids[-2]])
            # Unseen pages and other recipient stay unread.
            self.assertEqual(store.counts()["unread"], 219)
            self.assertEqual(len(store.inbox(recipient="antigravity", limit=200)), 110)

            # CLI peek leaves unread; scoped CLI --for + --ids acks only requested ID.
            code, _ = self._run_cli("inbox", "--for", "antigravity", "--limit", "5")
            self.assertEqual(code, 0)
            self.assertEqual(len(store.inbox(recipient="antigravity", limit=200)), 110)
            code, out = self._run_cli(
                "inbox",
                "--for",
                "antigravity",
                "--ids",
                f"{a_ids[0]},{b_ids[0]}",
                "--ack",
                "--json",
            )
            self.assertEqual(code, 0)
            cli_acked = json.loads(out)
            self.assertEqual([m["id"] for m in cli_acked], [a_ids[0]])
            self.assertEqual(store.counts()["unread"], 218)

            # MCP scoped ack acknowledges only returned page for codex; new arrival stays unread.
            late_id = store.send_message("antigravity", "codex", "late-arrival")["id"]
            mcp_ok = handle_request(
                store,
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {
                        "name": "handshk_inbox",
                        "arguments": {"recipient": "codex", "ack": True, "limit": 3},
                    },
                },
            )
            self.assertFalse(mcp_ok["result"]["isError"])
            mcp_msgs = json.loads(mcp_ok["result"]["content"][0]["text"])
            self.assertEqual([m["id"] for m in mcp_msgs], b_ids[:3])
            # New arrival and unseen pages stay unread; antigravity untouched.
            codex_unread_ids = {m["id"] for m in store.inbox(recipient="codex", limit=200)}
            self.assertIn(late_id, codex_unread_ids)
            self.assertIn(b_ids[3], codex_unread_ids)
            self.assertEqual(len(store.inbox(recipient="antigravity", limit=200)), 109)
        finally:
            store.close_db()

    def test_cli_and_mcp_work_without_curses(self) -> None:
        repo = Path(__file__).resolve().parent.parent
        script = """
import io, json, sys
from pathlib import Path
from unittest import mock

sys.modules["curses"] = None
sys.path.insert(0, {repo!r})

from handshk.cli import main as cli_main
from handshk.store import Store, HandshkError
from handshk import tui

# --help, init, add, ready, board work without curses
try:
    cli_main(["--help"])
except SystemExit as e:
    assert e.code == 0, e.code
assert cli_main(["init", "--json"]) == 0
assert cli_main(["add", "No curses task", "--json"]) == 0
assert cli_main(["ready", "--json"]) == 0
assert cli_main(["board", "--width", "80"]) == 0

# Bare interactive entry reports missing curses. Retired commands are invalid.
with mock.patch.object(sys.stdin, "isatty", return_value=True), mock.patch.object(sys.stdout, "isatty", return_value=True):
    assert cli_main([]) == 1
    for command in ("ui", "tui"):
        try:
            cli_main([command])
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError(command)

# MCP initializes cleanly without curses
from handshk.mcp_server import handle_request
with Store(Path.cwd()) as s:
    resp = handle_request(s, {{"jsonrpc": "2.0", "id": 1, "method": "ping"}})
    assert resp == {{"jsonrpc": "2.0", "id": 1, "result": {{}}}}
print("NO_CURSES_OK")
""".format(repo=str(repo))
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [sys.executable, "-c", script],
                cwd=tmp,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("NO_CURSES_OK", proc.stdout)
        self.assertIn("requires curses", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_mcp_stdio_survives_malformed_requests(self) -> None:
        repo = Path(__file__).resolve().parent.parent
        Store.init(self.root)[0].close_db()
        lines = [
            "{not-json",
            "[]",
            "\"hello\"",
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": 123}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": "bad"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "handshk_add", "arguments": "bad"}}),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "handshk_add", "arguments": {"title": 123}}}),
            json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "handshk_ready", "arguments": {"limit": True}}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 6, "method": "ping"}),
        ]
        proc = subprocess.run(
            [sys.executable, str(repo / "handshk.py"), "mcp", "--root", str(self.root)],
            input="\n".join(lines) + "\n",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertEqual(proc.stderr, "")
        resps = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
        # 9 responses: valid notification produces none.
        self.assertEqual(len(resps), 9)
        self.assertEqual(resps[0]["error"]["code"], -32700)
        self.assertIsNone(resps[0]["id"])
        self.assertEqual(resps[1]["error"]["code"], -32600)
        self.assertEqual(resps[2]["error"]["code"], -32600)
        self.assertEqual(resps[3]["error"]["code"], -32600)
        self.assertEqual(resps[3]["id"], 1)
        self.assertEqual(resps[4]["error"]["code"], -32602)
        self.assertEqual(resps[4]["id"], 2)
        self.assertEqual(resps[5]["error"]["code"], -32602)
        self.assertEqual(resps[5]["id"], 3)
        self.assertTrue(resps[6]["result"]["isError"])
        self.assertEqual(resps[6]["id"], 4)
        self.assertTrue(resps[7]["result"]["isError"])
        self.assertEqual(resps[7]["id"], 5)
        self.assertEqual(resps[8], {"jsonrpc": "2.0", "id": 6, "result": {}})

    def test_git_diff_summary_includes_staged_unstaged_and_untracked(self) -> None:
        def git(*args: str) -> None:
            subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True, text=True)

        git("init")
        git("config", "user.email", "test@example.com")
        git("config", "user.name", "Test")
        (self.root / ".gitignore").write_text(".handshk/\n", encoding="utf-8")
        (self.root / "both.txt").write_text("base\n", encoding="utf-8")
        (self.root / "idx_only.txt").write_text("base\n", encoding="utf-8")
        (self.root / "wt_only.txt").write_text("base\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-m", "init")

        self._run_cli("init")
        code, clean_out = self._run_cli("prime", "--diff", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(clean_out)["diff_stat"], "clean")

        # Staged and unstaged edits on same file, separate files, and untracked path.
        (self.root / "both.txt").write_text("base\nstaged\n", encoding="utf-8")
        git("add", "both.txt")
        (self.root / "both.txt").write_text("base\nstaged\nunstaged\n", encoding="utf-8")

        (self.root / "idx_only.txt").write_text("base\nstaged\n", encoding="utf-8")
        git("add", "idx_only.txt")

        (self.root / "wt_only.txt").write_text("base\nunstaged\n", encoding="utf-8")
        (self.root / "new_untracked.txt").write_text("hello\n", encoding="utf-8")

        code, out = self._run_cli("prime", "--diff", "--json")
        self.assertEqual(code, 0)
        summary = json.loads(out)["diff_stat"]
        self.assertIn("both.txt", summary)
        self.assertIn("idx_only.txt", summary)
        self.assertIn("wt_only.txt", summary)
        self.assertIn("?? new_untracked.txt", summary)
        # No double counting of any path.
        self.assertEqual(summary.count("both.txt"), 1)
        self.assertEqual(summary.count("idx_only.txt"), 1)
        self.assertEqual(summary.count("wt_only.txt"), 1)
        self.assertEqual(summary.count("new_untracked.txt"), 1)

    def test_auto_updater_modes_cache_and_opt_out(self) -> None:
        from handshk.updater import is_newer, maybe_auto_update

        self.assertTrue(is_newer("0.1.4", "0.1.3"))
        self.assertTrue(is_newer("1.0.0", "0.9.9"))
        self.assertFalse(is_newer("0.1.3", "0.1.3"))
        self.assertFalse(is_newer("0.1.2", "0.1.3"))
        self.assertFalse(is_newer("invalid", "0.1.3"))

        cache = self.root / "update-check.json"
        err = io.StringIO()
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if "status" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        # Clean git checkout updates via git pull --ff-only.
        git_root = self.root / "git_repo"
        (git_root / ".git").mkdir(parents=True)
        res = maybe_auto_update(
            git_root,
            "0.1.3",
            cache_path=cache,
            fetcher=lambda: "0.2.0",
            run_cmd=fake_run,
            now_fn=lambda: 1000.0,
            err_stream=err,
        )
        self.assertEqual(res["status"], "updated")
        self.assertTrue(any("pull" in c and "--ff-only" in c for c in calls))
        self.assertIn("auto-updated 0.1.3 -> 0.2.0", err.getvalue())

        # Within cache interval, skips network fetcher entirely.
        fetched = []
        cached_res = maybe_auto_update(
            git_root,
            "0.1.3",
            cache_path=cache,
            fetcher=lambda: (fetched.append(1) or "0.9.0"),
            run_cmd=fake_run,
            now_fn=lambda: 1060.0,
            err_stream=err,
        )
        self.assertEqual(cached_res["status"], "cached")
        self.assertEqual(fetched, [])

        # Dirty git checkout skips pull and warns.
        err_dirty = io.StringIO()

        def dirty_run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            if "status" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="M handshk/cli.py\n", stderr="")
            raise AssertionError("git pull must not run on dirty tree")

        res_dirty = maybe_auto_update(
            git_root,
            "0.1.3",
            cache_path=self.root / "dirty-cache.json",
            fetcher=lambda: "0.2.0",
            run_cmd=dirty_run,
            now_fn=lambda: 2000.0,
            err_stream=err_dirty,
        )
        self.assertEqual(res_dirty["status"], "available")
        self.assertIn("working tree has local changes", err_dirty.getvalue())

        # npm install runs npm install -g handshk@latest.
        npm_root = self.root / "node_modules" / "handshk"
        npm_root.mkdir(parents=True)
        npm_calls: list[list[str]] = []

        def npm_run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            npm_calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        res_npm = maybe_auto_update(
            npm_root,
            "0.1.3",
            cache_path=self.root / "npm-cache.json",
            fetcher=lambda: "0.2.0",
            run_cmd=npm_run,
            now_fn=lambda: 3000.0,
            err_stream=io.StringIO(),
        )
        self.assertEqual(res_npm["status"], "updated")
        self.assertEqual(npm_calls[0][-3:], ["install", "-g", "handshk@latest"])

        # HANDSHK_NO_UPDATE=1 disables check.
        old = os.environ.get("HANDSHK_NO_UPDATE")
        os.environ["HANDSHK_NO_UPDATE"] = "1"
        try:
            res_off = maybe_auto_update(
                git_root,
                "0.1.3",
                cache_path=self.root / "off-cache.json",
                fetcher=lambda: (_ for _ in ()).throw(AssertionError("should not fetch")),
                err_stream=io.StringIO(),
            )
            self.assertEqual(res_off["status"], "disabled")
        finally:
            if old is None:
                os.environ.pop("HANDSHK_NO_UPDATE", None)
            else:
                os.environ["HANDSHK_NO_UPDATE"] = old


if __name__ == "__main__":
    unittest.main()
