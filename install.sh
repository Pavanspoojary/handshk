#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENTRY="$REPO_DIR/handshk.py"
SKILL_SRC="$REPO_DIR/skills/handshk"
BIN_DIR="${HANDSHK_BIN_DIR:-$HOME/.local/bin}"

chmod +x "$ENTRY"
mkdir -p "$BIN_DIR"
ln -sfn "$ENTRY" "$BIN_DIR/handshk"
ln -sfn "$ENTRY" "$BIN_DIR/handshake"

echo "Linked CLI: $BIN_DIR/handshk and $BIN_DIR/handshake"

link_skill() {
  local target_dir="$1"
  mkdir -p "$target_dir"
  ln -sfn "$SKILL_SRC" "$target_dir/handshk"
  echo "Linked skill: $target_dir/handshk"
}

# Always install into the universal agents directory.
link_skill "$HOME/.agents/skills"

# Install for each detected coding agent home.
for agent_dir in \
  ".claude" \
  ".codex" \
  ".gemini" \
  ".gemini/config" \
  ".gemini/antigravity" \
  ".cursor" \
  ".config/opencode" \
  ".copilot" \
  ".codeium/windsurf" \
  ".windsurf" \
  ".cline" \
  ".roo" \
  ".kiro" \
  ".trae" \
  ".qwen" \
  ".continue" \
  ".codebuddy" \
  ".commandcode" \
  ".zencoder" \
  ".aider-desk" \
  ".config/goose" \
  ".augment" \
  ".junie" \
  ".factory" \
  ".config/amp" \
  ".kilocode"; do
  [[ -d "$HOME/$agent_dir" ]] && link_skill "$HOME/$agent_dir/skills"
done

# Optional --init initializes .handshk/state.db in the caller's working directory.
if [[ "${1:-}" == "--init" ]]; then
  "$BIN_DIR/handshk" init
fi

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *)
    echo "Note: add $BIN_DIR to your PATH:"
    echo "  export PATH=\"$BIN_DIR:\$PATH\""
    ;;
esac

echo ""
"$BIN_DIR/handshk" doctor
