#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENTRY="$REPO_DIR/handshk.py"
SKILL_SRC="$REPO_DIR/skills/handshk"
BIN_DIR="${HANDSHK_BIN_DIR:-$HOME/.local/bin}"

safe_link() {
  local src="$1"
  local dest="$2"
  local label="$3"
  if [[ -L "$dest" ]]; then
    local current
    current="$(readlink "$dest")"
    if [[ "$current" != "$src" ]]; then
      echo "Conflict skipped ($label): $dest points to unrelated target $current" >&2
      return 0
    fi
    ln -sfn "$src" "$dest"
    echo "Linked $label: $dest"
    return 0
  fi
  if [[ -e "$dest" ]]; then
    local kind="file"
    [[ -d "$dest" ]] && kind="directory"
    echo "Conflict skipped ($label): $dest already exists as a $kind" >&2
    return 0
  fi
  ln -s "$src" "$dest"
  echo "Linked $label: $dest"
}

chmod +x "$ENTRY"
mkdir -p "$BIN_DIR"
safe_link "$ENTRY" "$BIN_DIR/handshk" "CLI"
safe_link "$ENTRY" "$BIN_DIR/handshake" "CLI"

link_skill() {
  local target_dir="$1"
  mkdir -p "$target_dir"
  safe_link "$SKILL_SRC" "$target_dir/handshk" "skill"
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
if [[ -L "$BIN_DIR/handshk" && "$(readlink "$BIN_DIR/handshk")" == "$ENTRY" ]]; then
  "$BIN_DIR/handshk" doctor
else
  python3 "$ENTRY" doctor
fi
