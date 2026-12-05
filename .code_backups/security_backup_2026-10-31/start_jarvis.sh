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
echo "  Web UI:     http://127.0.0.1:8000"
echo "  iOS API:    http://0.0.0.0:8000/api/v1/chat"
echo "========================================================"

# Hardening flags for the public port: tiny WebSocket frames, no server banner, short keep-alive,
# bounded HTTP header size. Supervised loop automatically respawns on Host Restart requests.
while true; do
  ./.venv/bin/uvicorn backend.main:app --host 0.0.0.0 --port 8000 \
    --ws-max-size 65536 \
    --no-server-header \
    --timeout-keep-alive 10 \
    --h11-max-incomplete-event-size 16384 &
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
