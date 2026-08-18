#!/usr/bin/env bash
# Install claude-local into this machine's home directory.
# Safe to re-run: it never touches session state that already exists.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CFG="$HOME/.claude-local"
BIN="$HOME/.local/bin"

mkdir -p "$CFG" "$BIN"

ln -sf "$REPO/bin/claude-local" "$BIN/claude-local"
cp -n "$REPO/config/settings.json"  "$CFG/settings.json"
cp -n "$REPO/config/empty-mcp.json" "$CFG/empty-mcp.json"

echo "installed:"
echo "  $BIN/claude-local -> $REPO/bin/claude-local"
echo "  $CFG/{settings,empty-mcp}.json  (existing files left alone)"
echo
case ":$PATH:" in
  *":$BIN:"*) ;;
  *) echo "warning: $BIN is not on PATH" ;;
esac
