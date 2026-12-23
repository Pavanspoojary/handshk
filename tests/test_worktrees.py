import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from handshk.mcp_server import dispatch_tool
from handshk.store import Store, HandshkError


class WorktreeTests(unittest.TestCase):
    def test_shared_claims_local_git_and_safe_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            main, other = root / "main", root / "other"
            main.mkdir()

            def git(*args):
                return subprocess.check_output(
                    ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                     "-c", "commit.gpgsign=false", *args], cwd=main, text=True).strip()

            def cli(*args):
                return json.loads(subprocess.check_output(
                    [sys.executable, str(Path(__file__).resolve().parents[1] / "handshk.py"),
                     *args, "--json"], cwd=other))

            git("init", "-q")
            git("commit", "--allow-empty", "-qm", "first")
            git("worktree", "add", "-q", "-b", "second", str(other))
            git("-C", str(other), "commit", "--allow-empty", "-qm", "second")
            with Store.init(main)[0] as board:
                task = board.add_task("shared")["id"]
                self.assertEqual(cli("init", "--share-from", str(main))["db"], str(board.path))
                with self.assertRaises(HandshkError):
                    Store.init(main, share_from=other)
                with self.assertRaises(HandshkError):
                    Store.init(root, share_from=main)
                claimed = cli("claim", task, "--as", "second", "--files", "./lib/a.py")
                self.assertEqual(claimed["branch"], "second")
                self.assertEqual(board.claim_task(task, "second")["start_commit"],
                                 git("-C", str(other), "rev-parse", "--short", "HEAD"))
                with self.assertRaises(HandshkError):
                    board.claim_task(task, "first")
                (other / "local.txt").touch()
                self.assertIn("local.txt", cli("prime", "--diff")["diff_stat"])
                cli("close", task, "--summary", "done")
                self.assertEqual(board.get_task(task)["commit_ref"],
                                 git("-C", str(other), "rev-parse", "--short", "HEAD"))
                self.assertEqual(Path(cli("archive", "--days", "0")["archive_path"]).parent,
                                 board.path.parent)

    def test_overlap_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp, Store.init(Path(tmp))[0] as board:
            first = dispatch_tool(board, "handshk_add", {"title": "one", "files": ["./a"]})
            second = board.add_task("two")
            board.claim_task(first["id"], "x")
            args = {"task_id": second["id"], "agent": "y", "files": ["a", "b"]}
            claim = dispatch_tool(board, "handshk_claim", args)
            self.assertEqual(claim["overlaps"], [{"id": first["id"], "owner": "x", "files": ["a"]}])
            with self.assertRaises(HandshkError):
                board.claim_task(second["id"], "y", ["../bad"])
            with self.assertRaises(ValueError):
                dispatch_tool(board, "handshk_claim", dict(args, files="bad"))
            self.assertNotIn("branch", board.release_task(first["id"]))
            self.assertEqual(board.claim_task(second["id"], "y")["overlaps"], [])
            board.close_task(second["id"], "done", files=["b"])
            self.assertEqual(board.get_task(second["id"])["files"], ["b"])
