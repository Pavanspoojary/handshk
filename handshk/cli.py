"""Minimal, TTY-aware CLI for HANDSHK."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .git_ctx import diff_summary, head_short
from .mcp_server import serve as serve_mcp
from .store import (
    DEFAULT_STALE_HOURS,
    HandshkError,
    Store,
    VALID_MSG_KINDS,
    VALID_REVIEW_OUTCOMES,
    VALID_STATUSES,
    find_root,
)
from .updater import maybe_auto_update
from .ui import (
    Palette,
    format_board,
    format_decision_line,
    format_handoff_line,
    format_log,
    format_message_line,
    format_prime,
    format_review_line,
    format_task_detail,
    format_task_line,
)

HELP_EPILOG = """examples:
  handshk init
  handshk add "Build auth API" --spec "POST /login + tests" --priority 1
  handshk add "Build login UI" --blocked-by hs-1
  handshk prime --for antigravity --diff
  handshk claim hs-1 --as antigravity
  handshk send "Ready for review" --from antigravity --to codex --task hs-1 --kind review
  handshk reply 1 "LGTM, ship it" --from codex
  handshk close hs-1 --summary "Added /login endpoint and tests"
"""


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2))


def _open_store(cwd: Path | None = None) -> Store:
    root = find_root(cwd)
    if root is None:
        raise HandshkError("HANDSHK is not initialized here. Run: handshk init")
    return Store(root)


def _split_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


# (doctor label, marker path relative to home, skills dir relative to home)
AGENT_SKILL_TARGETS: tuple[tuple[str, str, str], ...] = (
    ("agents", "", ".agents/skills"),
    ("claude", ".claude", ".claude/skills"),
    ("codex", ".codex", ".codex/skills"),
    ("gemini", ".gemini", ".gemini/skills"),
    ("gemini-config", ".gemini/config", ".gemini/config/skills"),
    ("antigravity", ".gemini/antigravity", ".gemini/antigravity/skills"),
    ("cursor", ".cursor", ".cursor/skills"),
    ("opencode", ".config/opencode", ".config/opencode/skills"),
    ("copilot", ".copilot", ".copilot/skills"),
    ("windsurf", ".codeium/windsurf", ".codeium/windsurf/skills"),
    ("windsurf-home", ".windsurf", ".windsurf/skills"),
    ("cline", ".cline", ".cline/skills"),
    ("roo", ".roo", ".roo/skills"),
    ("kiro", ".kiro", ".kiro/skills"),
    ("trae", ".trae", ".trae/skills"),
    ("qwen", ".qwen", ".qwen/skills"),
    ("continue", ".continue", ".continue/skills"),
    ("codebuddy", ".codebuddy", ".codebuddy/skills"),
    ("commandcode", ".commandcode", ".commandcode/skills"),
    ("zencoder", ".zencoder", ".zencoder/skills"),
    ("aider-desk", ".aider-desk", ".aider-desk/skills"),
    ("goose", ".config/goose", ".config/goose/skills"),
    ("augment", ".augment", ".augment/skills"),
    ("junie", ".junie", ".junie/skills"),
    ("factory", ".factory", ".factory/skills"),
    ("amp", ".config/amp", ".config/amp/skills"),
    ("kilocode", ".kilocode", ".kilocode/skills"),
)


def _detected_skill_targets(home: Path) -> list[tuple[str, Path]]:
    detected: list[tuple[str, Path]] = []
    for name, marker_rel, dest_rel in AGENT_SKILL_TARGETS:
        marker = home / marker_rel if marker_rel else home
        if marker.is_dir():
            detected.append((name, home / dest_rel))
    return detected


def _safe_managed_symlink(link: Path, target: Path) -> tuple[bool, str | None]:
    """Create or refresh a symlink only when absent or already pointing to target."""
    target_resolved = target.resolve()
    if link.is_symlink():
        raw = link.readlink()
        resolved = raw if raw.is_absolute() else (link.parent / raw)
        try:
            same = raw == target or resolved.resolve() == target_resolved
        except OSError:
            same = raw == target
        if not same:
            return False, f"{link} points to unrelated target {raw}"
        link.unlink()
        link.symlink_to(target)
        return True, None
    if link.exists():
        kind = "directory" if link.is_dir() else "file"
        return False, f"{link} already exists as a {kind}"
    link.symlink_to(target)
    return True, None


def _run_setup(home: Path | None = None, bin_dir: Path | None = None, init_cwd: bool = False) -> dict[str, Any]:
    """Install CLI aliases (handshk, handshake) and agent skill symlinks."""
    repo = _repo_root()
    entry = repo / "handshk.py"
    skill_src = repo / "skills" / "handshk"
    target_home = (home or Path.home()).resolve()
    target_bin = (bin_dir or (target_home / ".local" / "bin")).resolve()

    if not entry.is_file():
        raise HandshkError(f"Entry point not found: {entry}")
    if not skill_src.is_dir():
        raise HandshkError(f"Skill directory not found: {skill_src}")

    entry.chmod(entry.stat().st_mode | 0o111)
    target_bin.mkdir(parents=True, exist_ok=True)
    linked_bins: list[str] = []
    conflicts: list[str] = []
    for name in ("handshk", "handshake"):
        link = target_bin / name
        ok, err = _safe_managed_symlink(link, entry)
        if ok:
            linked_bins.append(str(link))
        elif err:
            conflicts.append(err)

    linked_skills: list[str] = []
    for _, sroot in _detected_skill_targets(target_home):
        sroot.mkdir(parents=True, exist_ok=True)
        link = sroot / "handshk"
        ok, err = _safe_managed_symlink(link, skill_src)
        if ok:
            linked_skills.append(str(link))
        elif err:
            conflicts.append(err)

    initialized_db: str | None = None
    if init_cwd:
        store, _ = Store.init()
        try:
            initialized_db = str(store.path)
        finally:
            store.close_db()

    return {
        "bins": linked_bins,
        "skills": linked_skills,
        "conflicts": conflicts,
        "initialized_db": initialized_db,
        "bin_on_path": shutil.which("handshk") is not None,
    }


def _run_doctor() -> dict[str, Any]:
    cwd = Path.cwd().resolve()
    root = find_root(cwd)
    cli_path = shutil.which("handshk")
    git_head = head_short(root or cwd)
    home = Path.home()
    skills = {
        name: (sroot / "handshk" / "SKILL.md").is_file()
        for name, sroot in _detected_skill_targets(home)
    }
    db_info: dict[str, Any] = {"initialized": False}
    if root is not None:
        with Store(root) as store:
            db_info = {
                "initialized": True,
                "root": str(root),
                "db": str(store.path),
                "integrity": store.integrity_check(),
                "search_backend": store.search_backend,
                "counts": store.counts(),
            }
    return {
        "version": __version__,
        "cli_on_path": cli_path,
        "git_head": git_head or None,
        "skills": skills,
        "store": db_info,
    }


def _print_doctor(report: dict[str, Any], pal: Palette) -> None:
    ok_tag = pal.ok("ok")
    miss_tag = pal.warn("missing")
    print(f"{pal.bold('HANDSHK doctor')}  v{report['version']}")
    cli_val = report["cli_on_path"] or miss_tag
    print(f"  cli:    {cli_val}")
    git_val = report["git_head"] or pal.dim("not a git repo or no commits")
    print(f"  git:    {git_val}")
    store = report["store"]
    if store["initialized"]:
        c = store["counts"]
        integrity = ok_tag if store["integrity"] == "ok" else pal.warn(store["integrity"])
        print(f"  store:  {store['db']} ({integrity})")
        print(f"  search: {store.get('search_backend', 'unknown')}")
        print(
            f"  state:  ready:{c['ready']} active:{c['in_progress']} "
            f"open:{c['open']} done:{c['done']} unread:{c['unread']}"
        )
    else:
        print(f"  store:  {pal.dim('not initialized in current directory (run: handshk init)')}")
    skill_line = "  ".join(
        f"{name}:{ok_tag if found else miss_tag}" for name, found in report["skills"].items()
    )
    print(f"  skills: {skill_line}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="handshk",
        description="Minimal, low-token task graph and handoff mailbox for coding agents.",
        epilog=HELP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"handshk {__version__}")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI colors")
    sub = parser.add_subparsers(dest="command")

    dash = sub.add_parser("dashboard", help="Inspect activity across local boards")
    dash.add_argument("paths", type=Path, nargs="*", help="Project directories (default: current)")
    dash.add_argument("--limit", type=int, default=8, help="Rows per section in terminal output")
    mode = dash.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true", help="Refresh every two seconds")
    mode.add_argument("--json", action="store_true", help="Full snapshots without display limits")

    p_board = sub.add_parser("board", help="Display visual Kanban board in the terminal")
    p_board.add_argument("--width", type=int, default=None, help="Override terminal width")
    p_board.add_argument("--limit", type=int, default=40, help="Max tasks loaded onto board")
    p_board.add_argument("--json", action="store_true")

    sub.add_parser("ui", aliases=["tui"], help="Launch interactive Kanban TUI (mouse + keyboard)")

    p_init = sub.add_parser("init", help="Initialize .handshk/state.db in current repo")
    p_init.add_argument("--share-from", type=Path, help="Link an existing board from another Git worktree")
    p_init.add_argument("--json", action="store_true")

    p_add = sub.add_parser("add", help="Add a task with optional blockers")
    p_add.add_argument("title")
    p_add.add_argument("--files", help="Planned repository-relative paths, comma-separated")
    p_add.add_argument("--spec", default="", help="Short goal or acceptance check")
    p_add.add_argument("--blocked-by", default="", help="Comma-separated blocker task IDs")
    p_add.add_argument("--priority", type=int, default=2, choices=[1, 2, 3])
    p_add.add_argument("--json", action="store_true")

    p_show = sub.add_parser("show", help="Show full task details, blockers, and messages")
    p_show.add_argument("task_id")
    p_show.add_argument("--json", action="store_true")

    p_block = sub.add_parser("block", help="Add a blocker dependency to an existing task")
    p_block.add_argument("task_id")
    p_block.add_argument("--by", dest="blocker_id", required=True)
    p_block.add_argument("--json", action="store_true")

    p_ready = sub.add_parser("ready", help="List only unblocked open tasks")
    p_ready.add_argument("--limit", type=int, default=10)
    p_ready.add_argument("--json", action="store_true")

    p_list = sub.add_parser("list", help="List tasks optionally filtered by status")
    p_list.add_argument("--status", choices=VALID_STATUSES)
    p_list.add_argument("--limit", type=int, default=20)
    p_list.add_argument("--json", action="store_true")

    p_log = sub.add_parser("log", help="Show recent closed task summaries")
    p_log.add_argument("--limit", type=int, default=10)
    p_log.add_argument("--json", action="store_true")

    p_search = sub.add_parser("search", help="Search tasks, messages, decisions, and optionally archive")
    p_search.add_argument("query")
    p_search.add_argument("--limit", type=int, default=5)
    p_search.add_argument("--include-archive", dest="include_archive", action="store_true", help="Also search archive.jsonl with source labels")
    p_search.add_argument("--json", action="store_true")

    p_decide = sub.add_parser("decide", help="Record a decision with rationale")
    p_decide.add_argument("title")
    p_decide.add_argument("--rationale", required=True, help="Why this decision was made")
    p_decide.add_argument("--task", dest="task_id", default=None)
    p_decide.add_argument("--files", default="", help="Comma-separated related files")
    p_decide.add_argument("--commit", dest="commit_ref", default="", help="Commit SHA (auto if omitted)")
    p_decide.add_argument("--as", dest="author", default="", help="Author agent name")
    p_decide.add_argument("--json", action="store_true")

    p_decisions = sub.add_parser("decisions", help="List recorded decisions")
    p_decisions.add_argument("--task", dest="task_id", default=None)
    p_decisions.add_argument("--limit", type=int, default=10)
    p_decisions.add_argument("--json", action="store_true")

    p_archive = sub.add_parser("archive", help="Archive old closed tasks and read messages to JSONL")
    p_archive.add_argument("--days", type=int, default=30, help="Archive items older than N days")
    p_archive.add_argument("--dry-run", action="store_true", help="Preview counts without deleting")
    p_archive.add_argument("--json", action="store_true")

    p_claim = sub.add_parser("claim", help="Claim an unblocked task for an agent")
    p_claim.add_argument("task_id")
    p_claim.add_argument("--as", dest="agent", required=True)
    p_claim.add_argument("--files", help="Set or replace planned paths, comma-separated")
    p_claim.add_argument("--json", action="store_true")

    p_release = sub.add_parser("release", help="Release a claimed task back to open")
    p_release.add_argument("task_id")
    p_release.add_argument("--as", dest="agent", default=None, help="Verify task is owned by this agent")
    p_release.add_argument("--json", action="store_true")

    p_close = sub.add_parser("close", help="Close a task with a compact summary")
    p_close.add_argument("task_id")
    p_close.add_argument("--summary", required=True, help="Short outcome summary")
    p_close.add_argument("--files", default="", help="Comma-separated modified files")
    p_close.add_argument("--commit", dest="commit_ref", default="", help="Commit SHA (auto if omitted)")
    p_close.add_argument("--as", dest="agent", default=None, help="Verify task is owned by this agent")
    p_close.add_argument("--review-by", dest="review_by", default=None, help="Route closed task to reviewer")
    p_close.add_argument("--json", action="store_true")

    p_review = sub.add_parser("review", help="Request, list, or resolve explicit task reviews")
    p_review.add_argument("task_id", nargs="?", default=None, help="Task ID to route for review")
    p_review.add_argument("--to", dest="reviewer", default=None, help="Reviewer agent name")
    p_review.add_argument("--from", dest="requester", default=None, help="Requester agent name")
    p_review.add_argument("--resolve", dest="resolve_id", type=int, default=None, help="Review ID to resolve")
    p_review.add_argument("--as", dest="agent", default=None, help="Acting reviewer for --resolve or filter")
    p_review.add_argument("--outcome", choices=VALID_REVIEW_OUTCOMES, default=None)
    p_review.add_argument("--note", default="", help="Optional review note")
    p_review.add_argument("--limit", type=int, default=10)
    p_review.add_argument("--json", action="store_true")

    p_handoffs = sub.add_parser("handoffs", help="Inspect handoff lifecycle stages and stale items")
    p_handoffs.add_argument("--for", dest="recipient", default=None)
    p_handoffs.add_argument("--stale-hours", type=float, default=DEFAULT_STALE_HOURS)
    p_handoffs.add_argument("--all", dest="include_completed", action="store_true")
    p_handoffs.add_argument("--limit", type=int, default=20)
    p_handoffs.add_argument("--json", action="store_true")

    p_send = sub.add_parser("send", help="Send a short handoff or question to another agent")
    p_send.add_argument("body")
    p_send.add_argument("--from", dest="sender", required=True)
    p_send.add_argument("--to", dest="recipient", required=True)
    p_send.add_argument("--task", dest="task_id", default=None)
    p_send.add_argument("--kind", choices=VALID_MSG_KINDS, default="handoff")
    p_send.add_argument("--json", action="store_true")

    p_reply = sub.add_parser("reply", help="Reply to an existing message ID")
    p_reply.add_argument("msg_id", type=int)
    p_reply.add_argument("body")
    p_reply.add_argument("--from", dest="sender", required=True)
    p_reply.add_argument("--kind", choices=VALID_MSG_KINDS, default="note")
    p_reply.add_argument("--json", action="store_true")

    p_inbox = sub.add_parser("inbox", help="Read messages (non-destructive unless --ack)")
    p_inbox.add_argument("--for", dest="recipient", default=None)
    p_inbox.add_argument("--ids", dest="message_ids", default="", help="Comma-separated message IDs to scope read/ack")
    p_inbox.add_argument("--all", dest="include_read", action="store_true")
    p_inbox.add_argument("--ack", action="store_true", help="Mark returned messages read (requires --for or --ids)")
    p_inbox.add_argument("--limit", type=int, default=10)
    p_inbox.add_argument("--json", action="store_true")

    p_prime = sub.add_parser("prime", help="Print compact project briefing for a new chat")
    p_prime.add_argument("--for", dest="agent", default=None)
    p_prime.add_argument("--limit", type=int, default=3)
    p_prime.add_argument("--stale-hours", type=float, default=DEFAULT_STALE_HOURS)
    p_prime.add_argument("--diff", action="store_true", help="Include bounded git diff --stat")
    p_prime.add_argument("--json", action="store_true")

    p_status = sub.add_parser("status", help="Show compact counts")
    p_status.add_argument("--json", action="store_true")

    p_doctor = sub.add_parser("doctor", help="Check CLI, store, git, and skill setup")
    p_doctor.add_argument("--json", action="store_true")

    p_setup = sub.add_parser("setup", help="Install CLI aliases and agent skills automatically")
    p_setup.add_argument("--init", action="store_true", help="Also initialize .handshk/ here")
    p_setup.add_argument("--json", action="store_true")

    p_mcp = sub.add_parser("mcp", help="Run zero-dependency stdio MCP server")
    p_mcp.add_argument("--root", default=None, help="Repository root containing .handshk/")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    pal = Palette(force_no_color=args.no_color)

    try:
        if args.command is None:
            maybe_auto_update(_repo_root(), __version__)
            root = find_root()
            if root is None:
                print(
                    f"{pal.bold('HANDSHK')} v{__version__} - minimal task graph & handoff mailbox\n"
                    f"Not initialized here. Run: {pal.bold('handshk init')}\n"
                    f"For all commands: {pal.dim('handshk --help')}"
                )
                return 0
            with Store(root) as store:
                tasks = store.list_tasks(limit=40)
                unread = store.inbox(include_read=False, ack=False, limit=5)
                print(format_board(tasks, unread, store.counts(), pal=pal))
            return 0

        if args.command == "dashboard":
            import time
            from .dashboard import dashboard, render

            if args.limit < 1:
                raise HandshkError("--limit must be positive")
            if args.watch and not sys.stdout.isatty():
                raise HandshkError("--watch requires a terminal")
            try:
                while True:
                    boards = dashboard(args.paths)
                    if args.json:
                        _print_json(boards)
                        return 0
                    width = shutil.get_terminal_size().columns
                    output = "\n\n".join(render(b, pal, args.limit, width) for b in boards)
                    print(("\033[2J\033[H" if args.watch else "") + output, flush=True)
                    if not args.watch:
                        return 0
                    time.sleep(2)
            except KeyboardInterrupt:
                return 0

        if args.command == "init":
            store, created = Store.init(share_from=args.share_from)
            try:
                payload = {
                    "root": str(store.root),
                    "db": str(store.path),
                    "created": created,
                }
            finally:
                store.close_db()
            if args.json:
                _print_json(payload)
            else:
                state = "Shared" if args.share_from else ("Initialized" if created else "Already initialized")
                print(f"{pal.ok(state)}: {payload['db']}")
            return 0

        if args.command == "setup":
            result = _run_setup(init_cwd=args.init)
            if args.json:
                _print_json(result)
            else:
                print(f"{pal.bold('HANDSHK setup')} complete")
                for b in result["bins"]:
                    print(f"  cli:   {pal.ok(b)}")
                for s in result["skills"]:
                    print(f"  skill: {pal.ok(s)}")
                for c in result["conflicts"]:
                    print(f"  {pal.warn('conflict:')} {c}")
                if result["initialized_db"]:
                    print(f"  store: {pal.ok(result['initialized_db'])}")
                if not result["bin_on_path"]:
                    print(f"  {pal.warn('note:')} add ~/.local/bin to your PATH and reopen your shell")
            return 0

        if args.command == "doctor":
            report = _run_doctor()
            if args.json:
                _print_json(report)
            else:
                _print_doctor(report, pal)
            return 0

        if args.command == "mcp":
            root = Path(args.root).resolve() if args.root else find_root()
            if root is None:
                raise HandshkError("HANDSHK is not initialized here. Run: handshk init")
            return serve_mcp(root)

        with _open_store() as store:
            if args.command in ("ui", "tui"):
                if not sys.stdin.isatty() or not sys.stdout.isatty():
                    raise HandshkError("Interactive UI requires a TTY terminal. Use: handshk board")
                try:
                    from .tui import run_tui
                except ImportError as exc:
                    raise HandshkError(
                        "Interactive UI requires curses (unavailable in this Python build). "
                        "Use 'handshk board' or install windows-curses on Windows."
                    ) from exc
                return run_tui(store)

            if args.command == "board":
                tasks = store.list_tasks(limit=args.limit)
                unread = store.inbox(include_read=False, ack=False, limit=5)
                counts = store.counts()
                if args.json:
                    _print_json({"counts": counts, "tasks": tasks, "unread": unread})
                else:
                    print(
                        format_board(
                            tasks, unread, counts, pal=pal, term_width=args.width
                        )
                    )
                return 0

            if args.command == "add":
                task = store.add_task(
                    args.title,
                    spec=args.spec,
                    files=_split_csv(args.files),
                    blocked_by=_split_csv(args.blocked_by),
                    priority=args.priority,
                )
                if args.json:
                    _print_json(task)
                else:
                    print(f"Added {pal.bold(task['id'])}: {task['title']}")
                return 0

            if args.command == "show":
                task = store.task_detail(args.task_id)
                if args.json:
                    _print_json(task)
                else:
                    print(format_task_detail(task, pal))
                return 0

            if args.command == "block":
                task = store.add_blocker(args.task_id, args.blocker_id)
                if args.json:
                    _print_json(task)
                else:
                    print(f"{pal.bold(task['id'])} now blocked by {args.blocker_id}")
                return 0

            if args.command == "ready":
                tasks = store.ready_tasks(limit=args.limit)
                if args.json:
                    _print_json(tasks)
                elif not tasks:
                    print("No ready tasks.")
                else:
                    print("\n".join(format_task_line(t, pal, indent="") for t in tasks))
                return 0

            if args.command == "list":
                tasks = store.list_tasks(status=args.status, limit=args.limit)
                if args.json:
                    _print_json(tasks)
                elif not tasks:
                    print("No matching tasks.")
                else:
                    print("\n".join(format_task_line(t, pal, indent="") for t in tasks))
                return 0

            if args.command == "log":
                tasks = store.recent_done(limit=args.limit)
                if args.json:
                    _print_json(tasks)
                else:
                    print(format_log(tasks, pal))
                return 0

            if args.command == "search":
                hits = store.search(
                    args.query,
                    limit=args.limit,
                    include_archive=args.include_archive,
                )
                decs = hits.get("decisions", [])
                if args.json:
                    _print_json(hits)
                elif not hits["tasks"] and not hits["messages"] and not decs:
                    print(f"No matches for '{args.query}'.")
                else:
                    skipped = hits.get("archive_skipped", 0)
                    skip_txt = f", skipped:{skipped}" if skipped else ""
                    print(
                        f"{pal.bold('SEARCH')}  '{args.query}'  "
                        f"{pal.dim('(' + hits['engine'] + ', ' + str(len(hits['tasks'])) + ' tasks, ' + str(len(hits['messages'])) + ' messages, ' + str(len(decs)) + ' decisions' + skip_txt + ')')}"
                    )
                    if hits["tasks"]:
                        print(pal.bold("TASKS:"))
                        for t in hits["tasks"]:
                            src = pal.dim(f"[{t.get('source', 'live')}]")
                            print(f"{format_task_line(t, pal)} {src}")
                            if t.get("summary"):
                                print(f"    {pal.dim(t['summary'].replace(chr(10), ' ')[:120])}")
                    if decs:
                        print(pal.bold("DECISIONS:"))
                        for d in decs:
                            print(format_decision_line(d, pal))
                    if hits["messages"]:
                        print(pal.bold("MESSAGES:"))
                        for m in hits["messages"]:
                            src = pal.dim(f"[{m.get('source', 'live')}]")
                            print(f"{format_message_line(m, pal)} {src}")
                return 0

            if args.command == "decide":
                commit_ref = args.commit_ref or head_short(store.root)
                dec = store.add_decision(
                    title=args.title,
                    rationale=args.rationale,
                    task_id=args.task_id,
                    files=_split_csv(args.files),
                    commit_ref=commit_ref,
                    author=args.author,
                )
                if args.json:
                    _print_json(dec)
                else:
                    print(format_decision_line(dec, pal, indent=""))
                return 0

            if args.command == "decisions":
                decs = store.list_decisions(limit=args.limit, task_id=args.task_id)
                if args.json:
                    _print_json(decs)
                elif not decs:
                    print("No decisions recorded.")
                else:
                    print("\n".join(format_decision_line(d, pal, indent="") for d in decs))
                return 0

            if args.command == "archive":
                res = store.archive(older_than_days=args.days, dry_run=args.dry_run)
                if args.json:
                    _print_json(res)
                else:
                    prefix = "DRY RUN" if res["dry_run"] else "ARCHIVED"
                    print(
                        f"{pal.bold(prefix)}  tasks:{res['archived_tasks']}  "
                        f"messages:{res['archived_messages']}  "
                        f"saved:{res['bytes_saved']}B"
                    )
                    if res["archive_path"]:
                        print(f"  wrote: {res['archive_path']}")
                return 0

            if args.command == "claim":
                task = store.claim_task(args.task_id, agent=args.agent,
                                        files=_split_csv(args.files) if args.files is not None else None)
                if args.json:
                    _print_json(task)
                else:
                    print(f"Claimed {pal.bold(task['id'])} as {task['owner']}: {task['title']}")
                    for other in task.get("overlaps", []):
                        print(pal.warn(f"Overlap with {other['id']} @{other['owner']}: "
                                       f"{', '.join(other['files'])}"), file=sys.stderr)
                return 0

            if args.command == "release":
                task = store.release_task(args.task_id, agent=args.agent)
                if args.json:
                    _print_json(task)
                else:
                    print(f"Released {pal.bold(task['id'])} back to open")
                return 0

            if args.command == "close":
                commit_ref = args.commit_ref or head_short(store.root)
                task = store.close_task(
                    args.task_id,
                    summary=args.summary,
                    files=_split_csv(args.files),
                    commit_ref=commit_ref,
                    agent=args.agent,
                    review_by=args.review_by,
                )
                if args.json:
                    _print_json(task)
                else:
                    unblocked = (
                        f" | unblocked: {', '.join(task['unblocked'])}"
                        if task["unblocked"]
                        else ""
                    )
                    rev_note = (
                        f" | review #{task['review']['id']} -> {task['review']['reviewer']}"
                        if task.get("review")
                        else ""
                    )
                    print(f"{pal.ok('Closed')} {pal.bold(task['id'])}{unblocked}{rev_note}")
                return 0

            if args.command == "review":
                if args.resolve_id is not None:
                    if not args.agent or not args.outcome:
                        raise HandshkError("--resolve requires --as <reviewer> and --outcome.")
                    rev = store.resolve_review(
                        review_id=args.resolve_id,
                        reviewer=args.agent,
                        outcome=args.outcome,
                        note=args.note,
                    )
                    if args.json:
                        _print_json(rev)
                    else:
                        print(format_review_line(rev, pal, indent=""))
                    return 0
                if args.task_id:
                    if not args.reviewer or not args.requester:
                        raise HandshkError("Requesting review requires --to <reviewer> and --from <requester>.")
                    rev = store.request_review(
                        task_id=args.task_id,
                        reviewer=args.reviewer,
                        requester=args.requester,
                        note=args.note,
                    )
                    if args.json:
                        _print_json(rev)
                    else:
                        print(format_review_line(rev, pal, indent=""))
                    return 0
                revs = store.pending_reviews(reviewer=args.agent or args.reviewer, limit=args.limit)
                if args.json:
                    _print_json(revs)
                elif not revs:
                    print("No pending reviews.")
                else:
                    print("\n".join(format_review_line(r, pal, indent="") for r in revs))
                return 0

            if args.command == "handoffs":
                items = store.handoff_status(
                    recipient=args.recipient,
                    stale_hours=args.stale_hours,
                    limit=args.limit,
                    include_completed=args.include_completed,
                )
                if args.json:
                    _print_json(items)
                elif not items:
                    print("No matching handoffs.")
                else:
                    print("\n".join(format_handoff_line(h, pal, indent="") for h in items))
                return 0

            if args.command == "send":
                msg = store.send_message(
                    sender=args.sender,
                    recipient=args.recipient,
                    body=args.body,
                    kind=args.kind,
                    task_id=args.task_id,
                )
                if args.json:
                    _print_json(msg)
                else:
                    print(f"Sent #{msg['id']} [{msg['kind']}] {msg['sender']}->{msg['recipient']}")
                return 0

            if args.command == "reply":
                msg = store.reply_message(
                    msg_id=args.msg_id,
                    sender=args.sender,
                    body=args.body,
                    kind=args.kind,
                )
                if args.json:
                    _print_json(msg)
                else:
                    print(f"Replied #{msg['id']} [{msg['kind']}] {msg['sender']}->{msg['recipient']}")
                return 0

            if args.command == "inbox":
                raw_ids = _split_csv(args.message_ids)
                msg_ids: list[int] | None = None
                if raw_ids:
                    try:
                        msg_ids = [int(item) for item in raw_ids]
                    except ValueError as exc:
                        raise HandshkError(f"Invalid message ID in --ids: {exc}") from exc
                msgs = store.inbox(
                    recipient=args.recipient,
                    include_read=args.include_read,
                    ack=args.ack,
                    limit=args.limit,
                    message_ids=msg_ids,
                )
                if args.json:
                    _print_json(msgs)
                elif not msgs:
                    print("Inbox empty.")
                else:
                    print("\n".join(format_message_line(m, pal, indent="") for m in msgs))
                return 0

            if args.command == "prime":
                brief = store.prime(
                    agent=args.agent,
                    limit=args.limit,
                    stale_hours=args.stale_hours,
                )
                diff = diff_summary(store.root) if args.diff else ""
                if diff:
                    brief["diff_stat"] = diff
                if args.json:
                    _print_json(brief)
                else:
                    print(format_prime(brief, diff, pal))
                return 0

            if args.command == "status":
                counts = store.counts()
                if args.json:
                    _print_json(counts)
                else:
                    print(
                        f"ready:{counts['ready']} active:{counts['in_progress']} "
                        f"open:{counts['open']} done:{counts['done']} unread:{counts['unread']}"
                    )
                return 0

    except HandshkError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0
