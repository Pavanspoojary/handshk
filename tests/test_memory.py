"""Tests for decisions, resume memory, revision deltas, and archive search (hs-17)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from handshk.cli import main as cli_main
from handshk.mcp_server import handle_request
from handshk.store import HandshkError, Store


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


class MemoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        _git(self.root, "init")
        _git(self.root, "config", "user.email", "test@example.com")
        _git(self.root, "config", "user.name", "Test")
        (self.root / "app.py").write_text("x = 1\n", encoding="utf-8")
        _git(self.root, "add", "app.py")
        _git(self.root, "commit", "-m", "init")
        self.sha1 = _git(self.root, "rev-parse", "--short", "HEAD")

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

    def test_decisions_capture_validation_and_search(self) -> None:
        with self.assertRaises(HandshkError):
            self.store.add_decision("", "because")
        with self.assertRaises(HandshkError):
            self.store.add_decision("Title", "")

        t = self.store.add_task("Use SQLite WAL")
        d = self.store.add_decision(
            title="Keep SQLite WAL mode",
            rationale="Avoids lock contention across local agents with zero extra deps.",
            task_id=t["id"],
            files=["handshk/store.py"],
            commit_ref=self.sha1,
            author="antigravity",
        )
        self.assertEqual(d["commit_ref"], self.sha1)
        listed = self.store.list_decisions(task_id=t["id"])
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["title"], "Keep SQLite WAL mode")

        hits = self.store.search("contention")
        self.assertEqual(len(hits["decisions"]), 1)
        self.assertEqual(hits["decisions"][0]["source"], "live")

    def test_archive_only_matches_dedup_and_malformed_history(self) -> None:
        t_live = self.store.add_task("Live cache fix")
        self.store.close_task(t_live["id"], summary="Fixed live cache key", files=["app.py"], commit_ref=self.sha1)
        # Unread message keeps t_live in the live DB when archiving.
        self.store.send_message("codex", "antigravity", "Unread keeps live task", task_id=t_live["id"])

        t_arch = self.store.add_task("Archived token timeout fix")
        self.store.close_task(t_arch["id"], summary="Increased token refresh timeout", files=["auth.py"], commit_ref=self.sha1)
        m_arch = self.store.send_message("codex", "antigravity", "Check timeout regression", task_id=t_arch["id"])
        self.store.inbox(recipient="antigravity", message_ids=[m_arch["id"]], ack=True)

        res = self.store.archive(older_than_days=0)
        self.assertEqual(res["archived_tasks"], 1)
        self.assertEqual(res["archived_messages"], 1)

        # Inject duplicate archived row, live-overlapping row, and malformed JSON lines.
        archive_path = self.root / ".handshk" / "archive.jsonl"
        with archive_path.open("a", encoding="utf-8") as fh:
            fh.write("{not valid json\n")
            fh.write("[]\n")
            fh.write(json.dumps({"type": "bad", "data": {"id": 99}}) + "\n")
            fh.write(json.dumps({"type": "task", "data": {"id": t_live["id"], "title": "Live cache fix duplicate", "summary": "dup cache", "status": "done", "files": []}}) + "\n")
            fh.write(json.dumps({"type": "task", "data": {"id": t_arch["id"], "title": "Archived token timeout fix", "summary": "duplicate entry", "status": "done", "files": []}}) + "\n")

        hits = self.store.search("timeout", include_archive=True)
        self.assertEqual(len(hits["tasks"]), 1)
        self.assertEqual(hits["tasks"][0]["id"], t_arch["id"])
        self.assertEqual(hits["tasks"][0]["source"], "archive")
        self.assertEqual(len(hits["messages"]), 1)
        self.assertEqual(hits["messages"][0]["source"], "archive")
        self.assertEqual(hits["archive_skipped"], 3)

        # Live row wins over archived duplicate.
        live_hits = self.store.search("cache", include_archive=True)
        self.assertEqual(len(live_hits["tasks"]), 1)
        self.assertEqual(live_hits["tasks"][0]["id"], t_live["id"])
        self.assertEqual(live_hits["tasks"][0]["source"], "live")

        # --no-archive excludes archive-only matches.
        no_arch = self.store.search("timeout", include_archive=False)
        self.assertEqual(no_arch["tasks"], [])
        self.assertEqual(no_arch["messages"], [])

    def test_resume_changes_since_missing_commit_and_missing_evidence(self) -> None:
        t_good = self.store.add_task("Baseline auth setup")
        self.store.close_task(t_good["id"], summary="Initial auth", files=["app.py"], commit_ref=self.sha1)

        # Make a second commit after sha1.
        (self.root / "app.py").write_text("x = 2\n", encoding="utf-8")
        _git(self.root, "add", "app.py")
        _git(self.root, "commit", "-m", "second")
        sha2 = _git(self.root, "rev-parse", "--short", "HEAD")

        t_active = self.store.add_task("Auth refresh bug")
        self.store.claim_task(t_active["id"], agent="antigravity")

        brief = self.store.prime(agent="antigravity", limit=3)
        resume = brief["resume_context"]
        self.assertEqual(resume["last_revision"], self.sha1)
        self.assertTrue(resume["changes_since"]["exists"])
        self.assertEqual(resume["changes_since"]["current"], sha2)
        self.assertIn("app.py", resume["changes_since"]["files"])
        self.assertEqual(resume["missing_evidence"], [])
        self.assertEqual([f["id"] for f in resume["past_fixes"]], [t_good["id"]])

        # Now close a task with a nonexistent commit and no files.
        t_missing = self.store.add_task("Ghost commit task")
        self.store.close_task(t_missing["id"], summary="Ghost", files=[], commit_ref="deadbeef")

        brief2 = self.store.prime(agent="antigravity", limit=3)
        resume2 = brief2["resume_context"]
        self.assertFalse(resume2["changes_since"]["exists"])
        ev = {e["id"]: e["reasons"] for e in resume2["missing_evidence"]}
        self.assertIn("commit_not_found", ev[t_missing["id"]])
        self.assertIn("missing_files", ev[t_missing["id"]])

    def test_prime_bounds_with_long_history(self) -> None:
        long_text = "word " * 200
        for i in range(8):
            d = self.store.add_decision(f"Decision {i} " + "x" * 100, long_text, commit_ref=self.sha1)
            self.assertIsNotNone(d["id"])
            t = self.store.add_task(f"Done parser {i}")
            self.store.close_task(t["id"], summary=long_text, files=[], commit_ref="")

        brief = self.store.prime(agent="antigravity", limit=2)
        self.assertEqual(len(brief["decisions"]), 2)
        self.assertLessEqual(len(brief["decisions"][0]["rationale"]), 120)
        self.assertLessEqual(len(brief["decisions"][0]["title"]), 80)
        self.assertLessEqual(len(brief["resume_context"]["missing_evidence"]), 2)
        self.assertLessEqual(len(json.dumps(brief)), 4000)

    def test_cli_and_mcp_parity_for_decisions_and_archive_search(self) -> None:
        code, dec_out = self._run_cli(
            "decide", "Use JSONL archive", "--rationale", "Human readable and append-safe", "--as", "antigravity", "--json"
        )
        self.assertEqual(code, 0)
        dec = json.loads(dec_out)
        self.assertEqual(dec["author"], "antigravity")

        code, list_out = self._run_cli("decisions")
        self.assertEqual(code, 0)
        self.assertIn("Use JSONL archive", list_out)

        code, search_out = self._run_cli("search", "append-safe")
        self.assertEqual(code, 0)
        self.assertIn("DECISIONS:", search_out)
        self.assertIn("[live]", search_out)

        mcp_dec = handle_request(
            self.store,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "handshk_decide",
                    "arguments": {"title": "MCP decision", "rationale": "Consistent across agents", "author": "codex"},
                },
            },
        )
        self.assertFalse(mcp_dec["result"]["isError"])

        mcp_list = handle_request(
            self.store,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "handshk_decisions", "arguments": {"limit": 5}}},
        )
        self.assertFalse(mcp_list["result"]["isError"])
        self.assertEqual(len(json.loads(mcp_list["result"]["content"][0]["text"])), 2)

        mcp_search = handle_request(
            self.store,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "handshk_search", "arguments": {"query": "Consistent", "include_archive": True}},
            },
        )
        self.assertFalse(mcp_search["result"]["isError"])
        parsed = json.loads(mcp_search["result"]["content"][0]["text"])
        self.assertEqual(len(parsed["decisions"]), 1)


if __name__ == "__main__":
    unittest.main()
