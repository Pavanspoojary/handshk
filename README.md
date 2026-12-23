<div align="center">
  <img src="assets/banner.jpg" alt="HANDSHK — Task Handoffs for Coding Agents" width="100%" />

  <h1>HANDSHK</h1>

  <p><strong>Minimal, low-token task graph, Kanban board, and handoff mailbox for coding agents.</strong></p>

  <p>
    <a href="https://www.npmjs.com/package/handshk"><img src="https://img.shields.io/npm/v/handshk?style=flat-square&color=c02026&labelColor=111111" alt="npm version" /></a>
    <img src="https://img.shields.io/badge/dependencies-0-111111?style=flat-square&labelColor=222222" alt="zero dependencies" />
    <img src="https://img.shields.io/badge/node-%3E%3D18-111111?style=flat-square&labelColor=222222" alt="node >= 18" />
    <img src="https://img.shields.io/badge/python-%3E%3D3.10-111111?style=flat-square&labelColor=222222" alt="python >= 3.10" />
    <img src="https://img.shields.io/badge/license-MIT-111111?style=flat-square&labelColor=222222" alt="MIT license" />
  </p>

  <p>
    <a href="#install">Install</a> &nbsp;&middot;&nbsp;
    <a href="#quickstart">Quickstart</a> &nbsp;&middot;&nbsp;
    <a href="#interactive-ui">TUI</a> &nbsp;&middot;&nbsp;
    <a href="#cli-reference">CLI</a> &nbsp;&middot;&nbsp;
    <a href="#mcp-server">MCP</a> &nbsp;&middot;&nbsp;
    <a href="#compatibility">Compatibility</a>
  </p>
</div>

---

Using `AGENTS.md` as a shared task log forces every agent to re-read resolved work on every turn. **HANDSHK** splits static rules from live state using pure Python stdlib + SQLite (WAL mode) + an optional npm launcher.

| Layer | Stores | Behavior |
|---|---|---|
| `AGENTS.md` | Static rules, stack, commands | Stays small and rarely changes |
| `.handshk/state.db` | Tasks, blockers, mailbox, closing summaries | Updated atomically across concurrent agents |
| `handshk prime` | Active work, ready queue, unread mail, diff stat | Bounded output for cheap context bootstrap |

---

## Install

Requires **Node >= 18** and **Python >= 3.10**.

```bash
npm install -g handshk
```

Installs both `handshk` and `handshake` globally and symlinks [skills/handshk/SKILL.md](skills/handshk/SKILL.md) into `~/.agents/skills` plus every detected agent home. Set `HANDSHK_SKIP_POSTINSTALL=1` to skip automatic skill linking.

<details>
<summary>Alternative installs &amp; detected agent directories</summary>

```bash
npm install -g github:Pavanspoojary/handshk  # directly from GitHub
npm install -g .                             # local clone (dev: npm link)
./install.sh [--init]                        # no npm required (links into ~/.local/bin)
handshk setup [--init]                       # re-run setup and skill registration
python3 -m pip install -e .                  # editable Python install
```

Auto-detected skill homes (created only if the agent directory already exists):
Claude Code, Codex, Gemini CLI, Gemini config, Antigravity, Cursor, OpenCode, GitHub Copilot, Windsurf, Cline, Roo, Kiro, Trae, Qwen, Continue, CodeBuddy, Command Code, Zencoder, Aider Desk, Goose, Augment, Junie, Factory, Amp, and Kilo Code.

Existing files, directories, and unrelated symlinks are preserved and reported as conflicts rather than overwritten. Restart an already-open agent session if a newly linked skill does not appear.

</details>

```bash
handshk doctor   # verify CLI on PATH, git HEAD, DB integrity, search backend, and skill links
```

---

## Quickstart

Both agents read and write the same project-local `.handshk/state.db` — no daemon or network link required. Add `.handshk/` to `.gitignore` for local-only state.

```mermaid
flowchart LR
    U["You (handshk)"] <--> DB[(".handshk/state.db")]
    P["Planner (e.g. Codex)"] -->|"add / block / review"| DB
    B["Builder (e.g. Antigravity)"] -->|"prime / claim / close"| DB
```

