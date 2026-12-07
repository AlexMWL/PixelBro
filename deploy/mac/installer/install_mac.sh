#!/bin/zsh
# PixelBro Mac node installer: turns an Apple Silicon Mac into a Pixel Network device in one go, without copying
# PixelBro's folder over. Made by PixelBro's server (Network › Add a device › Mac) with a one-time join token inside.
#
#   cd PixelBroNode-installer && zsh install_mac.sh        (or double-click "Install PixelBro Node.command")
#
# What it does, for this user (folder ~/PixelBroNode):
#   1. profiles this Mac (chip, unified memory, free disk) and picks its tier: tiers.py decides which models it gets
#      (48 GB+: everything with the 4B song planner; 32 GB: video and XL songs; 16 GB: pictures, songs, 4-8B chat;
#      8 GB: small chat and quick pictures);
#   2. installs uv, a private Python, PixelBro's node code and its packages (pinned to the versions the server runs);
#   3. installs Ollama and Tailscale if they're missing (Tailscale asks for your password once, to install);
#   4. installs the song engine (ACE-Step, with PixelBro's memory patches) and the video engine (LTX) when the tier
#      has them, then downloads the tier's models (trimmed to fit the free disk space);
#   5. starts the node at login (launchd: com.pixelbro.node) and joins the Pixel Network with the token.
# Safe to run again (repairs or updates; finished downloads are kept). Options: --dir DIR, --plan (only show what this
# Mac would get), --skip-models, --no-service, --no-join.
set -euo pipefail

HERE="${0:A:h}"
DIR="$HOME/PixelBroNode"
PLAN_ONLY=0; SKIP_MODELS=0; NO_SERVICE=0; NO_JOIN=0
while (( $# )); do
  case "$1" in
    --dir) DIR="${2:A}"; shift ;;
    --plan) PLAN_ONLY=1 ;;
    --skip-models) SKIP_MODELS=1 ;;
    --no-service) NO_SERVICE=1 ;;
    --no-join) NO_JOIN=1 ;;
    *) print "Unknown option: $1"; exit 2 ;;
  esac
  shift
done

step() { print -P "\n%F{cyan}%B==> $1%b%f"; }
ok() { print -P "    %F{green}$1%f"; }
note() { print -P "    %F{yellow}$1%f"; }
die() { print -P "\n%F{red}Stopped: $1%f"; exit 1; }

PYVER="$(cat "$HERE/deploy/mac/installer/python-version")"
ACE_COMMIT="$(cat "$HERE/deploy/mac/installer/ace-commit")"
LTX_COMMIT="$(cat "$HERE/deploy/mac/installer/ltx-commit")"
JOIN_FILE="$HERE/join.json"
LABEL="com.pixelbro.node"
DOMAIN="gui/$(id -u)"

print "PixelBro Mac node installer · folder $DIR"

# ---------------------------------------------------------------- 1. This Mac
step "Checking this Mac"
[[ $EUID -ne 0 ]] || die "Run this as your normal user, not with sudo (it asks for your password where needed)."
[[ "$(uname -m)" == arm64 ]] || die "This is an Intel Mac. PixelBro's Mac engines need Apple Silicon (M1 or newer)."
MACOS_MAJOR="$(sw_vers -productVersion | cut -d. -f1)"
(( MACOS_MAJOR >= 14 )) || die "macOS 14 (Sonoma) or newer is needed (this Mac has $(sw_vers -productVersion))."
if (( ! PLAN_ONLY && ! NO_SERVICE )) && launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
  RUNNING_FROM="$(launchctl print "$DOMAIN/$LABEL" 2>/dev/null | awk '/working directory =/ {print $4}')"
  if [[ -n "$RUNNING_FROM" && "${RUNNING_FROM:A}" != "${DIR:A}" ]]; then
    die "This Mac already runs a PixelBro node from $RUNNING_FROM. One node per Mac."
  fi
fi
mkdir -p "$DIR"

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! command -v uv >/dev/null; then
  step "Installing uv (Python manager)"
  curl -LsSf https://astral.sh/uv/install.sh | sh   # uv's official installer (docs.astral.sh/uv)
