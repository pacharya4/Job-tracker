#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PLIST_SRC="$SCRIPT_DIR/com.jobtracker.sync.plist"
LAUNCH_AGENTS_DIR="$HOME/Library/LaunchAgents"
PLIST_DEST="$LAUNCH_AGENTS_DIR/com.jobtracker.sync.plist"

mkdir -p "$PROJECT_DIR/logs"
mkdir -p "$LAUNCH_AGENTS_DIR"

# Validate plist syntax before installing
plutil -lint "$PLIST_SRC"

cp "$PLIST_SRC" "$PLIST_DEST"

# Unload if already loaded (ignore error if not currently loaded)
launchctl bootout "gui/$(id -u)" "$PLIST_DEST" 2>/dev/null || launchctl unload "$PLIST_DEST" 2>/dev/null || true

# Load the schedule
launchctl bootstrap "gui/$(id -u)" "$PLIST_DEST" 2>/dev/null || launchctl load "$PLIST_DEST"

echo "✓ Installed and loaded com.jobtracker.sync (runs every 15 minutes)"
echo "  Plist: $PLIST_DEST"
echo "  Logs:  $PROJECT_DIR/logs/sync.log"
