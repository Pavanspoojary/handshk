"""SQLite-backed task graph and handoff mailbox for HANDSHK."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .git_ctx import branch_name, changes_since, commit_exists, head_short, worktree_repo

DB_DIR = ".handshk"
DB_NAME = "state.db"
VALID_STATUSES = ("open", "in_progress", "blocked", "done")
VALID_MSG_KINDS = ("handoff", "question", "review", "note")
VALID_REVIEW_OUTCOMES = ("approved", "changes_requested")
DEFAULT_STALE_HOURS = 24.0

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
CREATE INDEX IF NOT EXISTS idx_tasks_status_updated ON tasks(status, updated_at);
CREATE INDEX IF NOT EXISTS idx_messages_recipient ON messages(recipient, read_at);
CREATE INDEX IF NOT EXISTS idx_messages_task ON messages(task_id);

CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    requester TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'changes_requested')),
    note TEXT NOT NULL DEFAULT '',
    message_id INTEGER,
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
    FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_reviews_reviewer_status ON reviews(reviewer, status);
CREATE INDEX IF NOT EXISTS idx_reviews_task ON reviews(task_id);

CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    title TEXT NOT NULL,
    rationale TEXT NOT NULL,
    files TEXT NOT NULL DEFAULT '',
    commit_ref TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_decisions_task ON decisions(task_id);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS tasks_fts USING fts5(
    id UNINDEXED,
    title,
    spec,
    summary,
    files,
    tokenize='unicode61'
);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    msg_id UNINDEXED,
    task_id UNINDEXED,
    sender,
    recipient,
    kind,
    body,
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS tasks_ai AFTER INSERT ON tasks BEGIN
    INSERT INTO tasks_fts (id, title, spec, summary, files)
    VALUES (new.id, new.title, new.spec, new.summary, new.files);
END;

CREATE TRIGGER IF NOT EXISTS tasks_ad AFTER DELETE ON tasks BEGIN
    DELETE FROM tasks_fts WHERE id = old.id;
END;

CREATE TRIGGER IF NOT EXISTS tasks_au AFTER UPDATE ON tasks BEGIN
    DELETE FROM tasks_fts WHERE id = old.id;
    INSERT INTO tasks_fts (id, title, spec, summary, files)
    VALUES (new.id, new.title, new.spec, new.summary, new.files);
END;

CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts (msg_id, task_id, sender, recipient, kind, body)
    VALUES (new.id, COALESCE(new.task_id, ''), new.sender, new.recipient, new.kind, new.body);
END;

CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    DELETE FROM messages_fts WHERE msg_id = old.id;
END;

CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
    DELETE FROM messages_fts WHERE msg_id = old.id;
    INSERT INTO messages_fts (msg_id, task_id, sender, recipient, kind, body)
    VALUES (new.id, COALESCE(new.task_id, ''), new.sender, new.recipient, new.kind, new.body);
END;
"""


def _fts_query(raw: str) -> str:
    """Convert free-text query into safe quoted FTS5 prefix tokens."""
    tokens = re.findall(r"[A-Za-z0-9_]+", raw)
    return " AND ".join(f'"{t}"*' for t in tokens)


def _escape_like(raw: str) -> str:
    """Escape SQLite LIKE wildcards using backslash as the escape character."""
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class HandshkError(RuntimeError):
    """Domain error raised for invalid state transitions or missing items."""


def _planned_files(files: list[str] | None) -> str:
    paths = []
    for raw in files or []:
        path = Path(raw.strip())
        if path.is_absolute() or ".." in path.parts or not path.parts or "," in raw:
            raise HandshkError("Specify repository-relative file paths without commas or '..'.")
        paths.append(path.as_posix())
    return ",".join(dict.fromkeys(paths))


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def find_root(start: Path | None = None) -> Path | None:
    """Walk upward from start to find an initialized .handshk directory."""
    cur = (start or Path.cwd()).resolve()
    for candidate in (cur, *cur.parents):
        if db_path(candidate).is_file() or db_path(candidate).is_symlink():
            return candidate
    return None


def db_path(root: Path) -> Path:
    return root / DB_DIR / DB_NAME