fi
command -v uv >/dev/null || die "Couldn't install uv. Check the internet connection and run this again."
UV="$(command -v uv)"
"$UV" python install "$PYVER" >/dev/null 2>&1 || "$UV" python install "$PYVER"

step "Profiling this Mac"
PLAN="$("$UV" run --no-project --python "$PYVER" python "$HERE/legion_worker/worker/pixelbro_worker/tiers.py" plan --format=shell "--dir=$DIR" || true)"
eval "$PLAN"
[[ "${TIER_OK:-0}" == 1 ]] || die "${TIER_WHY:-Could not profile this Mac.}"
CHIP="$(sysctl -n machdep.cpu.brand_string)"; MEM_GB=$(( $(sysctl -n hw.memsize) / 1073741824 ))
ok "$CHIP, $MEM_GB GB unified memory -> tier: $TIER_LABEL"
ok "Pictures: ${IMAGE_MODELS[*]:-none} · Songs: ${MUSIC_MODELS[*]:-none} · Video: ${VIDEO_MODEL:-none}"
ok "Text models: ${OLLAMA_MODELS[*]:-none}"
ok "Downloads about $DOWNLOAD_GB GB"
[[ -z "$DROPPED" ]] || note "Left out to fit the free space: $DROPPED. Free more space and run this again to add them."
[[ "$PLAN_FITS" == 1 ]] || die "Not enough free space even for the smallest set ($DOWNLOAD_GB GB + 5 GB spare)."
(( PLAN_ONLY )) && { print "\n(--plan: nothing was installed)"; exit 0; }

# ---------------------------------------------------------------- 2. PixelBro's node code and packages
step "Installing PixelBro's node code"
mkdir -p "$DIR/logs" "$DIR/vendor" "$DIR/legion_worker/worker"
rsync -a --delete --exclude '__pycache__' "$HERE/backend/" "$DIR/backend/"
rsync -a --delete --exclude '__pycache__' "$HERE/legion_worker/worker/pixelbro_worker/" "$DIR/legion_worker/worker/pixelbro_worker/"
rsync -a "$HERE/deploy/" "$DIR/deploy/"
cp "$HERE/start_node.sh" "$DIR/start_node.sh"; chmod +x "$DIR/start_node.sh"
[[ -x "$DIR/.venv/bin/python" ]] || "$UV" venv --python "$PYVER" "$DIR/.venv"
ok "Python packages (PyTorch, diffusers; a few GB the first time)..."
"$UV" pip install --python "$DIR/.venv/bin/python" -q -r "$HERE/deploy/mac/installer/requirements-node.txt"
PY="$DIR/.venv/bin/python"
(cd "$DIR" && "$PY" -m backend.node_setup init)

# ---------------------------------------------------------------- 3. Ollama and Tailscale
step "Ollama (text models)"
OLLAMA="$(command -v ollama || true)"
[[ -n "$OLLAMA" || ! -x /Applications/Ollama.app/Contents/Resources/ollama ]] || OLLAMA=/Applications/Ollama.app/Contents/Resources/ollama
if [[ -z "$OLLAMA" ]]; then
  if command -v brew >/dev/null; then
    brew install ollama && brew services start ollama
    OLLAMA="$(command -v ollama)"
  else
    TMPZ="$(mktemp -d)"
    curl -fL https://ollama.com/download/Ollama-darwin.zip -o "$TMPZ/Ollama.zip"   # Ollama's official Mac app
    ditto -x -k "$TMPZ/Ollama.zip" "$TMPZ"
    APPS=/Applications; [[ -w $APPS ]] || { APPS="$HOME/Applications"; mkdir -p "$APPS"; }
    rm -rf "$APPS/Ollama.app" && mv "$TMPZ/Ollama.app" "$APPS/" && rm -rf "$TMPZ"
    open -a "$APPS/Ollama.app"
    OLLAMA="$APPS/Ollama.app/Contents/Resources/ollama"
  fi
