#!/usr/bin/env zsh
# Safely exports ONLY clean PixelBro source code into a target git repo directory (never copying
# databases, certs, private keys, backups, logs, caches, user files, or generated media), installs
# a pre-commit secret-check hook, and verifies the exported tree with scripts/check_no_secrets.py.
#
# Usage:
#   scripts/export_clean_repo.sh /path/to/clean-repo
set -euo pipefail
SRC="${0:A:h:h}"
DEST="${1:-}"
[[ -n "$DEST" ]] || { echo "Usage: $0 <target-repo-dir>"; exit 1; }
[[ "$DEST:A" != "$SRC:A" ]] || { echo "Target must differ from source directory."; exit 1; }

mkdir -p "$DEST"

rsync -a --delete --delete-excluded \
  --filter='P .git/' \
  --exclude '.git/' \
  --exclude '.venv/' \
  --exclude '.certbot-venv/' \
  --exclude '__pycache__/' \
  --exclude '*.py[cod]' \
  --exclude '.DS_Store' \
  --exclude '.tmp.*' \
  --exclude '.pixelbro_poweroff' \
  --exclude '.jarvis_poweroff' \
  --exclude '*.db' \
  --exclude '*.db-wal' \
  --exclude '*.db-shm' \
  --exclude '*.sqlite*' \
  --exclude 'certs/' \
  --exclude 'backups/' \
  --exclude '.code_backups/' \
  --exclude 'logs/' \
  --exclude 'cache/' \
  --exclude 'library/' \
  --exclude 'studio/' \
  --exclude 'play/' \
  --exclude 'app_packages/' \
  --exclude 'models/' \
  --exclude 'static/generated/' \
  --exclude 'static/generated_audio/' \
  --exclude 'static/generated_video/' \
  --exclude 'static/generated_ai/' \
  --exclude 'vendor/' \
  --exclude 'Android/.gradle/' \
  --exclude 'Android/.kotlin/' \
  --exclude 'Android/build/' \
  --exclude 'Android/app/build/' \
  --exclude 'Android/local.properties' \
  --exclude 'Android/PixelBro.apk' \
  --exclude 'android_app/release/' \
  --exclude 'ios_app/release/' \
  --exclude '*.apk' \
  --exclude '*.aab' \
  --exclude '*.ipa' \
  --exclude '*.key' \
  --exclude '*.pem' \
  --exclude '*.p8' \
  --exclude '*.p12' \
  --exclude '*.jks' \
  --exclude '*.pass' \
  --exclude '*.token' \
  --exclude 'deploy.env' \
  --exclude '.env*' \
  --exclude 'legion_test_picture.png' \
  --exclude 'xcuserdata/' \
  "$SRC/" "$DEST/"

# Install pre-commit hook if target is a git repository
if [[ -d "$DEST/.git" ]]; then
  cat > "$DEST/.git/hooks/pre-commit" <<'HOOK'
#!/usr/bin/env bash
set -euo pipefail
ROOT="$(git rev-parse --show-toplevel)"
exec python3 "$ROOT/scripts/check_no_secrets.py" --staged "$ROOT"
HOOK
  chmod +x "$DEST/.git/hooks/pre-commit"
fi

python3 "$SRC/scripts/check_no_secrets.py" "$DEST"
echo "Clean source export verified at: $DEST"
