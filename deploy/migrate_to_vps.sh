#!/usr/bin/env zsh
# Moves PixelBro's brain from this Mac to the VPS (after deploy/vps/setup_vps.sh ran there).
#
#   deploy/migrate_to_vps.sh root@VPS --sync-only     copy code and media now, PixelBro keeps running here (repeatable)
#   deploy/migrate_to_vps.sh root@VPS                 the move: stop here, copy the database and keys, start there,
#                                                     point your configured domain at the VPS
# Options:  --with-remembered-passphrases   also copy certs/*.pass, so the VPS can publish Legion/iPhone updates
#                                           without asking (by default it asks for the passphrase each time)
#
# Private chats never move (they don't survive a restart anyway), and the move waits while anyone is mid-reply,
# a job runs, or a private chat was used in the last 15 minutes.
set -e
PROJECT="${0:A:h:h}"
cd "$PROJECT"
VPS="${1:-}"; shift || true
SYNC_ONLY=0; WITH_PASS=0
for a in "$@"; do
  case "$a" in
    --sync-only) SYNC_ONLY=1 ;;
    --with-remembered-passphrases) WITH_PASS=1 ;;
    *) echo "Unknown option $a"; exit 1 ;;
  esac
done
[[ -n "$VPS" ]] || { sed -n '2,12p' "$0"; exit 1; }
APP=/opt/pixelbro
RS=(rsync -a --chmod=Du=rwx,Dgo=,Fu=rw,Fgo= --exclude __pycache__ --exclude .DS_Store)

echo "==> Checking the VPS"
ssh -o BatchMode=yes "$VPS" "test -x $APP/.venv/bin/python && command -v tailscale >/dev/null" \
  || { echo "The VPS isn't set up yet: run deploy/vps/setup_vps.sh on it first."; exit 1; }

sync_files() {
  echo "==> Copying code"
  "${RS[@]}" backend ios_app legion_worker scripts deploy start_pixelbro.sh "$VPS:$APP/"
  "${RS[@]}" --exclude 'generated*' static/ "$VPS:$APP/static/"
  echo "==> Copying media and files (pictures, songs, videos, library, studio)"
  for d in static/generated static/generated_audio static/generated_video static/generated_ai; do
    [[ -d $d ]] && "${RS[@]}" "$d/" "$VPS:$APP/$d/"
  done
  for d in library studio cache; do
    [[ -d $d ]] && "${RS[@]}" "$d/" "$VPS:$APP/$d/"
  done
  ssh "$VPS" "chown -R pixelbro:pixelbro $APP"
}

sync_files
if (( SYNC_ONLY )); then
  echo "Synced. PixelBro still runs on this Mac. Run again without --sync-only to move."
  exit 0
fi

echo "==> Waiting until nobody would lose anything"
for i in {1..120}; do
  why="$(./.venv/bin/python -c 'import sys; sys.path.insert(0, "scripts"); import safe_restart as s; print(", ".join(s.busy()))' 2>/dev/null || echo "server not answering")"
  [[ -z "$why" || "$why" == "server not answering" ]] && break
  echo "    waiting: $why"; sleep 15
done
[[ -z "$why" || "$why" == "server not answering" ]] || { echo "Still busy after 30 minutes; try later."; exit 2; }

echo "==> Stopping PixelBro on this Mac"
./pixelbro.sh stop || true
for i in {1..20}; do lsof -nP -iTCP:6969 -sTCP:LISTEN >/dev/null 2>&1 || break; sleep 1; done

echo "==> Final copy of new media, then the database (a consistent snapshot)"
sync_files
SNAP="$(mktemp -d)/pixelbro_data.db"
chmod 700 "${SNAP:h}"
./.venv/bin/python -c "import sqlite3,sys; s=sqlite3.connect('pixelbro_data.db'); d=sqlite3.connect(sys.argv[1]); s.backup(d); d.close(); s.close()" "$SNAP"
chmod 600 "$SNAP"
"${RS[@]}" "$SNAP" "$VPS:$APP/pixelbro_data.db"
rm -rf "${SNAP:h}"

echo "==> Copying keys and certificates (owner-only on the VPS)"
FILES=(certs/public.json certs/duckdns.token certs/legion_client.key certs/legion_client.pem certs/ios_update.key certs/legion_update.key)
(( WITH_PASS )) && FILES+=(certs/ios_update.pass certs/legion_update.pass)
ssh "$VPS" "install -d -o pixelbro -g pixelbro -m 700 $APP/certs"
for f in $FILES; do [[ -f $f ]] && "${RS[@]}" "$f" "$VPS:$APP/certs/"; done
[[ -d certs/letsencrypt ]] && "${RS[@]}" certs/letsencrypt "$VPS:$APP/certs/"
# certbot's renewal settings name this Mac's folders: point them at the VPS's
ssh "$VPS" "find $APP/certs/letsencrypt/config/renewal -name '*.conf' -exec sed -i 's#$PROJECT#$APP#g' {} + 2>/dev/null; \
            chown -R pixelbro:pixelbro $APP && chmod 700 $APP/certs"

echo "==> Starting the brain on the VPS"
ssh "$VPS" "systemctl restart pixelbro && sleep 6 && systemctl --no-pager --lines=15 status pixelbro | tail -20"
echo "==> Pointing configured DuckDNS domain at the VPS"
ssh "$VPS" "cd $APP && sudo -u pixelbro .venv/bin/python -m backend.public_cert update-ip"

cat <<EOF

PixelBro now runs on the VPS. Phones and browsers follow within a few minutes (DNS).
Next, on this Mac:   deploy/mac/install_node.sh     (turns this Mac into the model node, prints its pairing code)
Undo:                deploy/mac/rollback_to_mac.sh $VPS
EOF
