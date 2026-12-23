"""Read-only snapshots of local boards, including boards from older clients."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from .store import HandshkError, db_path, find_root
from .ui import Palette


def snapshot(path: Path) -> dict:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        source = "live_tasks" if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='live_tasks'"
        ).fetchone() else "tasks"
        recent = [dict(row) for row in db.execute(f"""
            SELECT id, title, owner, commit_ref, updated_at FROM {source}
            WHERE status='done' ORDER BY updated_at DESC, id DESC LIMIT 3
        """)]
        done = db.execute(f"SELECT count(*) FROM {source} WHERE status='done'").fetchone()[0]
        tasks = {r["id"]: dict(r) for r in db.execute("""
            SELECT id, title, priority, status, owner, files, updated_at FROM tasks
            WHERE status != 'done' ORDER BY priority, created_at, id
        """)}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='claim_context'").fetchone():
            for row in db.execute("SELECT * FROM claim_context"):
                if row["task_id"] in tasks:
                    tasks[row["task_id"]].update(branch=row["branch"], start_commit=row["start_commit"])
        blockers = defaultdict(list)
        for task, blocker in db.execute("SELECT task_id, blocker_id FROM deps ORDER BY blocker_id"):
            if task in tasks and blocker in tasks:
                blockers[task].append(blocker)
        reviews = [dict(row) for row in db.execute("""
            SELECT id, task_id, sender, recipient, created_at, substr(body, 1, 120) AS preview
            FROM messages WHERE kind='review' AND read_at IS NULL ORDER BY id
        """)]

    active, ready, blocked = [], [], []
    for tid, task in tasks.items():
        task["files"] = task["files"].split(",") if task["files"] else []
        task["blockers"] = blockers[tid]
        if task["status"] == "in_progress":
            active.append(task)
        elif task["status"] == "blocked" or task["blockers"]:
            blocked.append(task)
        else:
            ready.append(task)

    # Greedy priority order keeps suggested tasks disjoint from each other too.
    planned = defaultdict(list)
    for task in active:
        for file in task["files"]:
            planned[file].append(task["id"])
    for task in ready:
        hits = {tid for file in task["files"] for tid in planned[file]}
        task["overlaps"] = sorted(hits)
        if task["files"] and not hits:
            for file in task["files"]:
                planned[file].append(task["id"])
    return {
        "project": str(path.parent.parent), "done": done, "total": done + len(tasks),
        "recent": recent, "active": active, "ready": ready, "blocked": blocked, "unread_reviews": reviews,
        "active_overlaps": {f: ids for f, ids in planned.items() if len(ids) > 1},
    }


def dashboard(paths: list[Path]) -> list[dict]:
    boards = {}
    for location in paths or [Path.cwd()]:
        root = find_root(location)
        if not root or not location.is_dir():
            raise HandshkError(f"No Handshk board at {location}")
        path = db_path(root).resolve()
        if path not in boards:
            try:
                boards[path] = snapshot(path)
            except sqlite3.Error as exc:
                raise HandshkError(f"Cannot read {path}: {exc}") from exc
    return list(boards.values())


def render(board: dict, pal: Palette, limit: int, width: int) -> str:
    lines = []

    def line(text: str, style=str):
        clean = "".join(c if c.isprintable() else " " for c in text)
        lines.append(style(clean if len(clean) <= width else clean[:width-1] + "…"))

    line(board["project"], pal.bold)
    line(f"{board['done']}/{board['total']} done   {len(board['active'])} active   "
         f"{len(board['ready'])} ready   {len(board['blocked'])} blocked   "
         f"{len(board['unread_reviews'])} unread reviews")
    for file, ids in board["active_overlaps"].items():
        line(f"! {', '.join(ids)} share {file}", pal.warn)
    for key, title in (("unread_reviews", "Unread reviews"), ("active", "Active"),
                       ("blocked", "Waiting on"), ("ready", "Ready · planned paths"),
                       ("recent", "Recently completed")):
        rows = board[key]
        if not rows:
            continue
        line(title, pal.bold)
        if key == "ready" and any(not t["files"] for t in board["active"]):
            line("  ! Some active tasks lack file plans. Comparison is partial.", pal.warn)
        for row in rows[:limit]:
            if key == "unread_reviews":
                line(f"  #{row['id']} {row['task_id'] or '-'}  {row['sender']} → "
                     f"{row['recipient']}  {row['preview']}")
                continue
            if key == "recent":
                detail = f"@{row['owner'] or '-'}  {row['commit_ref'] or '-'}"
            elif key == "active":
                detail = f"@{row['owner']}"
                if row.get("start_commit") or row.get("branch"):
                    detail += f"  {row.get('branch') or 'detached'}@{row.get('start_commit') or 'unborn'}"
                detail += f"  {row['updated_at'][:16].replace('T', ' ')} UTC"
                if not row["files"]:
                    detail += "  paths unknown"
            elif key == "blocked":
                detail = "← " + (", ".join(row["blockers"]) or "manual block")
            elif row["overlaps"]:
                detail = "overlaps " + ", ".join(row["overlaps"])
            else:
                detail = "disjoint" if row["files"] else "paths unknown"
            line(f"  {row['id']}  {detail}  {row['title']}")
        if len(rows) > limit:
            line(f"  +{len(rows) - limit} more", pal.dim)
    return "\n".join(lines)
