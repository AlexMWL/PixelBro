#!/usr/bin/env zsh
# PixelBro supervisor: runs the server and starts it again after a Restart from the app or a crash.
# Normally launchd runs this (~/Library/LaunchAgents/com.pixelbro.server.plist, managed with the pixelbro command), so the
# server keeps running whether or not a browser window or Terminal is open, and starts again after a reboot.
set -e

cd "$(dirname "$0")"

# Under launchd (no terminal) the script writes its own log: launchd itself may not open files in Desktop
[[ -t 1 ]] || exec >> logs/server.log 2>&1

export OLLAMA_FLASH_ATTENTION=1
export OLLAMA_KV_CACHE_TYPE=q8_0
export PIXELBRO_SUPERVISED=1

# One server at a time: if another supervisor already serves PixelBro, don't fight it for the port
if lsof -nP -iTCP:6969 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "PixelBro is already running. Use: pixelbro status / logs / restart / stop."
  exit 0
fi

rm -f .pixelbro_poweroff .jarvis_poweroff
CHILD_PID=""

cleanup_supervisor() {
  touch .pixelbro_poweroff
  if [[ -n "$CHILD_PID" ]]; then
    kill -TERM "$CHILD_PID" 2>/dev/null || true
  fi
  exit 0
}
trap cleanup_supervisor INT TERM

echo "========================================================"
echo "  PixelBro // M1 PRO 32GB NEURAL ORCHESTRATOR  ($(date '+%Y-%m-%d %H:%M'))"
echo "  Host (this Mac): http://127.0.0.1:6969"
echo "  Remote devices:  https://pixelbro.duckdns.org:6969  (typing just the domain redirects there)"
echo "========================================================"

# backend.serve runs loopback HTTP for this Mac plus HTTPS on the LAN IP for remote devices. The loop respawns
# it after a Restart from the app or a network address change; Power off in the app ends the loop.
while true; do
  ./.venv/bin/python -m backend.serve &
  CHILD_PID=$!
  wait "$CHILD_PID" || true
  CHILD_PID=""

  if [[ -f .pixelbro_poweroff ]]; then
    rm -f .pixelbro_poweroff .jarvis_poweroff
    echo "PixelBro server powered off."
    break
  fi

  echo "🔄 Restarting PixelBro server process..."
  sleep 0.35
done