fi
for _ in {1..45}; do curl -fsS http://127.0.0.1:11434/api/version >/dev/null 2>&1 && break; sleep 2; done
curl -fsS http://127.0.0.1:11434/api/version >/dev/null 2>&1 || { open -a Ollama 2>/dev/null || true; sleep 8; }
ok "Ollama: $OLLAMA"

step "Tailscale (how PixelBro's server reaches this Mac)"
TS="$(command -v tailscale || true)"
[[ -n "$TS" || ! -x /Applications/Tailscale.app/Contents/MacOS/Tailscale ]] || TS=/Applications/Tailscale.app/Contents/MacOS/Tailscale
if [[ -z "$TS" ]]; then
  TMPP="$(mktemp -d)"
  curl -fL https://pkgs.tailscale.com/stable/Tailscale-latest-macos.pkg -o "$TMPP/Tailscale.pkg"   # Tailscale's official package
  note "Installing Tailscale needs your Mac password once:"
  sudo installer -pkg "$TMPP/Tailscale.pkg" -target / >/dev/null
  rm -rf "$TMPP"
  open -a Tailscale
  TS=/Applications/Tailscale.app/Contents/MacOS/Tailscale
fi
ts_ip() { (cd "$DIR" && "$PY" -c 'from backend.cluster import tailnet_ip; print(tailnet_ip())' 2>/dev/null) || true; }
if [[ -z "$(ts_ip)" ]]; then
  AUTHKEY="$( [[ -f $JOIN_FILE ]] && "$PY" -c 'import json,sys; print(json.load(open(sys.argv[1])).get("tailscale_authkey") or "")' "$JOIN_FILE" || true)"
  if [[ -n "$AUTHKEY" ]]; then
    "$TS" up --authkey "$AUTHKEY" --hostname "$(scutil --get LocalHostName 2>/dev/null | tr 'A-Z' 'a-z')" || true
  else
    note "Log this Mac into your Tailscale account (menu bar icon > Log in). Waiting for it..."
  fi
  for _ in {1..120}; do [[ -n "$(ts_ip)" ]] && break; sleep 5; done
fi
TS_IP="$(ts_ip)"
[[ -n "$TS_IP" ]] && ok "Tailscale address: $TS_IP" || note "Tailscale isn't connected yet; the node joins once it is (run this again)."

