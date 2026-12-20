"""SQLite-backed task graph and handoff mailbox for HANDSHK."""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path
from typing import Any

DB_DIR = ".handshk"
DB_NAME = "state.db"
VALID_STATUSES = ("open", "in_progress", "blocked", "done")
VALID_MSG_KINDS = ("handoff", "question", "review", "note")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    spec TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'in_progress', 'blocked', 'done')),
    owner TEXT,
    priority INTEGER NOT NULL DEFAULT 2 CHECK (priority BETWEEN 1 AND 3),
    summary TEXT NOT NULL DEFAULT '',
    files TEXT NOT NULL DEFAULT '',
    commit_ref TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deps (
    task_id TEXT NOT NULL,
    blocker_id TEXT NOT NULL,
    PRIMARY KEY (task_id, blocker_id),
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
    FOREIGN KEY (blocker_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    sender TEXT NOT NULL,
    recipient TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'handoff'
        CHECK (kind IN ('handoff', 'question', 'review', 'note')),
    body TEXT NOT NULL,
    read_at TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, priority);
CREATE INDEX IF NOT EXISTS idx_messages_recipient ON messages(recipient, read_at);
"""


class HandshkError(RuntimeError):
    """Domain error raised for invalid state transitions or missing items."""


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def find_root(start: Path | None = None) -> Path | None:
    """Walk upward from start to find an initialized .handshk directory."""
    cur = (start or Path.cwd()).resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / DB_DIR / DB_NAME).is_file():
            return candidate
    return None


def db_path(root: Path) -> Path:
    return root / DB_DIR / DB_NAME


class Store:
    """Single-file SQLite state store safe for concurrent local agents."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.path = db_path(self.root)
        if not self.path.is_file():
            raise HandshkError(f"Not initialized in {self.root}. Run: handshk init")
        self._conn = sqlite3.connect(self.path, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")

    @classmethod
    def init(cls, root: Path | None = None) -> tuple["Store", bool]:
        """Initialize .handshk/state.db in root. Returns (store, created)."""
        target = (root or Path.cwd()).resolve()
        path = db_path(target)
        created = not path.is_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=10.0)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('next_id', '1')"
            )
            conn.commit()
        finally:
            conn.close()
        return cls(target), created

    def close_db(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *_: object) -> None:
        self.close_db()

    def _next_task_id(self) -> str:
        row = self._conn.execute(
            "SELECT value FROM meta WHERE key = 'next_id'"
        ).fetchone()
        n = int(row["value"]) if row else 1
        self._conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('next_id', ?)",
            (str(n + 1),),
        )
        return f"hs-{n}"

    def _row_to_task(self, row: sqlite3.Row) -> dict[str, Any]:
        blockers = [
            r["blocker_id"]
            for r in self._conn.execute(
                "SELECT blocker_id FROM deps WHERE task_id = ? ORDER BY blocker_id",
                (row["id"],),
            ).fetchall()
        ]
        open_blockers = [
            r["blocker_id"]
            for r in self._conn.execute(
                """
                SELECT d.blocker_id
                FROM deps d
                JOIN tasks t ON t.id = d.blocker_id
                WHERE d.task_id = ? AND t.status != 'done'
                ORDER BY d.blocker_id
                """,
                (row["id"],),
            ).fetchall()
        ]
        return {
            "id": row["id"],
            "title": row["title"],
            "spec": row["spec"],
            "status": row["status"],
            "owner": row["owner"],
            "priority": row["priority"],
            "summary": row["summary"],
            "files": [f for f in row["files"].split(",") if f],
            "commit_ref": row["commit_ref"],
            "blocked_by": blockers,
            "open_blockers": open_blockers,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get_task(self, task_id: str) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        if not row:
            raise HandshkError(f"Task not found: {task_id}")
        return self._row_to_task(row)

    def task_detail(self, task_id: str) -> dict[str, Any]:
        """Return full task record with dependents and linked messages."""
        task = self.get_task(task_id)
        dependents = [
            r["task_id"]
            for r in self._conn.execute(
                "SELECT task_id FROM deps WHERE blocker_id = ? ORDER BY task_id",
                (task_id,),
            ).fetchall()
        ]
        messages = [
            dict(r)
            for r in self._conn.execute(
                "SELECT * FROM messages WHERE task_id = ? ORDER BY id ASC",
                (task_id,),
            ).fetchall()
        ]
        task["blocks"] = dependents
        task["messages"] = messages
        return task

    def add_blocker(self, task_id: str, blocker_id: str) -> dict[str, Any]:
        """Link blocker_id as a prerequisite of task_id with cycle detection."""
        blocker_id = blocker_id.strip()
        with self._conn:
            self.get_task(task_id)
            self.get_task(blocker_id)
            if task_id == blocker_id or self._has_path(blocker_id, task_id):
                raise HandshkError(f"Dependency cycle detected: {task_id} -> {blocker_id}")
            self._conn.execute(
                "INSERT OR IGNORE INTO deps (task_id, blocker_id) VALUES (?, ?)",
                (task_id, blocker_id),
            )
        return self.get_task(task_id)

    def release_task(self, task_id: str) -> dict[str, Any]:
        """Release a claimed task back to open state."""
        with self._conn:
            task = self.get_task(task_id)
            if task["status"] == "done":
                raise HandshkError(f"Task {task_id} is already done.")
            self._conn.execute(
                "UPDATE tasks SET status = 'open', owner = NULL, updated_at = ? WHERE id = ?",
                (_now(), task_id),
            )
        return self.get_task(task_id)

    def recent_done(self, limit: int = 10) -> list[dict[str, Any]]:
        """Return recently closed tasks (compressed memory ledger)."""
        rows = self._conn.execute(
            """
            SELECT * FROM tasks WHERE status = 'done'
            ORDER BY updated_at DESC, id DESC
            LIMIT ?
            """,
            (max(1, limit),),
        ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def integrity_check(self) -> str:
        row = self._conn.execute("PRAGMA integrity_check").fetchone()
        return str(row[0]) if row else "unknown"

    def _has_path(self, start: str, target: str) -> bool:
        seen: set[str] = set()
        stack = [start]
        while stack:
            node = stack.pop()
            if node == target:
                return True
            if node in seen:
                continue
            seen.add(node)
            rows = self._conn.execute(
                "SELECT blocker_id FROM deps WHERE task_id = ?", (node,)
            ).fetchall()
            stack.extend(r["blocker_id"] for r in rows)
        return False

    def add_task(
        self,
        title: str,
        spec: str = "",
        blocked_by: list[str] | None = None,
        priority: int = 2,
    ) -> dict[str, Any]:
        title = title.strip()
        if not title:
            raise HandshkError("Task title cannot be empty.")
        if priority not in (1, 2, 3):
            raise HandshkError("Priority must be 1 (high), 2 (normal), or 3 (low).")

        blockers = [b.strip() for b in (blocked_by or []) if b.strip()]
        now = _now()
        with self._conn:
            for b in blockers:
                exists = self._conn.execute(
                    "SELECT 1 FROM tasks WHERE id = ?", (b,)
                ).fetchone()
                if not exists:
                    raise HandshkError(f"Blocker task not found: {b}")
            task_id = self._next_task_id()
            self._conn.execute(
                """
                INSERT INTO tasks (id, title, spec, status, priority, created_at, updated_at)
                VALUES (?, ?, ?, 'open', ?, ?, ?)
                """,
                (task_id, title, spec.strip(), priority, now, now),
            )
            for b in dict.fromkeys(blockers):
                if b == task_id or self._has_path(b, task_id):
                    raise HandshkError(f"Dependency cycle detected: {task_id} -> {b}")
                self._conn.execute(
                    "INSERT INTO deps (task_id, blocker_id) VALUES (?, ?)",
                    (task_id, b),
                )
        return self.get_task(task_id)

    def ready_tasks(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT t.*
            FROM tasks t
            WHERE t.status = 'open'
              AND NOT EXISTS (
                  SELECT 1
                  FROM deps d
                  JOIN tasks b ON b.id = d.blocker_id
                  WHERE d.task_id = t.id AND b.status != 'done'
              )
            ORDER BY t.priority ASC, t.created_at ASC, t.id ASC
            LIMIT ?
            """,
            (max(1, limit),),
        ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def list_tasks(
        self, status: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        if status and status not in VALID_STATUSES:
            raise HandshkError(f"Invalid status: {status}")
        if status:
            rows = self._conn.execute(
                """
                SELECT * FROM tasks WHERE status = ?
                ORDER BY priority ASC, updated_at DESC
                LIMIT ?
                """,
                (status, max(1, limit)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM tasks
                ORDER BY CASE status
                    WHEN 'in_progress' THEN 0
                    WHEN 'open' THEN 1
                    WHEN 'blocked' THEN 2
                    ELSE 3
                END, priority ASC, updated_at DESC
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def claim_task(self, task_id: str, agent: str) -> dict[str, Any]:
        agent = agent.strip()
        if not agent:
            raise HandshkError("Agent name cannot be empty.")
        with self._conn:
            task = self.get_task(task_id)
            if task["status"] == "done":
                raise HandshkError(f"Task {task_id} is already done.")
            if task["status"] == "in_progress" and task["owner"] != agent:
                raise HandshkError(
                    f"Task {task_id} is already claimed by {task['owner']}."
                )
            if task["open_blockers"]:
                joined = ", ".join(task["open_blockers"])
                raise HandshkError(f"Task {task_id} is blocked by: {joined}")
            now = _now()
            self._conn.execute(
                """
                UPDATE tasks
                SET status = 'in_progress', owner = ?, updated_at = ?
                WHERE id = ?
                """,
                (agent, now, task_id),
            )
        return self.get_task(task_id)

    def close_task(
        self,
        task_id: str,
        summary: str,
        files: list[str] | None = None,
        commit_ref: str = "",
    ) -> dict[str, Any]:
        summary = summary.strip()
        if not summary:
            raise HandshkError("Closing summary is required to preserve compact memory.")
        clean_files = ",".join(f.strip() for f in (files or []) if f.strip())
        now = _now()
        with self._conn:
            self.get_task(task_id)
            self._conn.execute(
                """
                UPDATE tasks
                SET status = 'done', summary = ?, files = ?, commit_ref = ?, updated_at = ?
                WHERE id = ?
                """,
                (summary, clean_files, commit_ref.strip(), now, task_id),
            )
            unblocked = [
                r["id"]
                for r in self._conn.execute(
                    """
                    SELECT t.id
                    FROM tasks t
                    JOIN deps d ON d.task_id = t.id
                    WHERE d.blocker_id = ?
                      AND t.status = 'open'
                      AND NOT EXISTS (
                          SELECT 1 FROM deps d2
                          JOIN tasks b ON b.id = d2.blocker_id
                          WHERE d2.task_id = t.id AND b.status != 'done'
                      )
                    ORDER BY t.priority ASC, t.id ASC
                    """,
                    (task_id,),
                ).fetchall()
            ]
        result = self.get_task(task_id)
        result["unblocked"] = unblocked
        return result

    def send_message(
        self,
        sender: str,
        recipient: str,
        body: str,
        kind: str = "handoff",
        task_id: str | None = None,
    ) -> dict[str, Any]:
        sender = sender.strip()
        recipient = recipient.strip()
        body = body.strip()
        if not sender or not recipient:
            raise HandshkError("Both sender and recipient are required.")
        if not body:
            raise HandshkError("Message body cannot be empty.")
        if kind not in VALID_MSG_KINDS:
            raise HandshkError(f"Invalid kind: {kind}. Use one of {VALID_MSG_KINDS}.")
        now = _now()
        with self._conn:
            if task_id:
                self.get_task(task_id)
            cur = self._conn.execute(
                """
                INSERT INTO messages (task_id, sender, recipient, kind, body, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (task_id, sender, recipient, kind, body, now),
            )
            msg_id = cur.lastrowid
        row = self._conn.execute(
            "SELECT * FROM messages WHERE id = ?", (msg_id,)
        ).fetchone()
        return dict(row)

    def reply_message(
        self,
        msg_id: int,
        sender: str,
        body: str,
        kind: str = "note",
    ) -> dict[str, Any]:
        """Reply to an existing message, routing back to its sender and task."""
        orig = self._conn.execute(
            "SELECT * FROM messages WHERE id = ?", (msg_id,)
        ).fetchone()
        if not orig:
            raise HandshkError(f"Message not found: #{msg_id}")
        return self.send_message(
            sender=sender,
            recipient=orig["sender"],
            body=body,
            kind=kind,
            task_id=orig["task_id"],
        )

    def inbox(
        self,
        recipient: str | None = None,
        include_read: bool = False,
        ack: bool = False,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if recipient:
            clauses.append("recipient = ?")
            params.append(recipient.strip())
        if not include_read:
            clauses.append("read_at IS NULL")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, limit))
        rows = self._conn.execute(
            f"""
            SELECT * FROM messages
            {where}
            ORDER BY id ASC
            LIMIT ?
            """,
            params,
        ).fetchall()
        msgs = [dict(r) for r in rows]
        if ack and msgs:
            now = _now()
            ids = [m["id"] for m in msgs if m["read_at"] is None]
            if ids:
                placeholders = ",".join("?" for _ in ids)
                with self._conn:
                    self._conn.execute(
                        f"UPDATE messages SET read_at = ? WHERE id IN ({placeholders})",
                        [now, *ids],
                    )
                for m in msgs:
                    if m["id"] in ids:
                        m["read_at"] = now
        return msgs

    def counts(self) -> dict[str, int]:
        def scalar(sql: str) -> int:
            return int(self._conn.execute(sql).fetchone()[0])

        return {
            "open": scalar("SELECT COUNT(*) FROM tasks WHERE status = 'open'"),
            "ready": scalar(
                """
                SELECT COUNT(*) FROM tasks t
                WHERE t.status = 'open'
                  AND NOT EXISTS (
                      SELECT 1 FROM deps d JOIN tasks b ON b.id = d.blocker_id
                      WHERE d.task_id = t.id AND b.status != 'done'
                  )
                """
            ),
            "in_progress": scalar(
                "SELECT COUNT(*) FROM tasks WHERE status = 'in_progress'"
            ),
            "done": scalar("SELECT COUNT(*) FROM tasks WHERE status = 'done'"),
            "unread": scalar("SELECT COUNT(*) FROM messages WHERE read_at IS NULL"),
        }

    def prime(self, agent: str | None = None, limit: int = 3) -> dict[str, Any]:
        """Return compact project briefing designed for minimal token cost."""
        active = self.list_tasks(status="in_progress", limit=limit)
        ready = self.ready_tasks(limit=limit)
        recent_done = self.recent_done(limit=limit)
        unread = self.inbox(recipient=agent, include_read=False, ack=False, limit=limit)
        return {
            "counts": self.counts(),
            "active": active,
            "ready": ready,
            "unread": unread,
            "recent_done": recent_done,
        }
