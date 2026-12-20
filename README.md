# HANDSHK

**Minimal, low-token task graph, Kanban board, and handoff mailbox for AI coding agents.**

Zero external dependencies. Pure Python 3 stdlib + SQLite (WAL mode) + optional npm wrapper. Works with Codex, Antigravity, Claude Code, Cursor, or any CLI/MCP agent.

---

## Live Board Preview

Run `handshk` (or `handshake`) inside any initialized repo for a visual Kanban board, or `handshk ui` for full interactive keyboard + mouse control.

```text
HANDSHK  [██░░░░░░░░] 20%  ready:1  blocked:1  active:1  done:1  unread:1
╭───────────────────────╮ ╭───────────────────────╮ ╭───────────────────────╮ ╭───────────────────────╮
│ ○ READY             1 │ │ ◆ BLOCKED           1 │ │ ● IN PROGRESS       1 │ │ ✓ DONE              1 │
├───────────────────────┤ ├───────────────────────┤ ├───────────────────────┤ ├───────────────────────┤
│ ╭───────────────────╮ │ │ ╭───────────────────╮ │ │ ╭───────────────────╮ │ │ ╭───────────────────╮ │
│ │ hs-3           p3 │ │ │ │ hs-2           p2 │ │ │ │ hs-1           p1 │ │ │ │ hs-4           p1 │ │
│ │ Ship board theme  │ │ │ │ Document MCP      │ │ │ │ Add MCP tests     │ │ │ │ Add npm package   │ │
│ ╰───────────────────╯ │ │ │ wait: hs-1        │ │ │ │ @antigravity      │ │ │ │ #b274dab          │ │
│                       │ │ ╰───────────────────╯ │ │ ╰───────────────────╯ │ │ ╰───────────────────╯ │
╰───────────────────────╯ ╰───────────────────────╯ ╰───────────────────────╯ ╰───────────────────────╯
╭─ MAILBOX (1 unread) ────────────────────────────────────────────────────────────────────────────────╮
│ #1 [review] codex->antigravity (hs-1): Check edge case when blocker is deleted before close.        │
╰─────────────────────────────────────────────────────────────────────────────────────────────────────╯
```

### Board Colors
- **READY (`○`)** — cyan/blue (unblocked, ready to claim)
- **BLOCKED (`◆`)** — red (waiting on open dependencies)
- **IN PROGRESS (`●`)** — purple/magenta (claimed by an agent)
- **DONE (`✓`)** — green (closed with summary)
- **Selected card (`▸`)** — vivid orange (`#ff8700`, 256-color) border + highlighted ID pill in `handshk ui`
- **MAILBOX unread** — yellow

---

## Why HANDSHK?

Using `AGENTS.md` as a shared chat log forces every agent to re-read old resolved tasks on every turn. HANDSHK splits static rules from live work:

- **`AGENTS.md` stays static** — repo conventions, stack, and commands only.
- **`.handshk/state.db` holds live state** — tasks, blocker dependencies, mailbox notes, and compressed closing summaries.
- **Agents stay lean** — `handshk prime` returns only active tasks, top unblocked tasks, unread mail, and recent summaries (plus optional bounded `git diff --stat`), without box-drawing clutter.
- **Non-destructive inbox** — `inbox` peeks without marking messages read; pass `--ack` when consuming.

---

## Quickstart

### Install via npm (recommended)

Automatically installs both `handshk` and `handshake` globally, and symlinks `skills/handshk` into `~/.agents/skills` plus every detected coding agent home (Claude Code, Codex, Gemini CLI, Antigravity, Cursor, OpenCode, Copilot, Windsurf, Cline, Roo, Kiro, Trae, Qwen, Continue, CodeBuddy, Command Code, Zencoder, Aider Desk, Goose, Augment, Junie, Factory, Amp, Kilo Code):

```bash
# From npm (recommended)
npm install -g handshk

# Or directly from GitHub
npm install -g github:Pavanspoojary/handshk

# Or from a local clone
npm install -g .
# (for local development: npm link)
```

Requires **Node >= 18** and **Python >= 3.10**. Set `HANDSHK_SKIP_POSTINSTALL=1` to skip automatic skill linking during install.

### Alternatives (no npm required)

