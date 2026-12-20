"""Minimal CLI for HANDSHK."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .git_ctx import diff_summary, head_short
from .mcp_server import serve as serve_mcp
from .store import HandshkError, Store, VALID_MSG_KINDS, VALID_STATUSES, find_root


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2))


def _format_task_line(task: dict[str, Any]) -> str:
    owner = f" @{task['owner']}" if task.get("owner") else ""
    blockers = (
        f" [blocked: {','.join(task['open_blockers'])}]"
        if task.get("open_blockers")
        else ""
    )
    return f"  {task['id']} [p{task['priority']}] {task['status']}{owner}: {task['title']}{blockers}"


def _open_store(cwd: Path | None = None) -> Store:
    root = find_root(cwd)
    if root is None:
        raise HandshkError("HANDSHK is not initialized here. Run: handshk init")
    return Store(root)


def _split_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="handshk",
        description="Minimal, low-token task graph and handoff mailbox for coding agents.",
    )
    parser.add_argument("--version", action="version", version=f"handshk {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize .handshk/state.db in current repo")
    p_init.add_argument("--json", action="store_true")

    p_add = sub.add_parser("add", help="Add a task with optional blockers")
    p_add.add_argument("title")
    p_add.add_argument("--spec", default="", help="Short goal or acceptance check")
    p_add.add_argument("--blocked-by", default="", help="Comma-separated blocker task IDs")
    p_add.add_argument("--priority", type=int, default=2, choices=[1, 2, 3])
    p_add.add_argument("--json", action="store_true")

    p_ready = sub.add_parser("ready", help="List only unblocked open tasks")
    p_ready.add_argument("--limit", type=int, default=10)
    p_ready.add_argument("--json", action="store_true")

    p_list = sub.add_parser("list", help="List tasks optionally filtered by status")
    p_list.add_argument("--status", choices=VALID_STATUSES)
    p_list.add_argument("--limit", type=int, default=20)
    p_list.add_argument("--json", action="store_true")

    p_claim = sub.add_parser("claim", help="Claim an unblocked task for an agent")
    p_claim.add_argument("task_id")
    p_claim.add_argument("--as", dest="agent", required=True)
    p_claim.add_argument("--json", action="store_true")

    p_close = sub.add_parser("close", help="Close a task with a compact summary")
    p_close.add_argument("task_id")
    p_close.add_argument("--summary", required=True, help="Short outcome summary")
    p_close.add_argument("--files", default="", help="Comma-separated modified files")
    p_close.add_argument("--commit", dest="commit_ref", default="", help="Commit SHA (auto if omitted)")
    p_close.add_argument("--json", action="store_true")

    p_send = sub.add_parser("send", help="Send a short handoff or question to another agent")
    p_send.add_argument("body")
    p_send.add_argument("--from", dest="sender", required=True)
    p_send.add_argument("--to", dest="recipient", required=True)
    p_send.add_argument("--task", dest="task_id", default=None)
    p_send.add_argument("--kind", choices=VALID_MSG_KINDS, default="handoff")
    p_send.add_argument("--json", action="store_true")

    p_inbox = sub.add_parser("inbox", help="Read messages (non-destructive unless --ack)")
    p_inbox.add_argument("--for", dest="recipient", default=None)
    p_inbox.add_argument("--all", dest="include_read", action="store_true")
    p_inbox.add_argument("--ack", action="store_true", help="Mark returned messages read")
    p_inbox.add_argument("--limit", type=int, default=10)
    p_inbox.add_argument("--json", action="store_true")

    p_prime = sub.add_parser("prime", help="Print compact project briefing for a new chat")
    p_prime.add_argument("--for", dest="agent", default=None)
    p_prime.add_argument("--limit", type=int, default=3)
    p_prime.add_argument("--diff", action="store_true", help="Include bounded git diff --stat")
    p_prime.add_argument("--json", action="store_true")

    p_status = sub.add_parser("status", help="Show compact counts")
    p_status.add_argument("--json", action="store_true")

    p_mcp = sub.add_parser("mcp", help="Run zero-dependency stdio MCP server")
    p_mcp.add_argument("--root", default=None, help="Repository root containing .handshk/")

    return parser


def _render_prime(brief: dict[str, Any], diff: str) -> str:
    c = brief["counts"]
    lines = [
        f"HANDSHK | ready:{c['ready']} active:{c['in_progress']} open:{c['open']} done:{c['done']} unread:{c['unread']}"
    ]
    if brief["active"]:
        lines.append("ACTIVE:")
        lines.extend(_format_task_line(t) for t in brief["active"])
    if brief["ready"]:
        lines.append("READY:")
        lines.extend(_format_task_line(t) for t in brief["ready"])
    if brief["unread"]:
        lines.append("UNREAD:")
        for m in brief["unread"]:
            ref = f" ({m['task_id']})" if m.get("task_id") else ""
            lines.append(f"  #{m['id']} [{m['kind']}] {m['sender']}->{m['recipient']}{ref}: {m['body']}")
    if brief["recent_done"]:
        lines.append("RECENT DONE:")
        for t in brief["recent_done"]:
            sha = f" [{t['commit_ref']}]" if t.get("commit_ref") else ""
            summary = t["summary"].replace("\n", " ")[:140]
            lines.append(f"  {t['id']}{sha}: {t['title']} -- {summary}")
    if diff:
        lines.append("DIFF:")
        for line in diff.splitlines():
            lines.append(f"  {line}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            store, created = Store.init()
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
                state = "Initialized" if created else "Already initialized"
                print(f"{state}: {payload['db']}")
            return 0

        if args.command == "mcp":
            root = Path(args.root).resolve() if args.root else find_root()
            if root is None:
                raise HandshkError("HANDSHK is not initialized here. Run: handshk init")
            return serve_mcp(root)

        with _open_store() as store:
            if args.command == "add":
                task = store.add_task(
                    args.title,
                    spec=args.spec,
                    blocked_by=_split_csv(args.blocked_by),
                    priority=args.priority,
                )
                if args.json:
                    _print_json(task)
                else:
                    print(f"Added {task['id']}: {task['title']}")
                return 0

            if args.command == "ready":
                tasks = store.ready_tasks(limit=args.limit)
                if args.json:
                    _print_json(tasks)
                elif not tasks:
                    print("No ready tasks.")
                else:
                    print("\n".join(_format_task_line(t).lstrip() for t in tasks))
                return 0

            if args.command == "list":
                tasks = store.list_tasks(status=args.status, limit=args.limit)
                if args.json:
                    _print_json(tasks)
                elif not tasks:
                    print("No matching tasks.")
                else:
                    print("\n".join(_format_task_line(t).lstrip() for t in tasks))
                return 0

            if args.command == "claim":
                task = store.claim_task(args.task_id, agent=args.agent)
                if args.json:
                    _print_json(task)
                else:
                    print(f"Claimed {task['id']} as {task['owner']}: {task['title']}")
                return 0

            if args.command == "close":
                commit_ref = args.commit_ref or head_short(store.root)
                task = store.close_task(
                    args.task_id,
                    summary=args.summary,
                    files=_split_csv(args.files),
                    commit_ref=commit_ref,
                )
                if args.json:
                    _print_json(task)
                else:
                    unblocked = (
                        f" | unblocked: {', '.join(task['unblocked'])}"
                        if task["unblocked"]
                        else ""
                    )
                    print(f"Closed {task['id']}{unblocked}")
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

            if args.command == "inbox":
                msgs = store.inbox(
                    recipient=args.recipient,
                    include_read=args.include_read,
                    ack=args.ack,
                    limit=args.limit,
                )
                if args.json:
                    _print_json(msgs)
                elif not msgs:
                    print("Inbox empty.")
                else:
                    for m in msgs:
                        ref = f" ({m['task_id']})" if m.get("task_id") else ""
                        mark = " [read]" if m.get("read_at") else ""
                        print(f"#{m['id']} [{m['kind']}]{mark} {m['sender']}->{m['recipient']}{ref}: {m['body']}")
                return 0

            if args.command == "prime":
                brief = store.prime(agent=args.agent, limit=args.limit)
                diff = diff_summary(store.root) if args.diff else ""
                if diff:
                    brief["diff_stat"] = diff
                if args.json:
                    _print_json(brief)
                else:
                    print(_render_prime(brief, diff))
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
