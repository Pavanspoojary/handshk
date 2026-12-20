---
name: handshk
description: >-
  Coordinate multi-agent work (Codex, Antigravity, Claude Code, or any agent)
  with minimal tokens using HANDSHK's SQLite task graph and handoff mailbox.
  Use when the user mentions handshk, handing work off between agents, checking
  an agent inbox/brief, tracking ready or blocked tasks across sessions, or
  closing a task with a compact summary instead of stuffing logs into AGENTS.md.
---

# HANDSHK

Use `handshk` as the shared, low-token state layer between agents. Keep `AGENTS.md` strictly for static project rules; put active tasks, dependencies, handoffs, and closing summaries in `.handshk/state.db`.

## Resolve CLI

Run `handshk` if it is on `PATH`. If not found, report that `handshk` is missing or fall back to `python3 <handshk-repo>/handshk.py`.

## Core Workflow

1. **Bootstrap a new chat (always first, lowest token cost):**
   ```bash
   handshk prime --for <your-agent-name> --diff
   ```
   Wait to read large files until `prime` tells you which task or message matters. If `.handshk/state.db` does not exist yet and the user wants task tracking, run `handshk init`.

2. **Plan tasks with explicit blockers (planner role, e.g. `codex`):**
   ```bash
   handshk add "<short title>" --spec "<goal + acceptance check>" --priority 1
   handshk add "<next step>" --blocked-by hs-1
   ```

3. **Find and claim unblocked work (builder role, e.g. `antigravity`):**
   ```bash
   handshk ready --json
   handshk claim <task-id> --as <your-agent-name>
   ```
   Never work on a blocked task or one claimed by another agent.

4. **Hand off or ask without dumping chat history:**
   ```bash
   handshk send "<concise note>" --from <sender> --to <recipient> --task <task-id> --kind handoff
   ```
   Valid `--kind`: `handoff`, `question`, `review`, `note`.

5. **Read incoming mail safely:**
   ```bash
   handshk inbox --for <your-agent-name> --json
   handshk inbox --for <your-agent-name> --ack
   ```
   `inbox` peeks without marking read by default. Pass `--ack` only when you are the recipient consuming the message.

6. **Close with compressed memory (auto-unblocks dependents):**
   ```bash
   handshk close <task-id> --summary "<1-2 line outcome>" --files path/a.py,path/b.py
   ```
   Keep summaries under 2 sentences so future `prime` calls stay cheap.

7. **Search past memory on large projects (FTS5, top matches only):**
   ```bash
   handshk search "<keyword>" --limit 5 --json
   ```

## Rules

- Prefer `--json` when parsing IDs or task fields.
- Reference `git diff` / commit SHAs instead of pasting full source files into messages.
- Do not duplicate live task logs or message history into `AGENTS.md`.
- If MCP tools (`handshk_prime`, `handshk_ready`, `handshk_add`, `handshk_claim`, `handshk_send`, `handshk_inbox`, `handshk_close`, `handshk_search`) are already attached, call them directly instead of shelling out.
