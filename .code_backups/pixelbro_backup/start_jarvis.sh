#!/usr/bin/env zsh
set -e

cd "$(dirname "$0")"

# Enable Ollama Flash Attention & 8-bit KV Cache Quantization (from XDA llama.cpp article)
export OLLAMA_FLASH_ATTENTION=1
export OLLAMA_KV_CACHE_TYPE=q8_0
export JARVIS_SUPERVISED=1

rm -f .jarvis_poweroff
CHILD_PID=""

cleanup_supervisor() {
  touch .jarvis_poweroff
  if [[ -n "$CHILD_PID" ]]; then
    kill -TERM "$CHILD_PID" 2>/dev/null || true
  fi
  exit 0
}
trap cleanup_supervisor INT TERM

echo "========================================================"
echo "  J.A.R.V.I.S. // M1 PRO 32GB NEURAL ORCHESTRATOR"
echo "  Host (this Mac): http://127.0.0.1:6969"
echo "  Remote devices:  https://jarvis-ddt.duckdns.org:6969  (typing just the domain redirects there)"
echo "========================================================"

# backend.serve runs loopback HTTP for this Mac plus HTTPS on the LAN IP for remote devices, with the
# same hardening as before (tiny WebSocket frames, no server banner, short keep-alive, bounded headers).
# Supervised loop automatically respawns on Host Restart requests and after network address changes.
while true; do
  ./.venv/bin/python -m backend.serve &
  CHILD_PID=$!
  wait "$CHILD_PID" || true
  CHILD_PID=""

  if [[ -f .jarvis_poweroff ]]; then
    rm -f .jarvis_poweroff
    echo "J.A.R.V.I.S. server powered off."
    break
  fi

  echo "🔄 Restarting J.A.R.V.I.S. server process..."
  sleep 0.35
done