```bash
cd /path/to/your/repo
handshk init

# Planner queues tasks with explicit dependencies
handshk add "Build auth API" --spec "POST /login + tests" --priority 1
handshk add "Build login UI" --blocked-by hs-1

# Builder bootstraps cheaply, claims unblocked work, and closes with a short summary
handshk prime --for antigravity --diff
handshk claim hs-1 --as antigravity
handshk send "Ready for review." --from antigravity --to codex --task hs-1 --kind review
handshk close hs-1 --summary "Added /login endpoint and passing tests" --files api/auth.py
```

Closing `hs-1` automatically unlocks `hs-2`. Blocked tasks cannot be claimed or closed until prerequisites finish, and repeated closes preserve the first completion summary.

---

## Live Board Preview

Run `handshk` in an initialized project to open the full-screen board.
Use `handshk board` for a snapshot. Piping or redirecting the bare command
also prints a snapshot. Replace old `handshk ui` and `handshk tui` invocations
with `handshk`.

Wide windows keep all four lanes visible, including empty ones. Narrow
windows show four tabs and one focused lane. The mailbox and controls stay
at the bottom. The snapshot below shows a small project.

```text
HANDSHK  [██░░░░░░░░] 25%  1/4 done                                                            1 unread
╭─ ○ READY (1) ─────────╮ ╭─ ◆ BLOCKED (1) ───────╮ ╭─ ● IN PROGRESS (1) ───╮ ╭─ ✓ DONE (1) ──────────╮
│ hs-3               p2 │ │ hs-2  wait hs-1    p2 │ │ hs-1  @antigravity p1 │ │ hs-4  #b274dab     p2 │
│ Ship board theme      │ │ Document MCP          │ │ Add MCP tests         │ │ Add npm package       │
│                       │ │                       │ │                       │ │                       │
╰───────────────────────╯ ╰───────────────────────╯ ╰───────────────────────╯ ╰───────────────────────╯
╭─ MAILBOX (1 unread)  [i] Open ──────────────────────────────────────────────────────────────────────╮
│ #1 codex → antigravity hs-1 · review  Check the blocker edge case before closing.                   │
╰─────────────────────────────────────────────────────────────────────────────────────────────────────╯
```

`○ READY` (cyan) &nbsp;&middot;&nbsp; `◆ BLOCKED` (red) &nbsp;&middot;&nbsp; `● IN PROGRESS` (magenta) &nbsp;&middot;&nbsp; `✓ DONE` (green) &nbsp;&middot;&nbsp; `▸ Selected` (orange `#ff8700`) &nbsp;&middot;&nbsp; `MAILBOX` (yellow)

---

## Interactive UI

The board checks for changes every 1.5 seconds. Each lane remembers its
position. Done loads more completions as you scroll, newest first. A range
such as `4–9/140` shows your place. Resizing keeps the selected task visible.

| Input | Action |
|---|---|
| Click a lane header or tab | Focus that lane |
| `Arrows` / `h j k l` | Move across columns, scroll cards, or navigate mailbox |
| Wheel / Page Up / Page Down | Scroll the hovered lane, or the focused lane when hovering over an empty lane or outside the lanes |
| `/` | Search Done and the archive by title, ID or commit. Esc clears the filter. |
| `s` | Open archive settings |
| `Enter` / Single click | Open a task or mailbox message |
| Click a message preview | Read the full message. Only **Mark read** acknowledges it. |
| `f` / View files | Browse file paths from task details |
| `a` | Add task *(in Mailbox: ack selected message only)* |
| `c` / `r` | Claim selected task / release back to `READY` |
| `d` / `x` | Close task with summary (unblocks dependents) |
| `b` | Add blocker dependency |
| `m` / `i` | Send message / toggle Mailbox history |
| `g` / `R` | Force refresh |
| `q` / `Esc` | Go back / quit |

Click footer actions directly. On narrow screens, **More** cycles through
the remaining actions. Click the right scrollbar to jump within a lane.
Use **Back** to return to your place. Type into prompts, then click **OK**
or **Cancel**. Archive settings support clicks too. Manual archiving
still requires typing `yes`.

