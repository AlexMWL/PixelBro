#!/usr/bin/env zsh
# Puts PixelBro back on the Mac (undoes install_node.sh). Run on the Mac:   deploy/mac/rollback_to_mac.sh [root@vps]
#   - stops the brain on the VPS first (if you pass its SSH address), so the two never both update DuckDNS
#   - optionally copies the VPS database back here (asked; the Mac's copy is older than the VPS's)
#   - removes the Mac node and starts the Mac's own server again; DuckDNS points back here within 5 minutes
set -e
PROJECT="${0:A:h:h:h}"
AGENTS="$HOME/Library/LaunchAgents"
DOMAIN="gui/$(id -u)"
VPS="${1:-}"
cd "$PROJECT"

if [[ -n "$VPS" ]]; then
  echo "==> Stopping the brain on $VPS"
  ssh "$VPS" "systemctl stop pixelbro && systemctl disable pixelbro" || { echo "Couldn't stop it; stop it by hand before continuing."; exit 1; }
  read "ans?Copy the VPS database back to this Mac (newer chats since the move)? [y/N] "
  if [[ "$ans" == [yY]* ]]; then
    stamp=$(date +%Y%m%d-%H%M%S)
    mkdir -p backups/db && chmod 700 backups backups/db
    cp -p pixelbro_data.db "backups/db/pre-rollback-$stamp.db"
    ssh "$VPS" "cd /opt/pixelbro && sudo -u pixelbro sqlite3 pixelbro_data.db \".backup /opt/pixelbro/.rollback.db\""
    rsync -a --chmod=F600 "$VPS:/opt/pixelbro/.rollback.db" pixelbro_data.db
    ssh "$VPS" "rm -f /opt/pixelbro/.rollback.db"
    rsync -a "$VPS:/opt/pixelbro/static/generated" "$VPS:/opt/pixelbro/static/generated_audio" \
          "$VPS:/opt/pixelbro/static/generated_video" "$VPS:/opt/pixelbro/static/generated_ai" static/
    rsync -a "$VPS:/opt/pixelbro/library/" library/
    echo "    Database and media copied back (the old one is in backups/db/pre-rollback-$stamp.db)."
  fi
fi

echo "==> Removing the Mac node"
launchctl bootout "$DOMAIN/com.pixelbro.node" 2>/dev/null || true
rm -f "$AGENTS/com.pixelbro.node.plist"

echo "==> Starting the Mac's own server again"
[[ -f "$AGENTS/com.pixelbro.server.plist.disabled" ]] && mv "$AGENTS/com.pixelbro.server.plist.disabled" "$AGENTS/com.pixelbro.server.plist"
rm -f .pixelbro_poweroff
./pixelbro.sh start
echo "PixelBro runs on the Mac again. DuckDNS follows within 5 minutes (the server updates it)."
