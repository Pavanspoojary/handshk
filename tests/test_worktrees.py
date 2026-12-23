import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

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
                cli("claim", task, "--as", "second")
                with self.assertRaises(HandshkError):
                    board.claim_task(task, "first")
                (other / "local.txt").touch()
                self.assertIn("local.txt", cli("prime", "--diff")["diff_stat"])
                cli("close", task, "--summary", "done")
                self.assertEqual(board.get_task(task)["commit_ref"],
                                 git("-C", str(other), "rev-parse", "--short", "HEAD"))
                self.assertEqual(Path(cli("archive", "--days", "0")["archive_path"]).parent,
                                 board.path.parent)
