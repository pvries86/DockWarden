#!/bin/bash
export HOME="${CLAUDE_HOME:-$DATA_DIR/home}"
mkdir -p "$HOME" || { echo "the data folder must be writable for user 1000: sudo chown 1000:1000 <data folder>"; exit 1; }
exec python -m dockwarden "$@"
