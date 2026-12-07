#!/usr/bin/env bash
# PixelBro Worker for Linux: installs, sets up and joins the Pixel Network in one go (the Linux twin of
# install.ps1 + setup.ps1). Made for Ubuntu/Debian; an NVIDIA GPU gets pictures and songs, a PC without one joins as a
# text-only helper. Run it from the unpacked folder that PixelBro's
# server made for you (Network › Add a device › Linux PC), as your normal user (it asks for sudo where needed):
#
#   cd PixelBroWorker && ./install_linux.sh
#
# Installs, for this user (folder ~/.local/share/PixelBroWorker), what THIS PC's hardware can run (tiers.py profiles
# the GPU, memory and free disk first and picks the models):
#   - uv (Python manager) and a private Python 3.12; PyTorch 2.7.1 for CUDA 12.8 (or the CPU build), diffusers
#   - picture models for its tier (SDXL Turbo + the editing ControlNet on 8 GB+ cards, SD Turbo on 4-7 GB cards)
#   - ACE-Step 1.5 with the song models for its tier (XL on 16 GB+ cards; none without a GPU)
#   - Ollama (system service) and text models sized for it (14B / 7-8B / 3-4B / 1.5-3B)
#   - Tailscale (how the server reaches this PC), a systemd user service that starts at boot, and a firewall rule
#     that only lets the worker's port in over Tailscale (when ufw is on)
# Safe to run again (repairs or updates; finished steps are skipped). Updates afterwards come from the server, signed
# with its key (pinned here from update_key.pub). Options: --skip-music --skip-image-model --skip-ollama-models
# --name NAME --dir DIR
set -euo pipefail

INSTALL_DIR="${HOME}/.local/share/PixelBroWorker"
NAME=""
SKIP_MUSIC=0; SKIP_IMAGE=0; SKIP_OLLAMA=0
PORT=6971
TORCH_VERSION="2.7.1"
TORCH_INDEX="https://download.pytorch.org/whl/cu128"
ACE_COMMIT="ca1e85fe9430179831e6bc6be790c332190a3866"   # the ACE-Step version the rest of PixelBro uses
while [[ $# -gt 0 ]]; do
  case "$1" in
    --skip-music) SKIP_MUSIC=1 ;;
    --skip-image-model) SKIP_IMAGE=1 ;;
    --skip-ollama-models) SKIP_OLLAMA=1 ;;
    --name) NAME="$2"; shift ;;
    --dir) INSTALL_DIR="$2"; shift ;;
    *) echo "Unknown option: $1"; exit 2 ;;
  esac
  shift
done

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP="$INSTALL_DIR/app"; VENV="$INSTALL_DIR/venv"; PY="$VENV/bin/python"; ACE="$INSTALL_DIR/ACE-Step-1.5"
step() { printf '\n\033[1;36m==> %s\033[0m\n' "$1"; }
ok() { printf '    \033[32m%s\033[0m\n' "$1"; }
note() { printf '    \033[33m%s\033[0m\n' "$1"; }
die() { printf '\n\033[31mStopped: %s\033[0m\n' "$1"; exit 1; }
worker() { (cd "$APP" && "$PY" -m pixelbro_worker "$@"); }

[[ $EUID -ne 0 ]] || die "Run this as your normal user, not root (it asks for sudo where it needs it)."
JOIN_FILE="$HERE/join.json"
if [[ -z "$NAME" ]]; then
  NAME="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("name") or "")' "$JOIN_FILE" 2>/dev/null || true)"
  [[ -n "$NAME" ]] || NAME="$(hostname -s)"
fi
echo "PixelBro Worker for Linux · folder $INSTALL_DIR · name '$NAME'"

# ---------------------------------------------------------------- 1. This PC
step "Checking this PC"
[[ "$(uname -m)" == "x86_64" ]] || die "A 64-bit x86 PC is needed (this is $(uname -m))."
GPU_LINE="$(nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader,nounits 2>/dev/null | head -1 || true)"
if [[ -n "$GPU_LINE" ]]; then
  IFS=',' read -r GPU_NAME VRAM_MB DRIVER <<<"$GPU_LINE"
  GPU_NAME="$(echo "$GPU_NAME" | xargs)"; DRIVER="$(echo "$DRIVER" | xargs)"
  ok "$GPU_NAME, $((VRAM_MB / 1024)) GB, driver $DRIVER"
  if [[ "$GPU_NAME" == *"RTX 50"* && "${DRIVER%%.*}" -lt 570 ]]; then
    die "RTX 50-series GPUs need NVIDIA driver 570 or newer (this PC has $DRIVER)."
  fi
else
  note "No NVIDIA GPU found: this PC joins as a text-only helper (backup chat). With an NVIDIA GPU, install its driver (sudo ubuntu-drivers install), reboot and run this again to get pictures and songs too."
