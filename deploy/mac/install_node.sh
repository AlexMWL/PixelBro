#!/usr/bin/env zsh
# Turns this Mac from "the PixelBro server" into "the Mac node" for the brain on the VPS.
# Run on the Mac AFTER migrate_to_vps.sh has started the brain:   deploy/mac/install_node.sh
#
#   - stops the Mac's PixelBro server and switches off its auto-start (the plist is kept, renamed, for rollback)
#   - installs com.pixelbro.node (starts at login, restarts if it crashes), which serves this Mac's models to the
#     brain over Tailscale and keeps http://127.0.0.1:6969 working as the Host (forwarded to the brain)
#   - prints the pairing code to give the brain (see deploy/README.md, step 5)
# Undo everything with deploy/mac/rollback_to_mac.sh.
set -e
PROJECT="${0:A:h:h:h}"
AGENTS="$HOME/Library/LaunchAgents"
DOMAIN="gui/$(id -u)"
SERVER_PLIST="$AGENTS/com.pixelbro.server.plist"
NODE_PLIST="$AGENTS/com.pixelbro.node.plist"
cd "$PROJECT"

TS_IP="$(./.venv/bin/python -c 'from backend.cluster import tailnet_ip; print(tailnet_ip())')"
[[ -n "$TS_IP" ]] || { echo "Tailscale isn't connected on this Mac. Install it (tailscale.com/download), log in, then run this again."; exit 1; }

echo "==> Stopping the Mac's PixelBro server (the brain on the VPS takes over)"
if launchctl print "$DOMAIN/com.pixelbro.server" >/dev/null 2>&1; then
  touch .pixelbro_poweroff
  launchctl bootout "$DOMAIN/com.pixelbro.server" 2>/dev/null || true
fi
pkill -TERM -f -- "-m backend.serve" 2>/dev/null || true
[[ -f "$SERVER_PLIST" ]] && mv "$SERVER_PLIST" "$SERVER_PLIST.disabled"
for i in {1..20}; do lsof -nP -iTCP:6969 -sTCP:LISTEN >/dev/null 2>&1 || break; sleep 1; done

echo "==> Installing the Mac node"
chmod +x start_node.sh
./.venv/bin/python -m backend.node_server init --name "$(scutil --get ComputerName 2>/dev/null | cut -c1-40 || echo Mac)" >/dev/null
cat > "$NODE_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.pixelbro.node</string>
  <!-- PixelBro Mac node: this Mac's models for the PixelBro brain on the VPS (backend/node_server.py).
       Remove with deploy/mac/rollback_to_mac.sh. -->
  <key>ProgramArguments</key>
  <array><string>/bin/zsh</string><string>$PROJECT/start_node.sh</string></array>
  <key>WorkingDirectory</key><string>$PROJECT</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/Library/Frameworks/Python.framework/Versions/3.15/bin:/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>HOMEBREW_PREFIX</key><string>/opt/homebrew</string>
    <key>LANG</key><string>en_US.UTF-8</string>
    <key>OLLAMA_NUM_PARALLEL</key><string>2</string>
    <key>PIXELBRO_DATA_DIR</key><string>$HOME/Library/Application Support/PixelBro</string>
    <key>PIXELBRO_NODE_DIR</key><string>$HOME/Library/Application Support/PixelBro/node</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Interactive</string>
</dict>
</plist>
EOF
launchctl bootstrap "$DOMAIN" "$NODE_PLIST" 2>/dev/null || launchctl kickstart -k "$DOMAIN/com.pixelbro.node"
sleep 5

echo
./.venv/bin/python -m backend.node_server status
cat <<EOF

The Mac node is running at https://$TS_IP:6972 (log: logs/node.log).
Pair it from the VPS (over SSH):
  ssh root@VPS 'cd /opt/pixelbro && sudo -u pixelbro .venv/bin/python -m backend.cluster pair $TS_IP <the code above>'
Then this Mac's browser at http://127.0.0.1:6969 is the Host again, now served by the VPS.
EOF
