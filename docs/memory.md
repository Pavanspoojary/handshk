# Session Memory, Decisions & Archive Search (`hs-17`)

HANDSHK preserves durable project decisions, resume context, and archived search results with bounded token cost and zero external dependencies.

## Decisions With Rationale

```bash
# Record a decision
handshk decide "Keep SQLite WAL mode" --rationale "Avoids lock contention across local agents" --task hs-1 --files handshk/store.py --as antigravity

# List newest decisions
handshk decisions [--task hs-1] [--limit 10]
```

MCP exposes `handshk_decide` and `handshk_decisions`.

## Archive-Aware Search

`handshk search "<query>" [--include-archive]` (MCP: `handshk_search(include_archive=True)`) searches:

1. Live SQLite `tasks`, `messages`, and `decisions` (labeled `[live]`).
2. `.handshk/archive.jsonl` when `--include-archive` / `include_archive=True` is passed (labeled `[archive]`).

Default behavior searches live rows only for backward compatibility with existing callers; `prime`'s `resume_context.past_fixes` automatically checks both live and archived history.

Duplicate entries are removed by `(type, id)` with live rows taking precedence. Malformed JSONL lines or records missing `type`/`data.id` are skipped without crashing and counted in `archive_skipped`.

## Bounded Resume Context in `prime`

When available, `prime` includes compact, `--limit`-bounded memory fields:

- `decisions`: newest decisions with clipped titles (80 chars) and rationales (120 chars).
- `resume_context.last_revision`: most recent recorded commit SHA.
- `resume_context.changes_since`: bounded `git diff --stat` / file list since `last_revision`, or `exists: false` when the commit is missing.
- `resume_context.missing_evidence`: recently closed tasks missing `commit_ref`, missing `files`, or referencing a commit not present in Git (`commit_not_found`).
- `resume_context.past_fixes`: relevant previously closed tasks (live or archived) matched from current active/owned task keywords.

## Compatibility

Existing `.handshk/state.db` files are upgraded automatically via `CREATE TABLE IF NOT EXISTS decisions`. Existing `search` keys (`tasks`, `messages`, `engine`) and `prime` keys (`counts`, `active`, `ready`, `unread`, `recent_done`) are preserved.