class Store:
    """Single-file SQLite state store safe for concurrent local agents."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.path = db_path(self.root).resolve()
        if not self.path.is_file():
            raise HandshkError(f"Not initialized in {self.root}. Run: handshk init")
        self._conn = sqlite3.connect(self.path, timeout=10.0, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 10000")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS claim_context (
                task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
                branch TEXT NOT NULL, start_commit TEXT NOT NULL
            )
        """)
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                requester TEXT NOT NULL,
                reviewer TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'changes_requested')),
                note TEXT NOT NULL DEFAULT '',
                message_id INTEGER,
                created_at TEXT NOT NULL,
                resolved_at TEXT,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
                FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE SET NULL
            )
        """)
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_reviews_reviewer_status ON reviews(reviewer, status)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_reviews_task ON reviews(task_id)"
        )
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT,
                title TEXT NOT NULL,
                rationale TEXT NOT NULL,
                files TEXT NOT NULL DEFAULT '',
                commit_ref TEXT NOT NULL DEFAULT '',
                author TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL
            )
        """)
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_decisions_task ON decisions(task_id)"
        )
        # Referenced tasks must remain valid foreign-key targets after archival.
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS archived_refs (
                task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE
            );
            CREATE VIEW IF NOT EXISTS live_tasks AS
                SELECT * FROM tasks WHERE id NOT IN (SELECT task_id FROM archived_refs);
        """)
        self._ensure_indexes_and_fts()

    @contextmanager
    def _write_tx(self) -> Iterator[None]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK")
            raise
        else:
            if self._conn.in_transaction:
                self._conn.execute("COMMIT")

    def _ensure_indexes_and_fts(self) -> None:
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_tasks_status_updated ON tasks(status, updated_at)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_task ON messages(task_id)"
        )
        self._fts_enabled = False
        try:
            self._conn.executescript(FTS_SCHEMA)
            self._fts_enabled = True
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if "no such module" in msg or "fts5" in msg:
                return
            raise
        # Backfill existing rows once if FTS index is out of sync (e.g. upgraded DB).
        t_count = self._conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        ft_count = self._conn.execute("SELECT COUNT(*) FROM tasks_fts").fetchone()[0]
        if t_count != ft_count:
            with self._write_tx():
                self._conn.execute("DELETE FROM tasks_fts")
                self._conn.execute(
                    "INSERT INTO tasks_fts (id, title, spec, summary, files) "
                    "SELECT id, title, spec, summary, files FROM tasks"
                )
        m_count = self._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        fm_count = self._conn.execute("SELECT COUNT(*) FROM messages_fts").fetchone()[0]
        if m_count != fm_count:
            with self._write_tx():
                self._conn.execute("DELETE FROM messages_fts")
                self._conn.execute(
                    "INSERT INTO messages_fts (msg_id, task_id, sender, recipient, kind, body) "
                    "SELECT id, COALESCE(task_id, ''), sender, recipient, kind, body FROM messages"
                )

    @classmethod
    def init(cls, root: Path | None = None, *, share_from: Path | None = None) -> tuple["Store", bool]:
        """Initialize .handshk/state.db in root. Returns (store, created)."""
        target = (root or Path.cwd()).resolve()
        path = db_path(target)
        if share_from is not None:
            source = share_from.resolve()
            repo = worktree_repo(target)
            if not repo or repo != worktree_repo(source) or source == target:
                raise HandshkError("Choose another worktree root of the same Git repository.")
            with cls(source) as board:
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.symlink_to(board.path)
                except FileExistsError as exc:
                    raise HandshkError(f"Refusing to replace existing board: {path}") from exc
                except OSError as exc:
                    raise HandshkError(f"Cannot link shared board: {exc}") from exc
            return cls(target), False
        if path.is_symlink():
            return cls(target), False
        created = not path.is_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=10.0, isolation_level=None)
        try:
            conn.execute("PRAGMA busy_timeout = 10000")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('next_id', '1')"
            )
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

    def _rows_to_tasks(self, rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
        if not rows:
            return []
        if len(rows) > 500:
            return [task for i in range(0, len(rows), 500)
                    for task in self._rows_to_tasks(rows[i:i+500])]
        ids = [r["id"] for r in rows]
        ph = ",".join("?" for _ in ids)
        all_blockers: dict[str, list[str]] = {tid: [] for tid in ids}
        for r in self._conn.execute(
            f"SELECT task_id, blocker_id FROM deps WHERE task_id IN ({ph}) ORDER BY blocker_id",
            ids,
        ).fetchall():
            all_blockers[r["task_id"]].append(r["blocker_id"])
        open_blockers: dict[str, list[str]] = {tid: [] for tid in ids}
        for r in self._conn.execute(
            f"""
            SELECT d.task_id, d.blocker_id
            FROM deps d
            JOIN tasks t ON t.id = d.blocker_id
            WHERE d.task_id IN ({ph}) AND t.status != 'done'
            ORDER BY d.blocker_id
            """,
            ids,
        ).fetchall():
            open_blockers[r["task_id"]].append(r["blocker_id"])
        contexts = {
            r["task_id"]: {"branch": r["branch"], "start_commit": r["start_commit"]}
            for r in self._conn.execute(
                f"SELECT * FROM claim_context WHERE task_id IN ({ph})", ids
            )
        }
        return [
            {
                **contexts.get(row["id"], {}),
                "id": row["id"],
                "title": row["title"],
                "spec": row["spec"],
                "status": row["status"],
                "owner": row["owner"],
                "priority": row["priority"],
                "summary": row["summary"],
                "files": [f for f in row["files"].split(",") if f],
                "commit_ref": row["commit_ref"],
                "blocked_by": all_blockers[row["id"]],
                "open_blockers": open_blockers[row["id"]],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

    def _row_to_task(self, row: sqlite3.Row) -> dict[str, Any]:
        return self._rows_to_tasks([row])[0]

    def data_version(self) -> int:
        """Return SQLite PRAGMA data_version to detect external commits cheaply."""
        row = self._conn.execute("PRAGMA data_version").fetchone()
        return int(row[0]) if row else 0

    def get_task(self, task_id: str) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM live_tasks WHERE id = ?", (task_id,)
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
        with self._write_tx():
            task = self.get_task(task_id)
            if task["status"] == "done":
                raise HandshkError(f"Task {task_id} is already done.")
            if task["status"] == "in_progress":
                raise HandshkError(
                    f"Task {task_id} is in_progress (release it before adding blockers)."
                )
            self.get_task(blocker_id)
            if task_id == blocker_id or self._has_path(blocker_id, task_id):
                raise HandshkError(f"Dependency cycle detected: {task_id} -> {blocker_id}")
            self._conn.execute(
                "INSERT OR IGNORE INTO deps (task_id, blocker_id) VALUES (?, ?)",
                (task_id, blocker_id),
            )
            return self.get_task(task_id)

    def release_task(self, task_id: str, agent: str | None = None) -> dict[str, Any]:
        """Release a claimed task back to open state."""
        clean_agent = agent.strip() if agent else None
        with self._write_tx():
            task = self.get_task(task_id)
            if task["status"] == "done":
                raise HandshkError(f"Task {task_id} is already done.")
            if clean_agent and task["owner"] and task["owner"] != clean_agent:
                raise HandshkError(
                    f"Task {task_id} is claimed by {task['owner']}, not {clean_agent}."
                )
            sql = "UPDATE tasks SET status = 'open', owner = NULL, updated_at = ? WHERE id = ? AND status != 'done'"
            params: list[Any] = [_now(), task_id]
            if clean_agent:
                sql += " AND (owner IS NULL OR owner = ?)"
                params.append(clean_agent)
            cur = self._conn.execute(sql, params)
            if cur.rowcount != 1:
                raise HandshkError(f"Task {task_id} could not be released.")
            self._conn.execute("DELETE FROM claim_context WHERE task_id = ?", (task_id,))
            return self.get_task(task_id)

    def recent_done(self, limit: int = 10, offset: int = 0) -> list[dict[str, Any]]:
        """Return recently closed tasks (compressed memory ledger)."""
        rows = self._conn.execute(
            """
            SELECT * FROM live_tasks WHERE status = 'done'
            ORDER BY updated_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            (max(1, limit), max(0, offset)),
        ).fetchall()
        return self._rows_to_tasks(rows)

    def search_done(self, query: str) -> list[dict[str, Any]]:
        """Search complete history independently of the current board window."""
        needle = query.strip().casefold()
        rows = self._conn.execute("""
            SELECT * FROM live_tasks WHERE status='done' ORDER BY updated_at DESC, id DESC
        """)
        matches = [r for r in rows if any(needle in r[k].casefold()
                                         for k in ("id", "title", "commit_ref"))]
        live = self._rows_to_tasks(matches)
        archived, _, _ = self._search_archive(needle, None, {t["id"] for t in live}, set(), done_only=True)
        return sorted(live + archived, key=lambda t: str(t.get("updated_at", "")), reverse=True)

    def integrity_check(self) -> str:
        row = self._conn.execute("PRAGMA integrity_check").fetchone()
        return str(row[0]) if row else "unknown"

    @property
    def search_backend(self) -> str:
        """Return the active default search backend ('fts5' or 'like')."""
        return "fts5" if self._fts_enabled else "like"

    def add_decision(
        self,
        title: str,
        rationale: str,
        task_id: str | None = None,
        files: list[str] | None = None,
        commit_ref: str = "",
        author: str = "",
    ) -> dict[str, Any]:
        """Record an architectural or technical decision with rationale."""
        clean_title = title.strip()
        clean_rationale = rationale.strip()
        if not clean_title:
            raise HandshkError("Decision title cannot be empty.")
        if not clean_rationale:
            raise HandshkError("Decision rationale is required.")
        clean_files = ",".join(f.strip() for f in (files or []) if f.strip())
        now = _now()
        with self._write_tx():
            if task_id:
                self.get_task(task_id)
            cur = self._conn.execute(
                """
                INSERT INTO decisions (task_id, title, rationale, files, commit_ref, author, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    clean_title,
                    clean_rationale,
                    clean_files,
                    commit_ref.strip(),
                    author.strip(),
                    now,
                ),
            )
            row = self._conn.execute(
                "SELECT * FROM decisions WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            return self._row_to_decision(row)

    def _row_to_decision(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "title": row["title"],
            "rationale": row["rationale"],
            "files": [f for f in row["files"].split(",") if f],
            "commit_ref": row["commit_ref"],
            "author": row["author"],
            "created_at": row["created_at"],
        }

    def list_decisions(
        self,
        limit: int = 10,
        task_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """List recorded decisions newest-first."""
        params: list[Any] = []
        where = ""
        if task_id:
            where = "WHERE task_id = ?"
            params.append(task_id)
        params.append(max(1, limit))
        rows = self._conn.execute(
            f"SELECT * FROM decisions {where} ORDER BY id DESC LIMIT ?",
            params,
        ).fetchall()
        return [self._row_to_decision(r) for r in rows]

    def _search_archive(
        self,
        query: str,
        limit: int | None,
        seen_tasks: set[str],
        seen_messages: set[Any],
        *, done_only: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
        """Search .handshk/archive.jsonl safely with deduplication and malformed-line tolerance."""
        archive_path = self.path.parent / "archive.jsonl"
        if not archive_path.is_file():
            return [], [], 0
        q = query.casefold()
        tasks: list[dict[str, Any]] = []
        messages: list[dict[str, Any]] = []
        skipped = 0
        local_seen_tasks = set(seen_tasks)
        local_seen_msgs = set(seen_messages)
        try:
            content = archive_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return [], [], 0
        for raw in content.splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                skipped += 1
                continue
            if not isinstance(obj, dict):
                skipped += 1
                continue
            rec_type = obj.get("type")
            data = obj.get("data")
            if rec_type not in ("task", "message") or not isinstance(data, dict):
                skipped += 1
                continue
            rec_id = data.get("id")
            if not isinstance(rec_id, (int, str)):
                skipped += 1
                continue
            if rec_type == "task":
                tid = str(rec_id)
                if tid in local_seen_tasks:
                    continue
                if done_only:
                    if data.get("status") != "done" or not isinstance(data.get("title"), str):
                        continue
                    if not any(q in str(data.get(k, "")).casefold() for k in ("id", "title", "commit_ref")):
                        continue
                    tasks.append({"priority": 2, **data, "id": tid, "source": "archive"})
                    local_seen_tasks.add(tid)
                    continue
                files_val = data.get("files") or []
                files_text = " ".join(files_val) if isinstance(files_val, list) else str(files_val)
                haystack = " ".join(
                    str(data.get(k, "")) for k in ("title", "spec", "summary")
                ) + " " + files_text
                if q in haystack.casefold():
                    local_seen_tasks.add(tid)
                    item = dict(data)
                    item["source"] = "archive"
                    tasks.append(item)
            elif rec_type == "message" and not done_only:
                if rec_id in local_seen_msgs:
                    continue
                haystack = " ".join(
                    str(data.get(k, "")) for k in ("body", "sender", "recipient")
                )
                if q in haystack.casefold():
                    local_seen_msgs.add(rec_id)
                    item = dict(data)
                    item["source"] = "archive"
                    messages.append(item)
        return tasks[:limit], messages[:limit], skipped

    def search(
        self,
        query: str,
        limit: int = 5,
        include_archive: bool = False,
    ) -> dict[str, Any]:
        """Search live tasks, messages, decisions, and archived JSONL with source labels and dedup."""
        query = query.strip()
        if not query:
            raise HandshkError("Search query cannot be empty.")
        cap = max(1, limit)
        fts_expr = _fts_query(query)
        tasks: list[dict[str, Any]] = []
        messages: list[dict[str, Any]] = []

        if self._fts_enabled and fts_expr:
            engine = "fts5"
            t_rows = self._conn.execute(
                """
                SELECT t.*
                FROM tasks_fts f
                JOIN live_tasks t ON t.id = f.id
                WHERE tasks_fts MATCH ?
                ORDER BY bm25(tasks_fts) ASC
                LIMIT ?
                """,
                (fts_expr, cap),
            ).fetchall()
            tasks = [{**t, "source": "live"} for t in self._rows_to_tasks(t_rows)]

            m_rows = self._conn.execute(
                """
                SELECT m.*
                FROM messages_fts f
                JOIN messages m ON m.id = CAST(f.msg_id AS INTEGER)
                WHERE messages_fts MATCH ?
                ORDER BY bm25(messages_fts) ASC
                LIMIT ?
                """,
                (fts_expr, cap),
            ).fetchall()
            messages = [{**dict(r), "source": "live"} for r in m_rows]
        else:
            engine = "like"
            like = f"%{_escape_like(query)}%"
            t_rows = self._conn.execute(
                """
                SELECT * FROM live_tasks
                WHERE title LIKE ? ESCAPE '\\'
                   OR spec LIKE ? ESCAPE '\\'
                   OR summary LIKE ? ESCAPE '\\'
                   OR files LIKE ? ESCAPE '\\'
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (like, like, like, like, cap),
            ).fetchall()
            tasks = [{**t, "source": "live"} for t in self._rows_to_tasks(t_rows)]

            m_rows = self._conn.execute(
                """
                SELECT * FROM messages
                WHERE body LIKE ? ESCAPE '\\'
                   OR sender LIKE ? ESCAPE '\\'
                   OR recipient LIKE ? ESCAPE '\\'
                ORDER BY id DESC
                LIMIT ?
                """,
                (like, like, like, cap),
            ).fetchall()
            messages = [{**dict(r), "source": "live"} for r in m_rows]

        like = f"%{_escape_like(query)}%"
        d_rows = self._conn.execute(
            """
            SELECT * FROM decisions
            WHERE title LIKE ? ESCAPE '\\'
               OR rationale LIKE ? ESCAPE '\\'
               OR files LIKE ? ESCAPE '\\'
            ORDER BY id DESC
            LIMIT ?
            """,
            (like, like, like, cap),
        ).fetchall()
        decisions = [{**self._row_to_decision(r), "source": "live"} for r in d_rows]

        archive_skipped = 0
        if include_archive:
            rem_t = max(0, cap - len(tasks))
            rem_m = max(0, cap - len(messages))
            a_tasks, a_msgs, archive_skipped = self._search_archive(
                query,
                limit=cap,
                seen_tasks={t["id"] for t in tasks},
                seen_messages={m["id"] for m in messages},
            )
            if rem_t:
                tasks.extend(a_tasks[:rem_t])
            if rem_m:
                messages.extend(a_msgs[:rem_m])

        return {
            "tasks": tasks[:cap],
            "messages": messages[:cap],
            "decisions": decisions[:cap],
            "engine": engine,
            "archive_skipped": archive_skipped,
        }

    def _read_existing_archive(self, archive_path: Path) -> tuple[list[str], set[tuple[str, Any]]]:
        """Load complete valid JSONL records from archive_path for idempotent retry."""
        if not archive_path.is_file():
            return [], set()
        valid_lines: list[str] = []
        seen: set[tuple[str, Any]] = set()
        for raw in archive_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise HandshkError("Invalid archive JSON. Existing archive left untouched.") from exc
            rec_type = obj.get("type") if isinstance(obj, dict) else None
            rec_data = obj.get("data") if isinstance(obj, dict) else None
            rec_id = rec_data.get("id") if isinstance(rec_data, dict) else None
            if rec_type in ("task", "message") and isinstance(rec_id, (str, int)):
                key = (rec_type, rec_id)
                if key in seen:
                    continue
                seen.add(key)
                valid_lines.append(json.dumps(obj))
            else:
                raise HandshkError("Unknown archive record. Existing archive left untouched.")
        return valid_lines, seen

    def _write_archive_atomic(
        self,
        archive_path: Path,
        records: list[dict[str, Any]],
    ) -> None:
        """Atomically persist existing + new unique JSONL records via temp file + fsync + replace."""
        existing_lines, seen = self._read_existing_archive(archive_path)
        new_lines: list[str] = []
        for rec in records:
            key = (rec["type"], rec["data"]["id"])
            if key in seen:
                continue
            seen.add(key)
            new_lines.append(json.dumps(rec))

        all_lines = [*existing_lines, *new_lines]
        fd, tmp_name = tempfile.mkstemp(
            prefix=".archive-", suffix=".tmp", dir=str(archive_path.parent)
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                for line in all_lines:
                    fh.write(line + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, archive_path)
            if hasattr(os, "O_DIRECTORY"):
                try:
                    dir_fd = os.open(archive_path.parent, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
                except OSError:
                    pass
        except BaseException:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def archive_settings(self) -> tuple[bool, int]:
        settings = dict(self._conn.execute("SELECT key, value FROM meta WHERE key LIKE 'archive_%'"))
        return settings.get("archive_mode") == "auto", int(settings.get("archive_days", "30"))

    def set_archive_settings(self, auto: bool, days: int) -> None:
        if not 1 <= days <= 36500:
            raise HandshkError("Choose an archive age between 1 and 36500 days.")
        with self._write_tx():
            self._conn.executemany("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)", [
                ("archive_mode", "auto" if auto else "manual"), ("archive_days", str(days))
            ])

    def auto_archive(self) -> int:
        if not self.archive_settings()[0]:
            return 0
        # Check and record the run under the same lock across all linked worktrees.
        with self._write_tx():
            auto, days = self.archive_settings()
            last = self._conn.execute("SELECT value FROM meta WHERE key='archive_last'").fetchone()
            now = dt.datetime.now(dt.timezone.utc)
            if not auto or (last and now - dt.datetime.fromisoformat(last[0]) < dt.timedelta(days=1)):
                return 0
            count, _ = self._archive_rows((now - dt.timedelta(days=days)).isoformat(),
                                          dry_run=False, tasks_only=True)
            self._conn.execute("INSERT OR REPLACE INTO meta VALUES ('archive_last', ?)", (now.isoformat(),))
            return count

    def _archive_rows(self, cutoff: str, dry_run: bool, tasks_only: bool) -> tuple[int, int]:
        rows = self._conn.execute("""
            SELECT t.* FROM live_tasks t
            WHERE t.status='done' AND t.updated_at <= ?
              AND NOT EXISTS (SELECT 1 FROM messages WHERE task_id=t.id AND read_at IS NULL)
              AND NOT EXISTS (SELECT 1 FROM reviews WHERE task_id=t.id AND status='pending')
            ORDER BY t.updated_at, t.id
        """, (cutoff,)).fetchall()
        messages = [] if tasks_only else self._conn.execute("""
            SELECT * FROM messages WHERE read_at <= ? ORDER BY id
        """, (cutoff,)).fetchall()
        if dry_run or not (rows or messages):
            return len(rows), len(messages)
        records = [{"type": "task", "data": t} for t in self._rows_to_tasks(rows)]
        records.extend({"type": "message", "data": dict(m)} for m in messages)
        self._write_archive_atomic(self.path.parent / "archive.jsonl", records)
        self._conn.executemany("DELETE FROM messages WHERE id=?", [(m["id"],) for m in messages])
        ids = [(r["id"],) for r in rows]
        self._conn.executemany("INSERT INTO archived_refs VALUES (?)", ids)
        # Only compact rows that can be removed without unlinking live history.
        self._conn.executemany("""
            DELETE FROM tasks WHERE id=?
              AND NOT EXISTS (SELECT 1 FROM messages WHERE task_id=tasks.id)
              AND NOT EXISTS (SELECT 1 FROM reviews WHERE task_id=tasks.id)
              AND NOT EXISTS (SELECT 1 FROM decisions WHERE task_id=tasks.id)
              AND NOT EXISTS (SELECT 1 FROM deps WHERE task_id=tasks.id OR blocker_id=tasks.id)
        """, ids)
        return len(rows), len(messages)

    def archive(self, older_than_days: int = 30, dry_run: bool = False,
                *, tasks_only: bool = False) -> dict[str, Any]:
        if older_than_days < 0:
            raise HandshkError("older_than_days must be >= 0.")
        cutoff_dt = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=older_than_days)
        cutoff = cutoff_dt.replace(microsecond=0).isoformat()
        archive_path = self.path.parent / "archive.jsonl"
        size_before = self.path.stat().st_size
        with self._write_tx():
            old_tasks, old_msgs = self._archive_rows(cutoff, dry_run, tasks_only)
        if not dry_run and not tasks_only and (old_tasks or old_msgs):
            self._conn.execute("VACUUM")
        size_after = self.path.stat().st_size if self.path.is_file() else 0

        return {
            "dry_run": dry_run,
            "older_than_days": older_than_days,
            "cutoff": cutoff,
            "archived_tasks": old_tasks,
            "archived_messages": old_msgs,
            "archive_path": str(archive_path) if (old_tasks or old_msgs) and not dry_run else None,
            "bytes_before": size_before,
            "bytes_after": size_after,
            "bytes_saved": max(0, size_before - size_after),
        }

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
        files: list[str] | None = None,
    ) -> dict[str, Any]:
        title = title.strip()
        if not title:
            raise HandshkError("Task title cannot be empty.")
        if priority not in (1, 2, 3):
            raise HandshkError("Priority must be 1 (high), 2 (normal), or 3 (low).")

        blockers = [b.strip() for b in (blocked_by or []) if b.strip()]
        now = _now()
        with self._write_tx():
            for b in blockers:
                exists = self._conn.execute(
                    "SELECT 1 FROM live_tasks WHERE id = ?", (b,)
                ).fetchone()
                if not exists:
                    raise HandshkError(f"Blocker task not found: {b}")
            task_id = self._next_task_id()
            self._conn.execute(
                """
                INSERT INTO tasks (id, title, spec, status, priority, files, created_at, updated_at)
                VALUES (?, ?, ?, 'open', ?, ?, ?, ?)
                """,
                (task_id, title, spec.strip(), priority, _planned_files(files), now, now),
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
        return self._rows_to_tasks(rows)

    def list_tasks(
        self, status: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        if status and status not in VALID_STATUSES:
            raise HandshkError(f"Invalid status: {status}")
        if status == "blocked":
            rows = self._conn.execute(
                """
                SELECT t.*
                FROM tasks t
                WHERE t.status = 'blocked'
                   OR (
                       t.status = 'open'
                       AND EXISTS (
                           SELECT 1
                           FROM deps d
                           JOIN tasks b ON b.id = d.blocker_id
                           WHERE d.task_id = t.id AND b.status != 'done'
                       )
                   )
                ORDER BY t.priority ASC, t.updated_at DESC
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()
        elif status:
            rows = self._conn.execute(
                """
                SELECT * FROM live_tasks WHERE status = ?
                ORDER BY priority ASC, updated_at DESC
                LIMIT ?
                """,
                (status, max(1, limit)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM live_tasks
                ORDER BY CASE status
                    WHEN 'in_progress' THEN 0
                    WHEN 'open' THEN 1
                    WHEN 'blocked' THEN 2
                    ELSE 3
                END, CASE WHEN status != 'done' THEN priority END, updated_at DESC, id DESC
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()
        return self._rows_to_tasks(rows)

    def claim_task(self, task_id: str, agent: str, files: list[str] | None = None) -> dict[str, Any]:
        agent = agent.strip()
        if not agent:
            raise HandshkError("Agent name cannot be empty.")
        branch, start_commit = branch_name(self.root), head_short(self.root)
        with self._write_tx():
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
            cur = self._conn.execute(
                """
                UPDATE tasks
                SET status = 'in_progress', owner = ?, updated_at = ?, files = COALESCE(?, files)
                WHERE id = ?
                  AND status IN ('open', 'in_progress')
                  AND (owner IS NULL OR owner = ?)
                """,
                (agent, now, _planned_files(files) if files is not None else None, task_id, agent),
            )
            if cur.rowcount != 1:
                raise HandshkError(f"Task {task_id} could not be claimed by {agent}.")
            self._conn.execute(
                "INSERT OR IGNORE INTO claim_context VALUES (?, ?, ?)",
                (task_id, branch, start_commit),
            )
            claimed = self.get_task(task_id)
            if claimed["files"]:
                claimed["overlaps"] = []
                for other in self._conn.execute(
                    "SELECT id, owner, files FROM tasks WHERE status='in_progress' AND id != ?",
                    (task_id,),
                ):
                    shared = sorted(set(claimed["files"]).intersection(other["files"].split(",")))
                    if shared:
                        claimed["overlaps"].append(
                            {"id": other["id"], "owner": other["owner"], "files": shared}
                        )
            return claimed

    def close_task(
        self,
        task_id: str,
        summary: str,
        files: list[str] | None = None,
        commit_ref: str = "",
        agent: str | None = None,
        review_by: str | None = None,
    ) -> dict[str, Any]:
        summary = summary.strip()
        if not summary:
            raise HandshkError("Closing summary is required to preserve compact memory.")
        clean_agent = agent.strip() if agent else None
        clean_reviewer = review_by.strip() if review_by else None
        clean_files = ",".join(f.strip() for f in (files or []) if f.strip())
        now = _now()
        with self._write_tx():
            task = self.get_task(task_id)
            if task["status"] == "done":
                raise HandshkError(f"Task {task_id} is already done.")
            if clean_agent and task["status"] == "in_progress" and task["owner"] and task["owner"] != clean_agent:
                raise HandshkError(
                    f"Task {task_id} is claimed by {task['owner']}, not {clean_agent}."
                )
            if task["open_blockers"]:
                joined = ", ".join(task["open_blockers"])
                raise HandshkError(f"Task {task_id} is blocked by: {joined}")
            sql = """
                UPDATE tasks
                SET status = 'done', summary = ?, files = ?, commit_ref = ?, updated_at = ?
                WHERE id = ? AND status != 'done'
                """
            params: list[Any] = [summary, clean_files, commit_ref.strip(), now, task_id]
            if clean_agent:
                sql += " AND (owner IS NULL OR owner = ?)"
                params.append(clean_agent)
            cur = self._conn.execute(sql, params)
            if cur.rowcount != 1:
                raise HandshkError(f"Task {task_id} could not be closed.")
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
            if clean_reviewer:
                requester = clean_agent or task["owner"] or "agent"
                rev = self._create_review_row(
                    task_id=task_id,
                    requester=requester,
                    reviewer=clean_reviewer,
                    note=f"Closed {task_id}: {summary}",
                )
                result["review"] = rev
            return result

    def _create_review_row(
        self,
        task_id: str,
        requester: str,
        reviewer: str,
        note: str,
    ) -> dict[str, Any]:
        """Insert a pending review and matching review message inside an active tx."""
        now = _now()
        body = note.strip() or f"Review requested for {task_id}"
        cur_m = self._conn.execute(
            """
            INSERT INTO messages (task_id, sender, recipient, kind, body, created_at)
            VALUES (?, ?, ?, 'review', ?, ?)
            """,
            (task_id, requester, reviewer, body, now),
        )
        msg_id = cur_m.lastrowid
        cur_r = self._conn.execute(
            """
            INSERT INTO reviews (task_id, requester, reviewer, status, note, message_id, created_at)
            VALUES (?, ?, ?, 'pending', ?, ?, ?)
            """,
            (task_id, requester, reviewer, body, msg_id, now),
        )
        row = self._conn.execute(
            """
            SELECT r.*, t.title AS task_title, t.status AS task_status
            FROM reviews r JOIN tasks t ON t.id = r.task_id
            WHERE r.id = ?
            """,
            (cur_r.lastrowid,),
        ).fetchone()
        return dict(row)

    def request_review(
        self,
        task_id: str,
        reviewer: str,
        requester: str,
        note: str = "",
    ) -> dict[str, Any]:
        """Route a task (in_progress or done) for explicit review by another agent."""
        clean_reviewer = reviewer.strip()
        clean_requester = requester.strip()
        if not clean_reviewer or not clean_requester:
            raise HandshkError("Both reviewer and requester are required.")
        with self._write_tx():
            self.get_task(task_id)
            return self._create_review_row(
                task_id=task_id,
                requester=clean_requester,
                reviewer=clean_reviewer,
                note=note,
            )

    def resolve_review(
        self,
        review_id: int,
        reviewer: str,
        outcome: str,
        note: str = "",
    ) -> dict[str, Any]:
        """Resolve a pending review with an explicit outcome and notify the requester."""
        clean_reviewer = reviewer.strip()
        clean_outcome = outcome.strip()
        if not clean_reviewer:
            raise HandshkError("Reviewer name is required.")
        if clean_outcome not in VALID_REVIEW_OUTCOMES:
            raise HandshkError(
                f"Invalid review outcome: {clean_outcome}. Use one of {VALID_REVIEW_OUTCOMES}."
            )
        now = _now()
        with self._write_tx():
            existing = self._conn.execute(
                "SELECT * FROM reviews WHERE id = ?", (review_id,)
            ).fetchone()
            if not existing:
                raise HandshkError(f"Review not found: #{review_id}")
            if existing["status"] != "pending":
                raise HandshkError(
                    f"Review #{review_id} is already resolved ({existing['status']})."
                )
            if existing["reviewer"] != clean_reviewer:
                raise HandshkError(
                    f"Review #{review_id} is assigned to {existing['reviewer']}, not {clean_reviewer}."
                )
            final_note = note.strip() or existing["note"]
            self._conn.execute(
                """
                UPDATE reviews
                SET status = ?, note = ?, resolved_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (clean_outcome, final_note, now, review_id),
            )
            msg_body = f"[{clean_outcome}] review #{review_id} ({existing['task_id']}): {final_note}"
            self._conn.execute(
                """
                INSERT INTO messages (task_id, sender, recipient, kind, body, created_at)
                VALUES (?, ?, ?, 'review', ?, ?)
                """,
                (existing["task_id"], clean_reviewer, existing["requester"], msg_body, now),
            )
            row = self._conn.execute(
                """
                SELECT r.*, t.title AS task_title, t.status AS task_status
                FROM reviews r JOIN tasks t ON t.id = r.task_id
                WHERE r.id = ?
                """,
                (review_id,),
            ).fetchone()
            return dict(row)

    def pending_reviews(
        self,
        reviewer: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """List pending review requests, optionally filtered by reviewer."""
        clean_reviewer = reviewer.strip() if reviewer else None
        params: list[Any] = []
        where = "WHERE r.status = 'pending'"
        if clean_reviewer:
            where += " AND r.reviewer = ?"
            params.append(clean_reviewer)
        params.append(max(1, limit))
        rows = self._conn.execute(
            f"""
            SELECT r.*, t.title AS task_title, t.status AS task_status
            FROM reviews r JOIN tasks t ON t.id = r.task_id
            {where}
            ORDER BY r.id ASC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def _parse_iso_age_hours(self, ts: str, now_dt: dt.datetime) -> float:
        try:
            parsed = dt.datetime.fromisoformat(ts)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            delta = (now_dt - parsed).total_seconds() / 3600.0
            return round(max(0.0, delta), 2)
        except (TypeError, ValueError):
            return 0.0

    def handoff_status(
        self,
        recipient: str | None = None,
        stale_hours: float = DEFAULT_STALE_HOURS,
        limit: int = 20,
        include_completed: bool = False,
    ) -> list[dict[str, Any]]:
        """Classify handoff messages by delivery/read, claim, completion, and review outcome."""
        if stale_hours < 0:
            raise HandshkError("stale_hours must be >= 0.")
        clean_recipient = recipient.strip() if recipient else None
        clauses = ["m.kind = 'handoff'"]
        params: list[Any] = []
        if clean_recipient:
            clauses.append("m.recipient = ?")
            params.append(clean_recipient)
        where = " AND ".join(clauses)
        rows = self._conn.execute(
            f"""
            SELECT m.*, t.title AS task_title, t.status AS task_status, t.owner AS task_owner
            FROM messages m
            LEFT JOIN tasks t ON t.id = m.task_id
            WHERE {where}
            ORDER BY m.id ASC
            """,
            params,
        ).fetchall()

        task_ids = list({r["task_id"] for r in rows if r["task_id"]})
        latest_review: dict[str, str] = {}
        if task_ids:
            ph = ",".join("?" for _ in task_ids)
            for rr in self._conn.execute(
                f"SELECT task_id, status FROM reviews WHERE task_id IN ({ph}) ORDER BY id ASC",
                task_ids,
            ).fetchall():
                latest_review[rr["task_id"]] = rr["status"]

        now_dt = dt.datetime.now(dt.timezone.utc)
        results: list[dict[str, Any]] = []
        for r in rows:
            read = r["read_at"] is not None
            task_status = r["task_status"]
            task_owner = r["task_owner"]
            claimed = bool(
                r["task_id"]
                and task_owner == r["recipient"]
                and task_status in ("in_progress", "done")
            )
            completed = bool(r["task_id"] and task_status == "done")
            review_outcome = latest_review.get(r["task_id"]) if r["task_id"] else None
            if review_outcome in VALID_REVIEW_OUTCOMES:
                stage = "reviewed"
            elif review_outcome == "pending":
                stage = "awaiting_review"
            elif completed:
                stage = "completed"
            elif claimed:
                stage = "claimed"
            elif read:
                stage = "read_unclaimed"
            else:
                stage = "delivered_unread"

            if not include_completed and stage in ("completed", "reviewed"):
                continue

            age_hours = self._parse_iso_age_hours(r["created_at"], now_dt)
            stale = stage in ("delivered_unread", "read_unclaimed") and age_hours >= stale_hours
            results.append(
                {
                    "id": r["id"],
                    "task_id": r["task_id"],
                    "task_title": r["task_title"],
                    "sender": r["sender"],
                    "recipient": r["recipient"],
                    "body": r["body"],
                    "created_at": r["created_at"],
                    "read_at": r["read_at"],
                    "delivery": "delivered",
                    "read": read,
                    "claimed": claimed,
                    "completed": completed,
                    "review_outcome": review_outcome,
                    "stage": stage,
                    "age_hours": age_hours,
                    "stale": stale,
                }
            )
        return results[: max(1, limit)]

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
        with self._write_tx():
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

    def ack_messages(
        self,
        msg_ids: list[int],
        recipient: str | None = None,
    ) -> list[dict[str, Any]]:
        """Acknowledge only the explicitly provided unread message IDs."""
        clean_ids = list(dict.fromkeys(int(mid) for mid in msg_ids))
        if not clean_ids:
            return []
        clean_recipient = recipient.strip() if recipient else None
        placeholders = ",".join("?" for _ in clean_ids)
        where = f"id IN ({placeholders}) AND read_at IS NULL"
        params: list[Any] = [*clean_ids]
        if clean_recipient:
            where += " AND recipient = ?"
            params.append(clean_recipient)
        now = _now()
        with self._write_tx():
            rows = self._conn.execute(
                f"SELECT * FROM messages WHERE {where} ORDER BY id ASC",
                params,
            ).fetchall()
            if not rows:
                return []
            target_ids = [r["id"] for r in rows]
            t_ph = ",".join("?" for _ in target_ids)
            upd_sql = f"UPDATE messages SET read_at = ? WHERE id IN ({t_ph}) AND read_at IS NULL"
            upd_params: list[Any] = [now, *target_ids]
            if clean_recipient:
                upd_sql += " AND recipient = ?"
                upd_params.append(clean_recipient)
            self._conn.execute(upd_sql, upd_params)
            msgs = [dict(r) for r in rows]
            for m in msgs:
                m["read_at"] = now
            return msgs

    def inbox(
        self,
        recipient: str | None = None,
        include_read: bool = False,
        ack: bool = False,
        limit: int = 10,
        message_ids: list[int] | None = None,
        newest_first: bool = False,
    ) -> list[dict[str, Any]]:
        clean_recipient = recipient.strip() if recipient else None
        clean_ids: list[int] | None = None
        if message_ids is not None:
            clean_ids = list(dict.fromkeys(int(mid) for mid in message_ids))
            if not clean_ids:
                return []
        if ack and not clean_recipient and clean_ids is None:
            raise HandshkError(
                "Acknowledging messages requires recipient (--for <agent>) or explicit message_ids (--ids)."
            )

        clauses: list[str] = []
        params: list[Any] = []
        if clean_recipient:
            clauses.append("recipient = ?")
            params.append(clean_recipient)
        if clean_ids is not None:
            id_ph = ",".join("?" for _ in clean_ids)
            clauses.append(f"id IN ({id_ph})")
            params.extend(clean_ids)
        if not include_read:
            clauses.append("read_at IS NULL")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order = "DESC" if newest_first else "ASC"
        params.append(max(1, limit))
        select_sql = f"SELECT * FROM messages {where} ORDER BY id {order} LIMIT ?"

        if not ack:
            rows = self._conn.execute(select_sql, params).fetchall()
            return [dict(r) for r in rows]

        with self._write_tx():
            rows = self._conn.execute(select_sql, params).fetchall()
            msgs = [dict(r) for r in rows]
            ids = [m["id"] for m in msgs if m["read_at"] is None]
            if ids:
                now = _now()
                placeholders = ",".join("?" for _ in ids)
                upd_sql = f"UPDATE messages SET read_at = ? WHERE id IN ({placeholders}) AND read_at IS NULL"
                upd_params: list[Any] = [now, *ids]
                if clean_recipient:
                    upd_sql += " AND recipient = ?"
                    upd_params.append(clean_recipient)
                self._conn.execute(upd_sql, upd_params)
                updated_rows = self._conn.execute(
                    f"SELECT id, read_at FROM messages WHERE id IN ({placeholders})",
                    ids,
                ).fetchall()
                read_map = {r["id"]: r["read_at"] for r in updated_rows}
                for m in msgs:
                    if m["id"] in read_map:
                        m["read_at"] = read_map[m["id"]]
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
            "done": scalar("SELECT COUNT(*) FROM live_tasks WHERE status = 'done'"),
            "unread": scalar("SELECT COUNT(*) FROM messages WHERE read_at IS NULL"),
        }

    def _build_resume_context(
        self,
        recent_done: list[dict[str, Any]],
        decisions: list[dict[str, Any]],
        focus_tasks: list[dict[str, Any]],
        limit: int,
    ) -> dict[str, Any]:
        """Build bounded resume context: revision delta, missing evidence, and relevant past fixes."""
        cap = max(1, limit)
        last_rev = ""
        for t in recent_done:
            if t.get("commit_ref"):
                last_rev = t["commit_ref"]
                break
        if not last_rev:
            for d in decisions:
                if d.get("commit_ref"):
                    last_rev = d["commit_ref"]
                    break

        rev_info: dict[str, Any] | None = None
        if last_rev:
            rev_info = changes_since(self.root, last_rev, max_lines=min(cap, 5))

        missing_evidence: list[dict[str, Any]] = []
        for t in recent_done:
            reasons: list[str] = []
            if not t.get("commit_ref"):
                reasons.append("missing_commit")
            elif not commit_exists(self.root, t["commit_ref"]):
                reasons.append("commit_not_found")
            if not t.get("files"):
                reasons.append("missing_files")
            if reasons:
                missing_evidence.append({"id": t["id"], "reasons": reasons})
            if len(missing_evidence) >= cap:
                break

        past_fixes: list[dict[str, Any]] = []
        if focus_tasks:
            focus_ids = {t["id"] for t in focus_tasks}
            stop = {"the", "and", "for", "with", "from", "task", "add", "fix", "use"}
            terms: list[str] = []
            for t in focus_tasks[:2]:
                for tok in re.findall(r"[A-Za-z0-9_]{3,}", t.get("title", "")):
                    low = tok.lower()
                    if low not in stop and low not in terms:
                        terms.append(low)
            seen_fix_ids: set[str] = set()
            for term in terms[:3]:
                if len(past_fixes) >= cap:
                    break
                hits = self.search(term, limit=cap, include_archive=True)
                for hit in hits["tasks"]:
                    if hit.get("status") != "done" or hit["id"] in focus_ids or hit["id"] in seen_fix_ids:
                        continue
                    seen_fix_ids.add(hit["id"])
                    past_fixes.append(
                        {
                            "id": hit["id"],
                            "title": str(hit.get("title", ""))[:80],
                            "summary": str(hit.get("summary", "")).replace("\n", " ")[:120],
                            "commit_ref": hit.get("commit_ref", ""),
                            "source": hit.get("source", "live"),
                        }
                    )
                    if len(past_fixes) >= cap:
                        break

        return {
            "last_revision": last_rev or None,
            "changes_since": rev_info,
            "missing_evidence": missing_evidence,
            "past_fixes": past_fixes,
        }

    def prime(
        self,
        agent: str | None = None,
        limit: int = 3,
        stale_hours: float = DEFAULT_STALE_HOURS,
    ) -> dict[str, Any]:
        """Return compact project briefing designed for minimal token cost."""
        cap = max(1, limit)
        active = self.list_tasks(status="in_progress", limit=cap)
        ready = self.ready_tasks(limit=cap)
        recent_done = self.recent_done(limit=cap)
        unread = self.inbox(recipient=agent, include_read=False, ack=False, limit=cap)
        decisions_raw = self.list_decisions(limit=cap)
        decisions = [
            {
                "id": d["id"],
                "task_id": d["task_id"],
                "title": d["title"][:80],
                "rationale": d["rationale"].replace("\n", " ")[:120],
                "commit_ref": d["commit_ref"],
            }
            for d in decisions_raw
        ]
        brief: dict[str, Any] = {
            "counts": self.counts(),
            "active": active,
            "ready": ready,
            "unread": unread,
            "recent_done": recent_done,
        }
        if decisions:
            brief["decisions"] = decisions
        focus_tasks = active
        if agent and agent.strip():
            me = agent.strip()
            owned = self._rows_to_tasks(
                self._conn.execute(
                    """
                    SELECT * FROM tasks
                    WHERE status = 'in_progress' AND owner = ?
                    ORDER BY priority ASC, updated_at DESC
                    LIMIT ?
                    """,
                    (me, cap),
                ).fetchall()
            )
            reviews = self.pending_reviews(reviewer=me, limit=cap)
            handoffs = self.handoff_status(
                recipient=me,
                stale_hours=stale_hours,
                limit=max(cap * 4, 20),
                include_completed=False,
            )
            stale_handoffs = [h for h in handoffs if h["stale"]][:cap]
            next_actions: list[str] = []
            for r in reviews:
                next_actions.append(
                    f"review #{r['id']} ({r['task_id']}): handshk review --resolve {r['id']} --as {me} --outcome approved|changes_requested"
                )
            for h in stale_handoffs:
                if h["task_id"]:
                    next_actions.append(
                        f"stale handoff #{h['id']} ({h['stage']}, {h['age_hours']}h): handshk claim {h['task_id']} --as {me}"
                    )
                else:
                    next_actions.append(
                        f"stale handoff #{h['id']} ({h['stage']}, {h['age_hours']}h): handshk reply {h['id']} \"<status>\" --from {me}"
                    )
            for t in owned:
                next_actions.append(
                    f"continue {t['id']}: handshk close {t['id']} --as {me} --summary \"<outcome>\""
                )
            for m in unread:
                if m["kind"] == "handoff" and m.get("task_id"):
                    next_actions.append(
                        f"handoff #{m['id']} ({m['task_id']}): handshk claim {m['task_id']} --as {me}"
                    )
            if not next_actions and ready:
                next_actions.append(
                    f"claim {ready[0]['id']}: handshk claim {ready[0]['id']} --as {me}"
                )
            brief["agent"] = me
            brief["owned"] = owned
            brief["pending_reviews"] = reviews
            brief["stale_handoffs"] = stale_handoffs
            brief["handoffs"] = handoffs[:cap]
            brief["next_actions"] = next_actions[:cap]
            focus_tasks = owned or active

        resume = self._build_resume_context(recent_done, decisions_raw, focus_tasks, cap)
        if resume["last_revision"] or resume["missing_evidence"] or resume["past_fixes"]:
            brief["resume_context"] = resume
        return brief
