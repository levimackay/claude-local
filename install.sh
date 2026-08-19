#!/usr/bin/env bash
# Install claude-local into this machine's home directory.
# Safe to re-run: it never touches session state that already exists.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CFG="$HOME/.claude-local"
BIN="$HOME/.local/bin"

mkdir -p "$CFG" "$BIN"

ln -sf "$REPO/bin/claude-local" "$BIN/claude-local"
ln -sf "$REPO/bin/claude-local-session" "$BIN/claude-local-session"
ln -sf "$REPO/bin/claude-local-mobile-setup" "$BIN/claude-local-mobile-setup"
ln -sf "$REPO/bin/claude-local-router" "$BIN/claude-local-router"
ln -sf "$REPO/bin/claude-local-router-stop" "$BIN/claude-local-router-stop"
ln -sf "$REPO/bin/claude-local-doctor" "$BIN/claude-local-doctor"

# Plain `cp -n` exits non-zero on BSD/macOS cp when the destination already
# exists (GNU cp exits 0). Under `set -e` that made this script fail on
# every re-run once the config files existed. Test for existence instead so
# re-running install.sh is actually a no-op, as the comment above promises.
[[ -e "$CFG/settings.json"  ]] || cp "$REPO/config/settings.json"  "$CFG/settings.json"
[[ -e "$CFG/empty-mcp.json" ]] || cp "$REPO/config/empty-mcp.json" "$CFG/empty-mcp.json"

echo "installed:"
echo "  $BIN/claude-local -> $REPO/bin/claude-local"
echo "  $BIN/claude-local-session -> $REPO/bin/claude-local-session"
echo "  $BIN/claude-local-mobile-setup -> $REPO/bin/claude-local-mobile-setup"
echo "  $BIN/claude-local-router -> $REPO/bin/claude-local-router"
echo "  $BIN/claude-local-router-stop -> $REPO/bin/claude-local-router-stop"
echo "  $BIN/claude-local-doctor -> $REPO/bin/claude-local-doctor"
echo "  $CFG/{settings,empty-mcp}.json  (existing files left alone)"
echo
case ":$PATH:" in
  *":$BIN:"*) ;;
  *) echo "warning: $BIN is not on PATH" ;;
esac

# Bring the rest of the profile (CLAUDE.md, agents, commands, skills,
# merged settings, curated plugins) up to date. sync-profile is itself
# idempotent, so this is safe to run on every install.sh invocation.
if [[ -x "$REPO/bin/sync-profile" ]]; then
  echo
  "$REPO/bin/sync-profile"
fi
