# HANDSHK

Minimal, low-token task graph and handoff mailbox for coding agents (Codex, Antigravity, Claude Code, or any CLI/MCP agent).

Inspired by Beads' dependency-aware ready queue (`init`, `prime`, `ready`, `claim`, `close`) and Agent Mail's mailbox (`send`, `inbox`), built with **zero external dependencies** (pure Python 3 stdlib + SQLite in `.handshk/state.db`).

## Why
- Keeps `AGENTS.md` strictly for static project rules.
- Preserves past work as short closing summaries instead of raw chat transcripts.
- Saves tokens: `handshk prime` returns only active tasks, top ready tasks, unread mail, and recent summaries (plus optional bounded `git diff --stat`).
- Non-destructive `inbox` peek by default so inspecting never steals mail from an agent.

## Quickstart

Install via **npm** (exposes both `handshk` and `handshake` globally, and automatically registers the agent skill for detected tools — `~/.agents/skills`, Codex, Antigravity/Gemini, and Claude):
```bash
# Directly from GitHub (needs GitHub access for private repos)
npm install -g github:Pavanspoojary/handshk

# Or from a local clone
npm install -g .
# (or during local dev: npm link)
```

Requires **Node >= 18** and **Python >= 3.10** (zero external npm or pip dependencies). Set `HANDSHK_SKIP_POSTINSTALL=1` to skip automatic skill linking during `npm install`.

Alternative (no npm required):
```bash
./install.sh          # adds CLI symlinks + skills + runs doctor
./install.sh --init   # also initializes .handshk/state.db here
handshk setup [--init]
python3 -m pip install -e .
```

### Core Loop (Codex plans, Antigravity builds)

```bash
# 1. Initialize once per repo (add .handshk/ to .gitignore for local-only state)
handshk init

# 2. Planner adds tasks with dependencies
handshk add "Build auth API" --spec "POST /login + tests" --priority 1
handshk add "Build login UI" --blocked-by hs-1

# 3. Any new agent chat bootstraps cheaply
handshk prime --for antigravity --diff

# 4. Builder claims only unblocked work
handshk claim hs-1 --as antigravity

# 5. Send a short handoff or review request
handshk send "Ready for diff review." --from antigravity --to codex --task hs-1 --kind review

# 6. Peek or acknowledge unread messages
handshk inbox --for codex
handshk inbox --for codex --ack

# 7. Close with a short summary (auto-unblocks dependents)
handshk close hs-1 --summary "Added /login endpoint and passing unit tests" --files api/auth.py
```

Every command supports `--json` for scripts and agents.

## Commands

| Command | Purpose |
|---|---|
| `handshk` | Show visual terminal Kanban board when initialized, or setup hint |
| `handshk ui` *(alias: `tui`)* | Interactive Kanban TUI (mouse + keyboard, auto-refreshes every 1.5s) |
| `handshk board [--width <cols>]` | Display 4-column Kanban board (`READY`, `BLOCKED`, `IN PROGRESS`, `DONE`) |
| `handshk init` | Create `.handshk/state.db` (WAL mode) |
| `handshk add "<title>" [--spec] [--blocked-by] [--priority]` | Add a task |
| `handshk show <id>` | Show full task details, blockers, dependents, and messages |
| `handshk block <id> --by <blocker_id>` | Add a dependency with cycle detection |
| `handshk ready [--limit]` | List only unblocked `open` tasks |
| `handshk list [--status]` | List tasks |
| `handshk log [--limit]` | Show recent closed task summaries |
| `handshk claim <id> --as <agent>` | Claim an unblocked task |
| `handshk release <id>` | Release a claimed task back to `open` |
| `handshk close <id> --summary "..." [--files] [--commit]` | Close task, store compact memory, unblock dependents |
| `handshk send "<body>" --from <a> --to <b> [--task] [--kind]` | Drop a short message (`handoff`, `question`, `review`, `note`) |
| `handshk reply <msg_id> "<body>" --from <a> [--kind]` | Reply to a message (routes back to sender and task) |
| `handshk inbox [--for <a>] [--all] [--ack]` | Read messages (peek by default) |
| `handshk prime [--for <a>] [--limit] [--diff]` | Compact briefing for a fresh chat |
| `handshk status` | One-line counts |
| `handshk setup [--init]` | Link `handshk`/`handshake` CLIs and register skills for detected agents |
| `handshk doctor` | Check CLI on `PATH`, git repo, DB integrity, and skill symlinks |
| `handshk mcp [--root <dir>]` | Zero-dependency stdio MCP server |

Colors are enabled automatically on interactive TTYs and disabled when piped, with `--json`, `--no-color`, or `NO_COLOR`.

## Agent Skill (`SKILL.md`)

`./install.sh` (or `handshk setup`) registers `skills/handshk` automatically for every detected agent (`~/.agents/skills`, `~/.codex/skills`, `~/.gemini/config/skills`, `~/.claude/skills`) and links both `handshk` and `handshake` on `PATH`.

Then ask any agent: *"check handshk"*, *"add this task in handshk"*, *"hand this off to codex"*, or *"close hs-1 with a summary"*.

## MCP Wiring

Expose `handshk_prime`, `handshk_ready`, `handshk_add`, `handshk_claim`, `handshk_send`, `handshk_inbox`, and `handshk_close` to any MCP-compatible agent:

```json
{
  "mcpServers": {
    "handshk": {
      "command": "python3",
      "args": ["/path/to/002/handshk.py", "mcp", "--root", "/path/to/your/repo"]
    }
  }
}
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```
