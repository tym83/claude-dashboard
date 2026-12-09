#!/bin/sh
# Run the dashboard at login and keep it alive: http://127.0.0.1:7733
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
label=local.claude-dashboard
plist="$HOME/Library/LaunchAgents/$label.plist"
python=$(command -v python3)
mkdir -p "$HOME/.claude-dashboard" "$HOME/Library/LaunchAgents"
# Settings exported in this shell (CLAUDE_DASH_*) go into the agent, so the panel keeps them after login.
extra=$(env | grep '^CLAUDE_DASH_' | while IFS='=' read -r k v; do
  v=$(printf '%s' "$v" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g')
  printf '<key>%s</key><string>%s</string>' "$k" "$v"
done)
cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key><array><string>$python</string><string>$here/server.py</string></array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>$extra</dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$HOME/.claude-dashboard/server.log</string>
  <key>StandardErrorPath</key><string>$HOME/.claude-dashboard/server.log</string>
</dict>
</plist>
PLIST
launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$plist"
echo "Dashboard: http://127.0.0.1:7733"
