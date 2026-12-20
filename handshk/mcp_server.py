"""Zero-dependency stdio MCP server exposing HANDSHK tools to any MCP agent."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .git_ctx import diff_summary, head_short
from .store import HandshkError, Store

PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "handshk_prime",
        "description": "Return compact project briefing (counts, active, ready, unread messages, recent summaries) with minimal tokens.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string", "description": "Filter unread mailbox for this agent name"},
                "limit": {"type": "integer", "default": 3},
                "include_diff": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "handshk_ready",
        "description": "List only unblocked open tasks ready to claim.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 10}},
        },
    },
    {
        "name": "handshk_add",
        "description": "Create a task with optional blocker dependencies.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "spec": {"type": "string", "default": ""},
                "blocked_by": {"type": "array", "items": {"type": "string"}},
                "priority": {"type": "integer", "enum": [1, 2, 3], "default": 2},
            },
            "required": ["title"],
        },
    },
    {
        "name": "handshk_claim",
        "description": "Claim an unblocked task for an agent.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "agent": {"type": "string"},
            },
            "required": ["task_id", "agent"],
        },
    },
    {
        "name": "handshk_send",
        "description": "Send a short handoff, question, review, or note to another agent's mailbox.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sender": {"type": "string"},
                "recipient": {"type": "string"},
                "body": {"type": "string"},
                "kind": {"type": "string", "enum": ["handoff", "question", "review", "note"], "default": "handoff"},
                "task_id": {"type": "string"},
            },
            "required": ["sender", "recipient", "body"],
        },
    },
    {
        "name": "handshk_inbox",
        "description": "Read mailbox messages (non-destructive unless ack=true; ack requires recipient or message_ids).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "recipient": {"type": "string"},
                "message_ids": {"type": "array", "items": {"type": "integer"}},
                "include_read": {"type": "boolean", "default": False},
                "ack": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 10},
            },
        },
    },
    {
        "name": "handshk_close",
        "description": "Close a task with a compact summary and return newly unblocked task IDs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "summary": {"type": "string"},
                "files": {"type": "array", "items": {"type": "string"}},
                "commit_ref": {"type": "string"},
            },
            "required": ["task_id", "summary"],
        },
    },
    {
        "name": "handshk_search",
        "description": "Search past tasks, summaries, files, and mailbox messages (FTS5 with escaped LIKE fallback) and return only top matches.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "default": 5},
            },
            "required": ["query"],
        },
    },
]


def dispatch_tool(store: Store, name: str, args: dict[str, Any]) -> Any:
    """Execute one MCP tool call against the store."""
    if name == "handshk_prime":
        data = store.prime(agent=args.get("agent"), limit=int(args.get("limit", 3)))
        if args.get("include_diff"):
            data["diff_stat"] = diff_summary(store.root)
        return data
    if name == "handshk_ready":
        return store.ready_tasks(limit=int(args.get("limit", 10)))
    if name == "handshk_add":
        return store.add_task(
            title=args["title"],
            spec=args.get("spec", ""),
            blocked_by=args.get("blocked_by"),
            priority=int(args.get("priority", 2)),
        )
    if name == "handshk_claim":
        return store.claim_task(args["task_id"], agent=args["agent"])
    if name == "handshk_send":
        return store.send_message(
            sender=args["sender"],
            recipient=args["recipient"],
            body=args["body"],
            kind=args.get("kind", "handoff"),
            task_id=args.get("task_id"),
        )
    if name == "handshk_inbox":
        return store.inbox(
            recipient=args.get("recipient"),
            include_read=bool(args.get("include_read", False)),
            ack=bool(args.get("ack", False)),
            limit=int(args.get("limit", 10)),
            message_ids=args.get("message_ids"),
        )
    if name == "handshk_close":
        commit_ref = args.get("commit_ref") or head_short(store.root)
        return store.close_task(
            task_id=args["task_id"],
            summary=args["summary"],
            files=args.get("files"),
            commit_ref=commit_ref,
        )
    if name == "handshk_search":
        return store.search(query=args["query"], limit=int(args.get("limit", 5)))
    raise HandshkError(f"Unknown tool: {name}")


def handle_request(store: Store, msg: dict[str, Any]) -> dict[str, Any] | None:
    """Handle one JSON-RPC 2.0 request. Returns None for notifications."""
    method = msg.get("method", "")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if req_id is None:
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "handshk", "version": __version__},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name", "")
        tool_args = params.get("arguments") or {}
        try:
            out = dispatch_tool(store, name, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(out, indent=2)}],
                    "isError": False,
                },
            }
        except (HandshkError, KeyError, TypeError, ValueError) as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"error: {exc}"}],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve(root: Path) -> int:
    """Run newline-delimited JSON-RPC 2.0 MCP loop on stdin/stdout."""
    with Store(root) as store:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                err = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                sys.stdout.write(json.dumps(err) + "\n")
                sys.stdout.flush()
                continue
            resp = handle_request(store, msg)
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
    return 0