```bash
./install.sh            # links handshk + handshake into ~/.local/bin, links skills, runs doctor
./install.sh --init     # also initializes .handshk/state.db in the current directory
handshk setup [--init]  # rerun setup from the CLI at any time
python3 -m pip install -e .
```

### Verify Setup

```bash
handshk doctor
```

---

## How Two Agents Work Together

Both agents read and write the same project-local `.handshk/state.db` file — no direct network link required.

```mermaid
flowchart LR
    U["You (handshk ui)"] <--> DB[(".handshk/state.db")]
    C["Planner Agent (e.g. Codex)"] -->|"add / review / reply"| DB
    A["Builder Agent (e.g. Antigravity)"] -->|"prime / claim / close"| DB
```

1. **Initialize inside your project folder** (not `~`, unless you want one global board):
   ```bash
   cd /path/to/your/repo
   handshk init
   ```
   Add `.handshk/` to your project's `.gitignore` for local-only state.

2. **Planner creates tasks and dependencies** (e.g., in Codex):
   ```bash
   handshk add "Build auth API" --spec "POST /login + tests" --priority 1
   handshk add "Build login UI" --blocked-by hs-1
   ```

3. **Builder bootstraps cheaply, claims unblocked work, and closes with a short summary** (e.g., in Antigravity):
   ```bash
   handshk prime --for antigravity --diff
   handshk claim hs-1 --as antigravity
   # ... implement and test ...
   handshk send "Ready for diff review." --from antigravity --to codex --task hs-1 --kind review
   handshk close hs-1 --summary "Added /login endpoint and passing tests" --files api/auth.py
   ```
   Closing `hs-1` automatically unlocks `hs-2` (`Build login UI`).

4. **Monitor or edit anytime:**
   ```bash
   handshk      # static rounded Kanban board
   handshk ui   # live interactive TUI (auto-refreshes every 1.5s)
   ```

---

## Interactive UI (`handshk ui` / `handshk tui`)

Zero-dependency `curses` interface with full keyboard and mouse support. Updates made by Codex or Antigravity appear automatically every 1.5 seconds.

| Input | Action |
|---|---|
| `Arrows` / `h j k l` / Mouse click | Move across columns and cards |
| `Enter` / Double-click | Open task detail + message thread |
| `a` | Add a new task inline (inside Inbox: mark selected message read) |
| `c` | Claim selected task |
| `r` | Release claimed task back to `READY` |
| `d` / `x` | Close selected task with summary (auto-unblocks dependents) |
| `b` | Add a blocker dependency to selected task |
| `m` | Send a mailbox message (`handoff`, `question`, `review`, `note`) |
| `i` | Toggle full Mailbox history view |
| `g` / `R` | Force refresh |
| `q` / `Esc` | Go back / quit |

---

## CLI Reference

Every command supports `--json`. Colors auto-enable on interactive TTYs and turn off automatically when piped, with `--json`, `--no-color`, or `NO_COLOR`.

| Command | Purpose |
|---|---|
| `handshk` / `handshake` | Render Kanban board when initialized, or show setup hint |
| `handshk ui` *(alias: `tui`)* | Interactive Kanban TUI (mouse + keyboard) |
| `handshk board [--width <cols>]` | Static 4-column Kanban board (stacks cleanly below 72 cols) |
| `handshk init` | Create `.handshk/state.db` in current directory |
| `handshk add "<title>" [--spec] [--blocked-by] [--priority]` | Add a task (`1`=high, `2`=normal, `3`=low) |
| `handshk show <id>` | Show full task details, blockers, dependents, and messages |
| `handshk block <id> --by <blocker_id>` | Add a dependency with cycle detection |
| `handshk ready [--limit]` | List only unblocked `open` tasks |
| `handshk list [--status] [--limit]` | List tasks (`open`, `in_progress`, `blocked`, `done`) |
| `handshk log [--limit]` | Show recent closed task summaries |
| `handshk search "<query>" [--limit]` | Search tasks, specs, summaries, files, and messages (FTS5 with escaped LIKE fallback) |
| `handshk archive [--days 30] [--dry-run]` | Atomically export old closed tasks (without unread mail) and read mail to `.handshk/archive.jsonl`, then `VACUUM` |
| `handshk claim <id> --as <agent>` | Atomically claim an unblocked task |
| `handshk release <id>` | Release a claimed task back to `open` |
| `handshk close <id> --summary "..." [--files] [--commit]` | Close unblocked task once, preserve first summary, unblock dependents |
| `handshk send "<body>" --from <a> --to <b> [--task] [--kind]` | Send a short message (`handoff`, `question`, `review`, `note`) |
| `handshk reply <msg_id> "<body>" --from <a> [--kind]` | Reply to a message (routes back to sender and task) |
| `handshk inbox [--for <a>] [--ids <id,...>] [--all] [--ack]` | Read messages (non-destructive peek by default; `--ack` requires `--for` or `--ids`) |
| `handshk prime [--for <a>] [--limit] [--diff]` | Ultra-compact context briefing for a new agent chat (includes staged, unstaged, and untracked changes) |
| `handshk status` | One-line counts |
| `handshk setup [--init]` | Link CLI aliases and register agent skills (skips and reports unrelated conflicts) |
| `handshk doctor` | Check CLI on `PATH`, git HEAD, DB integrity, active search backend, and skill symlinks |
| `handshk mcp [--root <dir>]` | Run zero-dependency stdio MCP server |

