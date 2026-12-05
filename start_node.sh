#!/usr/bin/env zsh
# PixelBro Mac node (backend/node_server.py): this Mac's models for the PixelBro brain on the server.
# launchd runs this (~/Library/LaunchAgents/com.pixelbro.node.plist, installed by deploy/mac/install_node.sh).
set -e
cd "$(dirname "$0")"

# Under launchd (no terminal) the script writes its own log: launchd itself may not open files in Desktop
[[ -t 1 ]] || exec >> logs/node.log 2>&1

export OLLAMA_FLASH_ATTENTION=1
export OLLAMA_KV_CACHE_TYPE=q8_0

# Wait for Tailscale (after a reboot it can take a little while to get its address)
for i in {1..60}; do
  ./.venv/bin/python -c "from backend.cluster import tailnet_ip; import sys; sys.exit(0 if tailnet_ip() else 1)" && break
  sleep 5
done

echo "==== PixelBro Mac node starting $(date '+%Y-%m-%d %H:%M') ===="
exec ./.venv/bin/python -m backend.node_server run
