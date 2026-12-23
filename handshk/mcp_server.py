"""Zero-dependency stdio MCP server exposing HANDSHK tools to any MCP agent."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .git_ctx import diff_summary, head_short
from .store import DEFAULT_STALE_HOURS, HandshkError, Store

PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "handshk_prime",
        "description": "Return compact project briefing (counts, active, ready, unread messages, recent summaries) with minimal tokens.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string", "description": "Personalize briefing (owned, reviews, stale handoffs, next actions) and filter unread mailbox"},
                "limit": {"type": "integer", "default": 3},
                "stale_hours": {"type": "number", "default": DEFAULT_STALE_HOURS},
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
                "files": {"type": "array", "items": {"type": "string"}, "description": "Planned repository-relative files"},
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
                "files": {"type": "array", "items": {"type": "string"}, "description": "Planned repository-relative files"},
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
                "agent": {"type": "string", "description": "Optional owner check before closing"},
                "review_by": {"type": "string", "description": "Optional reviewer agent to route finished work for review"},
            },
            "required": ["task_id", "summary"],
        },
    },
    {
        "name": "handshk_review",
        "description": "Request a task review, list pending reviews, or resolve a pending review with an explicit outcome.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["request", "resolve", "list"], "default": "list"},
                "task_id": {"type": "string"},
                "reviewer": {"type": "string"},
                "requester": {"type": "string"},
                "review_id": {"type": "integer"},
                "outcome": {"type": "string", "enum": ["approved", "changes_requested"]},
                "note": {"type": "string", "default": ""},
                "limit": {"type": "integer", "default": 10},
            },
        },
    },
    {
        "name": "handshk_handoffs",
        "description": "List handoff messages with explicit delivery/read, claim, completion, review outcome, and stale status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "recipient": {"type": "string"},
                "stale_hours": {"type": "number", "default": DEFAULT_STALE_HOURS},
                "include_completed": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "handshk_decide",
        "description": "Record a technical decision with rationale for session memory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "rationale": {"type": "string"},
                "task_id": {"type": "string"},
                "files": {"type": "array", "items": {"type": "string"}},
                "commit_ref": {"type": "string"},
                "author": {"type": "string"},
            },
            "required": ["title", "rationale"],
        },
    },
    {
        "name": "handshk_decisions",
        "description": "List recorded decisions with rationale, newest first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "limit": {"type": "integer", "default": 10},
            },
        },
    },
    {
        "name": "handshk_search",
        "description": "Search past tasks, summaries, files, decisions, mailbox messages, and archived JSONL with source labels and deduplication.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "default": 5},
                "include_archive": {"type": "boolean", "default": False},
            },
            "required": ["query"],
        },
    },
]


def _is_valid_req_id(value: Any) -> bool:
    return value is None or (isinstance(value, (str, int)) and not isinstance(value, bool))


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id if _is_valid_req_id(req_id) else None,
        "error": {"code": code, "message": message},
    }


def _require_str(args: dict[str, Any], key: str) -> str:
    val = args.get(key)
    if not isinstance(val, str):
        raise ValueError(f"'{key}' must be a string")
    return val


def _optional_int(args: dict[str, Any], key: str, default: int) -> int:
    val = args.get(key, default)
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"'{key}' must be an integer")
    return val


def dispatch_tool(store: Store, name: str, args: dict[str, Any]) -> Any:
    """Execute one MCP tool call against the store."""
    if name == "handshk_prime":
        agent = args.get("agent")
        if agent is not None and not isinstance(agent, str):
            raise ValueError("'agent' must be a string")
        stale_hours = args.get("stale_hours", DEFAULT_STALE_HOURS)
        if isinstance(stale_hours, bool) or not isinstance(stale_hours, (int, float)):
            raise ValueError("'stale_hours' must be a number")
        data = store.prime(
            agent=agent,
            limit=_optional_int(args, "limit", 3),
            stale_hours=float(stale_hours),
        )
        if args.get("include_diff"):
            data["diff_stat"] = diff_summary(store.root)
        return data
    if name == "handshk_ready":
        return store.ready_tasks(limit=_optional_int(args, "limit", 10))
    if name in ("handshk_add", "handshk_claim", "handshk_close"):
        files = args.get("files")
        if files is not None and (
            not isinstance(files, list) or not all(isinstance(x, str) for x in files)
        ):
            raise ValueError("'files' must be an array of strings")
    if name == "handshk_add":
        blocked_by = args.get("blocked_by")
        if blocked_by is not None and (
            not isinstance(blocked_by, list) or not all(isinstance(x, str) for x in blocked_by)
        ):
            raise ValueError("'blocked_by' must be an array of strings")
        spec = args.get("spec", "")
        if not isinstance(spec, str):
            raise ValueError("'spec' must be a string")
        return store.add_task(
            files=files,
            title=_require_str(args, "title"),
            spec=spec,
            blocked_by=blocked_by,
            priority=_optional_int(args, "priority", 2),
        )
    if name == "handshk_claim":
        return store.claim_task(
            _require_str(args, "task_id"),
            files=files,
            agent=_require_str(args, "agent"),
        )
    if name == "handshk_send":
        kind = args.get("kind", "handoff")
        if not isinstance(kind, str):
            raise ValueError("'kind' must be a string")
        task_id = args.get("task_id")
        if task_id is not None and not isinstance(task_id, str):
            raise ValueError("'task_id' must be a string")
        return store.send_message(
            sender=_require_str(args, "sender"),
            recipient=_require_str(args, "recipient"),
            body=_require_str(args, "body"),
            kind=kind,
            task_id=task_id,
        )
    if name == "handshk_inbox":
        recipient = args.get("recipient")
        if recipient is not None and not isinstance(recipient, str):
            raise ValueError("'recipient' must be a string")
        msg_ids = args.get("message_ids")
        if msg_ids is not None and (
            not isinstance(msg_ids, list)
            or not all(isinstance(x, int) and not isinstance(x, bool) for x in msg_ids)
        ):
            raise ValueError("'message_ids' must be an array of integers")
        return store.inbox(
            recipient=recipient,
            include_read=bool(args.get("include_read", False)),
            ack=bool(args.get("ack", False)),
            limit=_optional_int(args, "limit", 10),
            message_ids=msg_ids,
        )
    if name == "handshk_close":
        commit_raw = args.get("commit_ref")
        if commit_raw is not None and not isinstance(commit_raw, str):
            raise ValueError("'commit_ref' must be a string")
        agent = args.get("agent")
        if agent is not None and not isinstance(agent, str):
            raise ValueError("'agent' must be a string")
        review_by = args.get("review_by")
        if review_by is not None and not isinstance(review_by, str):
            raise ValueError("'review_by' must be a string")
        commit_ref = commit_raw or head_short(store.root)
        return store.close_task(
            task_id=_require_str(args, "task_id"),
            summary=_require_str(args, "summary"),
            files=files,
            commit_ref=commit_ref,
            agent=agent,
            review_by=review_by,
        )
    if name == "handshk_review":
        action = args.get("action", "list")
        if action == "request":
            note = args.get("note", "")
            if not isinstance(note, str):
                raise ValueError("'note' must be a string")
            return store.request_review(
                task_id=_require_str(args, "task_id"),
                reviewer=_require_str(args, "reviewer"),
                requester=_require_str(args, "requester"),
                note=note,
            )
        if action == "resolve":
            rid = args.get("review_id")
            if isinstance(rid, bool) or not isinstance(rid, int):
                raise ValueError("'review_id' must be an integer")
            note = args.get("note", "")
            if not isinstance(note, str):
                raise ValueError("'note' must be a string")
            return store.resolve_review(
                review_id=rid,
                reviewer=_require_str(args, "reviewer"),
                outcome=_require_str(args, "outcome"),
                note=note,
            )
        if action == "list":
            reviewer = args.get("reviewer")
            if reviewer is not None and not isinstance(reviewer, str):
                raise ValueError("'reviewer' must be a string")
            return store.pending_reviews(
                reviewer=reviewer,
                limit=_optional_int(args, "limit", 10),
            )
        raise ValueError(f"Unknown review action: {action}")
    if name == "handshk_handoffs":
        recipient = args.get("recipient")
        if recipient is not None and not isinstance(recipient, str):
            raise ValueError("'recipient' must be a string")
        stale_hours = args.get("stale_hours", DEFAULT_STALE_HOURS)
        if isinstance(stale_hours, bool) or not isinstance(stale_hours, (int, float)):
            raise ValueError("'stale_hours' must be a number")
        return store.handoff_status(
            recipient=recipient,
            stale_hours=float(stale_hours),
            limit=_optional_int(args, "limit", 20),
            include_completed=bool(args.get("include_completed", False)),
        )
    if name == "handshk_decide":
        files = args.get("files")
        if files is not None and (
            not isinstance(files, list) or not all(isinstance(x, str) for x in files)
        ):
            raise ValueError("'files' must be an array of strings")
        task_id = args.get("task_id")
        if task_id is not None and not isinstance(task_id, str):
            raise ValueError("'task_id' must be a string")
        commit_raw = args.get("commit_ref")
        if commit_raw is not None and not isinstance(commit_raw, str):
            raise ValueError("'commit_ref' must be a string")
        author = args.get("author", "")
        if not isinstance(author, str):
            raise ValueError("'author' must be a string")
        return store.add_decision(
            title=_require_str(args, "title"),
            rationale=_require_str(args, "rationale"),
            task_id=task_id,
            files=files,
            commit_ref=commit_raw or head_short(store.root),
            author=author,
        )
    if name == "handshk_decisions":
        task_id = args.get("task_id")
        if task_id is not None and not isinstance(task_id, str):
            raise ValueError("'task_id' must be a string")
        return store.list_decisions(
            limit=_optional_int(args, "limit", 10),
            task_id=task_id,
        )
    if name == "handshk_search":
        return store.search(
            query=_require_str(args, "query"),
            limit=_optional_int(args, "limit", 5),
            include_archive=bool(args.get("include_archive", False)),
        )
    raise HandshkError(f"Unknown tool: {name}")


def handle_request(store: Store, msg: Any) -> dict[str, Any] | None:
    """Handle one JSON-RPC 2.0 request. Returns None for valid notifications."""
    if not isinstance(msg, dict):
        return _rpc_error(None, -32600, "Invalid Request: expected a JSON object")

    has_id = "id" in msg
    req_id = msg.get("id")
    if has_id and not _is_valid_req_id(req_id):
        return _rpc_error(None, -32600, "Invalid Request: id must be a string, number, or null")

    method = msg.get("method")
    if not isinstance(method, str) or not method:
        return _rpc_error(req_id, -32600, "Invalid Request: method must be a non-empty string")

    if "params" in msg and msg["params"] is not None and not isinstance(msg["params"], dict):
        if not has_id:
            return None
        return _rpc_error(req_id, -32602, "Invalid params: expected an object")
    params: dict[str, Any] = msg.get("params") or {}

    if not has_id or req_id is None:
        return None

    if method == "initialize":
        proto = params.get("protocolVersion", PROTOCOL_VERSION)
        if not isinstance(proto, str):
            return _rpc_error(req_id, -32602, "Invalid params: protocolVersion must be a string")
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "handshk", "version": __version__},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return _rpc_error(req_id, -32602, "Invalid params: tool name must be a non-empty string")
        raw_args = params.get("arguments")
        if raw_args is not None and not isinstance(raw_args, dict):
            return _rpc_error(req_id, -32602, "Invalid params: arguments must be an object")
        tool_args: dict[str, Any] = raw_args or {}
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
    return _rpc_error(req_id, -32601, f"Method not found: {method}")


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
                err = _rpc_error(None, -32700, f"Parse error: {exc}")
                sys.stdout.write(json.dumps(err) + "\n")
                sys.stdout.flush()
                continue
            try:
                resp = handle_request(store, msg)
            except Exception as exc:
                req_id = msg.get("id") if isinstance(msg, dict) else None
                resp = _rpc_error(req_id, -32603, f"Internal error: {exc}")
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
    return 0
