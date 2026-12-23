#!/bin/bash
# Claude Code is not part of the image (it has its own licence); it is downloaded from Anthropic into the data folder.
export HOME="${CLAUDE_HOME:-$DATA_DIR/home}"
mkdir -p "$HOME" || { echo "the data folder must be writable for user 1000: sudo chown 1000:1000 <data folder>"; exit 1; }
if [ -z "$CLAUDE_CODE_OAUTH_TOKEN$ANTHROPIC_API_KEY" ]; then
  echo "Claude is not set up: everything works, except judging errors"
elif [ -z "$CLAUDE_BIN" ] && [ ! -x "$HOME/.local/bin/claude" ]; then
  echo "downloading Claude Code (first start only)"
  curl -fsSL --max-time 60 https://claude.ai/install.sh -o /tmp/install.sh && timeout 300 bash /tmp/install.sh >/dev/null \
    || echo "download failed; alerts work, analyses do not"
  rm -f /tmp/install.sh
fi
exec python -m dockwarden "$@"
