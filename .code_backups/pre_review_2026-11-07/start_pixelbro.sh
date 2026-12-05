#!/usr/bin/env zsh
set -e

cd "$(dirname "$0")"

# Enable Ollama Flash Attention & 8-bit KV Cache Quantization (from XDA llama.cpp article)
export OLLAMA_FLASH_ATTENTION=1
export OLLAMA_KV_CACHE_TYPE=q8_0
export PIXELBRO_SUPERVISED=1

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
echo "  PixelBro // M1 PRO 32GB NEURAL ORCHESTRATOR"
echo "  Host (this Mac): http://127.0.0.1:6969"
echo "  Remote devices:  https://pixelbro.duckdns.org:6969  (typing just the domain redirects there)"
echo "========================================================"

# backend.serve runs loopback HTTP for this Mac plus HTTPS on the LAN IP for remote devices, with the
# same hardening as before (tiny WebSocket frames, no server banner, short keep-alive, bounded headers).
# Supervised loop automatically respawns on Host Restart requests and after network address changes.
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