# ---------------------------------------------------------------- 4. Engines and models
if (( ${#MUSIC_MODELS[@]} )); then
  step "Song engine (ACE-Step 1.5)"
  ACE="$DIR/vendor/ACE-Step-1.5"
  if [[ "$(cat "$ACE/.pixelbro-commit" 2>/dev/null)" != "$ACE_COMMIT+patched" ]]; then
    TMPA="$(mktemp -d)"
    curl -fL "https://github.com/ace-step/ACE-Step-1.5/archive/$ACE_COMMIT.tar.gz" | tar -xz -C "$TMPA"
    [[ -d "$ACE/checkpoints" ]] && mv "$ACE/checkpoints" "$DIR/vendor/ace-checkpoints.keep"   # keep downloaded models
    rm -rf "$ACE" && mv "$TMPA"/ACE-Step-1.5-* "$ACE" && rm -rf "$TMPA"
    [[ -d "$DIR/vendor/ace-checkpoints.keep" ]] && mv "$DIR/vendor/ace-checkpoints.keep" "$ACE/checkpoints"
    # PixelBro's memory patches: the XL model in bf16 with no second PyTorch copy (see backend/music.py)
    (cd "$ACE" && patch -p1 --forward -s < "$HERE/deploy/mac/installer/ace-step.patch")
    print "$ACE_COMMIT+patched" > "$ACE/.pixelbro-commit"
  fi
  (cd "$ACE" && "$UV" sync --frozen -q)
  if (( ! SKIP_MODELS )); then
    export ACESTEP_PROJECT_ROOT="$ACE"
    ok "Song models for this tier (${MUSIC_MODELS[*]})..."
    (cd "$ACE" && .venv/bin/acestep-download)
    [[ -z "$PLANNER" ]] || (cd "$ACE" && .venv/bin/acestep-download --model "$PLANNER" --skip-main)
    for m in "${MUSIC_MODELS[@]}"; do
      [[ "$m" == acestep-v15-turbo ]] || (cd "$ACE" && .venv/bin/acestep-download --model "$m" --skip-main)
    done
  fi
fi

if [[ -n "$VIDEO_MODEL" ]]; then
  step "Video engine (LTX-2, MLX)"
  LTX="$DIR/vendor/ltx-2-mlx"
  if [[ "$(cat "$LTX/.pixelbro-commit" 2>/dev/null)" != "$LTX_COMMIT" ]]; then
    TMPL="$(mktemp -d)"
    curl -fL "https://github.com/dgrauet/ltx-2-mlx/archive/$LTX_COMMIT.tar.gz" | tar -xz -C "$TMPL"
    [[ -d "$LTX/models" ]] && mv "$LTX/models" "$DIR/vendor/ltx-models.keep"
    rm -rf "$LTX" && mv "$TMPL"/ltx-2-mlx-* "$LTX" && rm -rf "$TMPL"
    [[ -d "$DIR/vendor/ltx-models.keep" ]] && mv "$DIR/vendor/ltx-models.keep" "$LTX/models"
    print "$LTX_COMMIT" > "$LTX/.pixelbro-commit"
  fi
  (cd "$LTX" && "$UV" sync --frozen -q)
  (( SKIP_MODELS )) || (cd "$DIR" && "$PY" -m backend.node_setup video)
fi

if (( ! SKIP_MODELS )); then
  if (( ${#IMAGE_MODELS[@]} )); then
    step "Picture models (${IMAGE_MODELS[*]})"
    (cd "$DIR" && "$PY" -m backend.node_setup pictures) || die "Downloading the picture model failed. Run this again to resume."
  fi
  if (( ${#OLLAMA_MODELS[@]} )); then
    step "Text models (${OLLAMA_MODELS[*]})"
    for m in "${OLLAMA_MODELS[@]}"; do ok "$m..."; "$OLLAMA" pull "$m"; done
  fi
fi

# ---------------------------------------------------------------- 5. Start at login, then join
(( NO_SERVICE )) && { print "\nInstalled (--no-service: the node wasn't started)."; exit 0; }
step "Starting the node at login"
(cd "$DIR" && "$PY" -m backend.node_server init --name "$(scutil --get ComputerName 2>/dev/null | cut -c1-40 || echo Mac)" >/dev/null)
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <!-- PixelBro Mac node (installed by install_mac.sh): this Mac's models for PixelBro's server. -->
  <key>ProgramArguments</key>
  <array><string>/bin/zsh</string><string>$DIR/start_node.sh</string></array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/Applications/Ollama.app/Contents/Resources:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>LANG</key><string>en_US.UTF-8</string>
    <key>OLLAMA_NUM_PARALLEL</key><string>2</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Interactive</string>
</dict>
</plist>
EOF
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
launchctl bootstrap "$DOMAIN" "$PLIST"
ok "Running (log: $DIR/logs/node.log)"

if (( ! NO_JOIN )) && [[ -f "$JOIN_FILE" ]]; then
  step "Joining the Pixel Network"
  [[ -n "$TS_IP" ]] || die "Tailscale isn't connected, so the node can't join yet. Log in to Tailscale and run this again."
  for _ in {1..40}; do nc -z "$TS_IP" 6972 2>/dev/null && break; sleep 3; done
  BRAIN="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["brain_url"])' "$JOIN_FILE")"
  TOKEN="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["token"])' "$JOIN_FILE")"
  if (cd "$DIR" && "$PY" -m backend.node_server join --brain "$BRAIN" --token "$TOKEN"); then
    rm -f "$JOIN_FILE"   # one-time token: used up
    print -P "\n%F{green}%BThis Mac joined the Pixel Network as a $TIER_LABEL. PixelBro's server can use it now.%b%f\n"
    exit 0
  fi
  die "Couldn't join automatically. Make a new installer on the server (the token may have expired) and run it again."
fi
print "\nInstall finished."