The board opens on the terminal's alternate screen. On macOS Terminal, keep
**View → Allow Mouse Reporting** checked to send clicks and wheel gestures
to Handshk. If clicks highlight text or scrolling shows earlier commands,
check that setting in the affected Terminal window. Quit Handshk to return
to your shell.

### Archive settings

Press `s`, then Space to switch between Manual (default) and Auto. Press
`d` to change the minimum age in days (default 30). Enter saves for the
shared board. Esc cancels. Press `a` to preview a manual run and type
`yes` to confirm it. Auto checks on interactive launch at most once per
24 hours, with no background process.

Both settings actions archive only completed tasks. They leave all mail
live and skip tasks with unread mail or pending reviews. Search results
marked ARCHIVE or [A] open read-only. The separate `handshk archive`
maintenance command retains its existing behavior of including old read
mail. Use `--dry-run` to inspect its counts first.

---

## CLI Reference

Every command supports `--json`. Colors disable automatically when piped, with `--json`, `--no-color`, or `NO_COLOR`.

### Core Workflow

| Command | Purpose |
|---|---|
| `handshk init` | Initialize `.handshk/state.db` in current directory |
| `handshk prime [--for <a>] [--limit] [--diff]` | Compact chat briefing with staged, unstaged, and untracked Git summary |
| `handshk add "<title>" [--spec] [--blocked-by] [--priority]` | Create a task (`1`=high, `2`=normal, `3`=low) |
| `handshk block <id> --by <blocker_id>` | Add dependency with atomic cycle detection |
| `handshk ready [--limit]` | List unblocked `open` tasks |
| `handshk claim <id> --as <agent>` | Atomically claim an unblocked task |
| `handshk release <id>` | Release a claimed task back to `open` |
| `handshk close <id> --summary "..." [--files] [--commit]` | Close unblocked task once, preserve first summary, unblock dependents |

### Mailbox, Board & Memory

| Command | Purpose |
|---|---|
| `handshk` / `handshake` | Open full-screen Kanban in a terminal, print a snapshot in pipes, or show setup instructions |
| `handshk dashboard [paths...] [--watch]` | Monitor owners, blockers, file overlaps and unread reviews across local boards |
| `handshk board [--width <cols>]` | Responsive snapshot sized to the terminal |
| `handshk show <id>` | Full task record, blockers, dependents, and messages |
| `handshk list [--status] [--limit]` | Filter tasks (`open`, `in_progress`, `blocked`, `done`) |
| `handshk log [--limit]` | Recent closed task summaries |
| `handshk send "<body>" --from <a> --to <b> [--task] [--kind]` | Send `handoff`, `question`, `review`, or `note` |
| `handshk reply <msg_id> "<body>" --from <a> [--kind]` | Reply back to sender and linked task |
| `handshk inbox [--for <a>] [--ids <id,...>] [--all] [--ack]` | Peek messages (`--ack` requires `--for` or `--ids`) |
| `handshk search "<query>" [--limit]` | Search tasks and messages (FTS5 with escaped `LIKE` fallback) |
| `handshk archive [--days 30] [--dry-run]` | Atomically archive old closed tasks without unread mail and read messages to `.handshk/archive.jsonl`, then `VACUUM` |
| `handshk status` / `doctor` / `setup [--init]` | Counts, health diagnostics (incl. search backend), and installer |
| `handshk mcp [--root <dir>]` | Start zero-dependency stdio MCP server |

---

## MCP Server

Exposes `handshk_prime`, `handshk_ready`, `handshk_add`, `handshk_claim`, `handshk_send`, `handshk_inbox`, `handshk_close`, and `handshk_search` over newline-delimited JSON-RPC 2.0:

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

Malformed JSON, non-object requests, invalid params, and bad tool arguments return standard JSON-RPC or tool errors without dropping the stdio session.

---

## Compatibility

Handshk adds an `archived_refs` table and a `live_tasks` view automatically.
Archived tasks referenced by messages, decisions, dependencies or reviews
remain in SQLite to preserve links. Live board queries exclude them.

