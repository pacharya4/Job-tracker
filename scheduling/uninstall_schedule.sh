#!/usr/bin/env bash
set -euo pipefail

PLIST_DEST="$HOME/Library/LaunchAgents/com.jobtracker.sync.plist"

if [ -f "$PLIST_DEST" ]; then
    launchctl bootout "gui/$(id -u)" "$PLIST_DEST" 2>/dev/null || launchctl unload "$PLIST_DEST" 2>/dev/null || true
    rm -f "$PLIST_DEST"
    echo "✓ Unloaded and removed com.jobtracker.sync"
else
    echo "No installed schedule found at $PLIST_DEST"
fi