---

## Agent Skill (`SKILL.md`)

`npm install -g` (or `./install.sh` / `handshk setup`) installs [skills/handshk/SKILL.md](skills/handshk/SKILL.md) automatically into `~/.agents/skills/handshk` plus every detected coding agent home listed in Quickstart. Existing files, directories, and unrelated symlinks are preserved and reported as conflicts rather than overwritten.

Once installed, talk naturally in any agent session:
- *"Initialize handshk and break this feature into tasks."*
- *"Check handshk and pick up the next ready task."*
- *"Hand this off to codex in handshk for review."*
- *"Close hs-1 in handshk with a short summary."*

*(Restart an already-open session once if it does not list the newly linked skill.)*

---

## MCP Server Wiring

Expose `handshk_prime`, `handshk_ready`, `handshk_add`, `handshk_claim`, `handshk_send`, `handshk_inbox`, `handshk_close`, and `handshk_search` over stdio JSON-RPC 2.0:

```json
{
  "mcpServers": {
    "handshk": {
      "command": "python3",
      "args": ["/path/to/handshk/handshk.py", "mcp", "--root", "/path/to/your/repo"]
    }
  }
}
```

---

## Architecture

```text
handshk/
  store.py       # SQLite (WAL) task graph, cycle checks, atomic claims, mailbox
  git_ctx.py     # Bounded staged, unstaged, and untracked git diff summary helper
  ui.py          # TTY-aware static Kanban board, progress bar, detail/log formatters
  tui.py         # Zero-dependency curses interactive Kanban UI (mouse + keyboard)
  cli.py         # Argument parser, subcommands, doctor, setup
  mcp_server.py  # Zero-dependency stdio JSON-RPC 2.0 MCP server
bin/handshk.js   # Cross-platform Node launcher for npm packaging
scripts/postinstall.js  # Automatic skill symlinking on npm install
skills/handshk/SKILL.md # Agent skill definition
```

---

## Compatibility, Migration & Rollback

No SQLite schema migration is required; existing `.handshk/state.db` files remain compatible.

Intentional safety changes:
- **`inbox --ack` / `handshk_inbox(ack=true)`** now requires `recipient` (`--for <agent>`) or explicit `message_ids` (`--ids`). Unscoped acknowledgment fails with an error instead of marking other agents' mail read. Inside `handshk ui`, press `a` in Mailbox view to acknowledge only the selected message (`j`/`k` or arrow keys to move).
- **`close`** now rejects tasks with open blockers or tasks already marked `done`, preserving the first completion summary, files, and commit SHA.
- **`archive`** writes `.handshk/archive.jsonl` atomically (temp file + `fsync` + replace) with `(type, id)` deduplication on retry, and retains closed tasks that still have unread mail so `task_id` context is preserved.
- **Installers (`setup`, `postinstall.js`, `install.sh`)** only replace symlinks pointing to the managed HANDSHK target; existing files, directories, and unrelated symlinks are left untouched and reported as conflicts.
- **`curses`** loads lazily only for `ui`/`tui`, so headless CLI commands and MCP work on Python builds without `curses`.

Rollback: restore the previous package or commit (`git checkout 48d983d` or `npm install -g handshk@0.1.2`); no database downgrade is needed.

---

## Development

```bash
npm test
# or directly:
python3 -m unittest discover -s tests -v
```

## License

MIT