- **Scoped acknowledgments:** `inbox --ack` and `handshk_inbox(ack=true)` require `recipient` (`--for`) or explicit `message_ids` (`--ids`). In the interactive board, `a` inside Mailbox acknowledges only the selected message.
- **Guarded closures:** `close` rejects tasks with open blockers or tasks already marked `done`, preserving the first summary, files, and commit SHA.
- **Crash-safe archival:** `.handshk/archive.jsonl` writes via temp file + `fsync` + atomic replace with `(type, id)` deduplication on retry. Closed tasks with unread mail stay in the DB to preserve `task_id` context.
- **Safe installers:** `setup`, `postinstall.js`, and `install.sh` only replace symlinks pointing to the managed HANDSHK target; unrelated files, directories, and symlinks are skipped and reported.
- **Headless Python:** `curses` loads only for the interactive board.
- **Rollback.** Switch to Manual before downgrading. Older clients may display archived references as live tasks. Back up the database and archive together before downgrading and avoid running older archive commands on the upgraded board.

---

## Architecture & Development

```text
handshk/
  store.py        # SQLite (WAL) task graph, BEGIN IMMEDIATE transactions, FTS5/LIKE, archive
  git_ctx.py      # Bounded staged, unstaged, and untracked git diff summary
  board.py        # Shared vertical lane layout and terminal cell sizing
  ui.py           # TTY-aware static Kanban board and compact formatters
  tui.py          # Lazy-loaded curses Kanban TUI with per-column scrolling
  cli.py          # Argument parser, doctor, and conflict-safe setup
  mcp_server.py   # Validated stdio JSON-RPC 2.0 MCP server
bin/handshk.js    # Node launcher for npm packaging
scripts/postinstall.js  # Conflict-safe skill auto-linking on npm install
skills/handshk/SKILL.md # Reusable agent skill definition
```

```bash
npm test
# or directly:
python3 -m unittest discover -s tests -v
```

## License

MIT

## Share a board across Git worktrees

From the root of a second local worktree with no board, run
`handshk init --share-from /absolute/path/to/main-checkout`. Both roots must
belong to the same Git repository. This creates a file symlink at
`.handshk/state.db` and refuses to replace existing data. Keep that directory
ignored in Git. Use a local filesystem with symlink support.

Tasks, claims, mail and the archive live together in the source checkout.
Each worktree keeps its own Git diff and closing commit. Start MCP in the
worktree you edit, or pass its path to `handshk mcp --root`.
Keep the source checkout in place. To detach, stop clients in the linked
checkout, verify that its `.handshk/state.db` is a symlink, and unlink only
that symlink. Run `handshk init` there for an independent empty board.

### Plan parallel edits

```sh
handshk add "Fix parser" --files src/parser.py,tests/test_parser.py
handshk claim hs-1 --as codex --files src/parser.py
handshk show hs-1
```

Use exact, case-sensitive repository-relative paths without commas. MCP
`handshk_add` and `handshk_claim` accept a `files` array. Claiming preserves
the plan unless you supply a replacement. CLI, TUI and MCP warn about paths
shared with active tasks. Claims still succeed. Undeclared edits, aliases and
semantic conflicts can go undetected. Use `close --files` for actual changes.

The board adds a `claim_context` table automatically. A claim captures its
branch and starting commit when available. Retrying keeps that snapshot,
release clears it, and close records the finishing commit as before. Older
clients ignore the extra table. Use the same version across worktrees to keep
claim metadata and archives consistent.

## Monitor local projects

```sh
handshk dashboard
handshk dashboard . ../another-project --watch
handshk dashboard . ../another-project --json
```

The dashboard reads each distinct board once per refresh, without claiming
tasks or acknowledging mail. It groups task IDs by source project. Watch mode
redraws every two seconds in a terminal until Ctrl+C. Use `--limit 5` to trim
each section. Counts cover the entire current board. JSON returns the full
active, blocked, ready and unread review lists. Both views show up to three
recent completions. Archived records are outside these counts.

- Active rows show the owner, starting Git context when available and last
  task update in UTC. This timestamp cannot establish whether an agent is online.
- Unread reviews show message previews. Reading a message removes it from this
  list regardless of the review outcome.
- Waiting rows identify outstanding blocker IDs.
- Ready tasks marked **disjoint** form a suggested parallel batch. In queue
  order, each plan must avoid declared active files and previously selected
  plans. Missing paths stay unknown. Check for dependencies outside the board.
