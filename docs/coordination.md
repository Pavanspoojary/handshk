# Handoff Coordination & Personal Reviews (`hs-16`)

HANDSHK tracks handoff state explicitly without replacing existing commands or adding dependencies.

## Handoff Lifecycle Stages

`handshk handoffs [--for <agent>] [--stale-hours 24] [--all]` (MCP: `handshk_handoffs`) classifies each `handoff` message:

- `delivered_unread`: stored in SQLite, not yet acknowledged (`read_at IS NULL`).
- `read_unclaimed`: acknowledged by recipient, linked task not claimed or completed.
- `claimed`: linked task is `in_progress` and owned by the recipient.
- `completed`: linked task is `done` with no review requested.
- `awaiting_review`: linked task has a `pending` review.
- `reviewed`: linked task has a resolved review (`approved` or `changes_requested`).

Handoffs in `delivered_unread` or `read_unclaimed` older than `stale_hours` (default `24`) are flagged `stale: true`. Completed and reviewed handoffs are hidden unless `--all` (`include_completed: true`) is passed.

## Review Routing

Finished or in-progress work can be routed back for explicit review:

```bash
# Route automatically on close
handshk close hs-1 --as antigravity --summary "Implemented fix" --review-by codex

# Request review explicitly
handshk review hs-1 --from antigravity --to codex --note "Check edge cases"

# List pending reviews for an agent
handshk review --as codex

# Resolve with explicit outcome (notifies requester via mailbox)
handshk review --resolve 1 --as codex --outcome approved --note "LGTM"
handshk review --resolve 1 --as codex --outcome changes_requested --note "Add regression test"
```

MCP exposes the same workflow via `handshk_close(review_by=...)` and `handshk_review(action="request"|"list"|"resolve", ...)`.

## Personalized `prime`

When `--for <agent>` (or MCP `agent`) is provided, `prime` keeps existing keys (`counts`, `active`, `ready`, `unread`, `recent_done`) and adds bounded personal fields:

- `agent`: requested agent name
- `owned`: `in_progress` tasks owned by `agent`
- `pending_reviews`: pending reviews assigned to `agent`
- `stale_handoffs`: unattended handoffs older than `--stale-hours`
- `handoffs`: active/unattended handoffs to `agent`
- `next_actions`: prioritized command hints bounded by `--limit`

## Compatibility

Existing `.handshk/state.db` files are upgraded automatically via `CREATE TABLE IF NOT EXISTS reviews`. Calling `prime` without an agent preserves the original output shape.