fi
mkdir -p "$INSTALL_DIR"
# This PC's tier (standard-library Python: runs before anything is installed) decides the downloads below
command -v python3 >/dev/null || sudo apt-get install -y -q python3 >/dev/null
PLAN="$(python3 "$HERE/worker/pixelbro_worker/tiers.py" plan --format=shell "--dir=$INSTALL_DIR" || true)"
eval "$PLAN"
[[ "${TIER_OK:-0}" == 1 ]] || die "${TIER_WHY:-Could not profile this PC.}"
ok "$TIER_LABEL ($TIER): downloads about $DOWNLOAD_GB GB"
[[ -z "$DROPPED" ]] || note "Left out to fit the free space: $DROPPED. Free more space and run this again to add them."
[[ "$PLAN_FITS" == 1 ]] || die "Not enough free space even for the smallest set ($DOWNLOAD_GB GB + 5 GB spare)."
[[ ${#MUSIC_MODELS[@]} -gt 0 ]] || SKIP_MUSIC=1
[[ ${#IMAGE_MODELS[@]} -gt 0 ]] || SKIP_IMAGE=1
if [[ "$GPU_TORCH" == cuda ]]; then TORCH_LABEL="for CUDA 12.8 (about 3 GB the first time)"; else
  TORCH_INDEX="https://download.pytorch.org/whl/cpu"; TORCH_LABEL="(CPU build)"; fi
for tool in curl tar unzip; do
  command -v "$tool" >/dev/null || { note "Installing $tool"; sudo apt-get install -y -q "$tool" >/dev/null; }
done

# ---------------------------------------------------------------- 2. Tools: uv, Ollama, Tailscale
step "Installing tools (uv, Ollama, Tailscale)"
export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null; then
  curl -LsSf https://astral.sh/uv/install.sh | sh   # uv's official installer (docs.astral.sh/uv)
fi
command -v uv >/dev/null || die "Couldn't install uv."
ok "uv: $(command -v uv)"
if ! command -v ollama >/dev/null; then
  curl -fsSL https://ollama.com/install.sh | sh      # Ollama's official installer (a system service)
fi
command -v ollama >/dev/null || die "Couldn't install Ollama."
# Flash attention and an 8-bit context cache let a 7-8B model keep a longer conversation inside 8 GB
if [[ ! -f /etc/systemd/system/ollama.service.d/pixelbro.conf ]] && systemctl list-unit-files ollama.service >/dev/null 2>&1; then
  sudo mkdir -p /etc/systemd/system/ollama.service.d
  printf '[Service]\nEnvironment=OLLAMA_FLASH_ATTENTION=1\nEnvironment=OLLAMA_KV_CACHE_TYPE=q8_0\n' |
    sudo tee /etc/systemd/system/ollama.service.d/pixelbro.conf >/dev/null
  sudo systemctl daemon-reload && sudo systemctl restart ollama
fi
for _ in $(seq 1 30); do curl -fsS http://127.0.0.1:11434/api/version >/dev/null 2>&1 && break; sleep 2; done
ok "Ollama: $(command -v ollama)"
if ! command -v tailscale >/dev/null; then
  curl -fsSL https://tailscale.com/install.sh | sh   # Tailscale's official installer
fi
ok "Tailscale: $(command -v tailscale)"

# ---------------------------------------------------------------- 3. The worker
step "Installing the worker"
systemctl --user stop pixelbro-worker 2>/dev/null || true
mkdir -p "$APP" "$INSTALL_DIR/logs"
rm -rf "$APP/pixelbro_worker"
cp -R "$HERE/worker/pixelbro_worker" "$APP/"
find "$APP" -name __pycache__ -type d -prune -exec rm -rf {} +
cp "$HERE/worker/requirements.txt" "$INSTALL_DIR/requirements.txt"
# Remote updates: PixelBro's server signs each one; this pins its public key (from the folder the server made, so
# only someone at this PC can ever change it). Updates signed with any other key are refused.
if [[ -f "$HERE/update_key.pub" ]]; then
  cp "$HERE/update_key.pub" "$INSTALL_DIR/update_key.pub"
  ok "Remote updates from the server: on (its update key is pinned on this PC)."
fi
[[ -x "$PY" ]] || uv venv --python 3.12 "$VENV"
ok "PyTorch $TORCH_VERSION $TORCH_LABEL..."
uv pip install --python "$PY" "torch==$TORCH_VERSION" --index-url "$TORCH_INDEX"
uv pip install --python "$PY" -r "$HERE/worker/requirements.txt"
if [[ "$GPU_TORCH" == cuda ]]; then
  SELFTEST="$(worker selftest || true)"
  echo "$SELFTEST" | grep -q '"ok": *true' || die "PyTorch can't use the GPU ($SELFTEST). Update the NVIDIA driver, reboot, and run this again."
  ok "GPU check passed"
fi

# ---------------------------------------------------------------- 4. Image model
if [[ $SKIP_IMAGE -eq 0 ]]; then
  for IMAGE_MODEL in "${IMAGE_MODELS[@]}"; do
    step "Downloading the image model ($IMAGE_MODEL)"
    worker download-image "$IMAGE_MODEL" >/dev/null || die "Downloading $IMAGE_MODEL failed. Run this again to resume."
  done
  if [[ "$CONTROLNET" == 1 ]]; then
    step "Downloading the picture-editing ControlNet (about 2.5 GB)"
    worker download-controlnet >/dev/null || note "The ControlNet download failed; run this again later to retry."
  fi
fi

# ---------------------------------------------------------------- 5. Music: ACE-Step 1.5
if [[ $SKIP_MUSIC -eq 0 ]]; then
  step "Installing ACE-Step 1.5 (songs)"
  if [[ "$(cat "$ACE/.pixelbro-commit" 2>/dev/null)" != "$ACE_COMMIT" ]]; then
    TMP="$(mktemp -d)"
    curl -fL "https://github.com/ace-step/ACE-Step-1.5/archive/$ACE_COMMIT.tar.gz" | tar -xz -C "$TMP"
    [[ -d "$ACE/checkpoints" ]] && mv "$ACE/checkpoints" "$INSTALL_DIR/ace-checkpoints.keep"   # keep downloaded models
    rm -rf "$ACE" && mv "$TMP"/ACE-Step-1.5-* "$ACE" && rm -rf "$TMP"
    [[ -d "$INSTALL_DIR/ace-checkpoints.keep" ]] && mv "$INSTALL_DIR/ace-checkpoints.keep" "$ACE/checkpoints"
    echo "$ACE_COMMIT" >"$ACE/.pixelbro-commit"
  fi
  (cd "$ACE" && uv sync --frozen)
  export ACESTEP_PROJECT_ROOT="$ACE"
  ok "Downloading the music models for this tier (${MUSIC_MODELS[*]})..."
  "$ACE/.venv/bin/acestep-download"
  [[ -z "$PLANNER" ]] || "$ACE/.venv/bin/acestep-download" --model "$PLANNER" --skip-main
  for m in "${MUSIC_MODELS[@]}"; do
    [[ "$m" == acestep-v15-turbo ]] || "$ACE/.venv/bin/acestep-download" --model "$m" --skip-main
  done
fi

# ---------------------------------------------------------------- 6. Text models
if [[ $SKIP_OLLAMA -eq 0 ]]; then
  step "Downloading text models for Ollama"
  for m in "${OLLAMA_MODELS[@]}"; do ok "$m..."; ollama pull "$m"; done
fi

# ---------------------------------------------------------------- 7. Settings, firewall, start at boot
step "Settings, firewall and start at boot"
worker init --name "$NAME" --port "$PORT" >/dev/null
if command -v ufw >/dev/null && sudo ufw status | grep -q "Status: active"; then
  sudo ufw allow in on tailscale0 to any port "$PORT" proto tcp >/dev/null   # only over Tailscale
  ok "Firewall: port $PORT open over Tailscale only"
fi
mkdir -p "$HOME/.config/systemd/user"
cat >"$HOME/.config/systemd/user/pixelbro-worker.service" <<EOF
[Unit]
Description=PixelBro Worker (GPU helper for PixelBro's server)
After=network-online.target

[Service]
WorkingDirectory=$APP
ExecStart=$PY -m pixelbro_worker supervise
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now pixelbro-worker >/dev/null
sudo loginctl enable-linger "$USER"   # keeps it running when nobody is logged in, and starts it at boot
cat >"$HOME/.local/bin/pixelbro-worker" <<EOF
#!/usr/bin/env bash
cd "$APP" && exec "$PY" -m pixelbro_worker "\$@"
EOF
chmod +x "$HOME/.local/bin/pixelbro-worker"
ok "Running. Commands: pixelbro-worker status | pause | resume  (logs: journalctl --user -u pixelbro-worker)"

# ---------------------------------------------------------------- 8. Join the Pixel Network
if [[ -f "$JOIN_FILE" ]]; then
  step "Joining the Pixel Network"
  if ! tailscale ip -4 >/dev/null 2>&1; then
    AUTHKEY="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("tailscale_authkey") or "")' "$JOIN_FILE")"
    if [[ -n "$AUTHKEY" ]]; then
      sudo tailscale up --authkey "$AUTHKEY" --hostname "$(hostname -s | tr 'A-Z' 'a-z')"
    else
      note "Log this PC into your Tailscale account (open the link below), then it joins by itself."
      sudo tailscale up --hostname "$(hostname -s | tr 'A-Z' 'a-z')"
    fi
  fi
  for _ in $(seq 1 30); do curl -fsSk "https://127.0.0.1:$PORT/v1/health" >/dev/null 2>&1 && break; sleep 2; done
  RES="$(worker join "$JOIN_FILE" || true)"
  if echo "$RES" | grep -q '"ok": *true'; then
    rm -f "$JOIN_FILE"   # one-time token: used up
    printf '\n\033[1;32m  This PC joined the Pixel Network. PixelBro'"'"'s server can use it now.\033[0m\n\n'
    exit 0
  fi
  note "Couldn't join automatically: $RES"
  note "Pair it by hand instead: run 'pixelbro-worker status' for its address and pairing code."
fi
echo "Install finished."
