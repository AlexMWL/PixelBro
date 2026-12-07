#!/usr/bin/env zsh
# Control PixelBro from Terminal (pixelbro is a link to this script on the PATH).
# Since 2026-11-18 PixelBro's brain runs on the VPS; this Mac runs the node (models + the Host proxy on
# http://127.0.0.1:6969) under launchd (com.pixelbro.node, KeepAlive, starts at login).
#   pixelbro status | start | stop | restart | logs          this Mac's node
#   pixelbro server status | start | stop | restart | logs   the brain on the VPS (everyone uses it)
# stop/restart check first that nobody is mid-job, mid-reply or in a private chat; add -f to do it anyway.
cd "${0:A:h}"  # the project folder, even when run through that link
LABEL=com.pixelbro.node
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
STATE_DIR="${PIXELBRO_DATA_DIR:-$HOME/Library/Application Support/PixelBro}"
[[ -f "$STATE_DIR/deploy.env" ]] && source "$STATE_DIR/deploy.env"
VPS="${PIXELBRO_VPS:-}"
FORCE=0
for a in "$@"; do [[ "$a" == "-f" || "$a" == "--force" ]] && FORCE=1; done
args=("${(@)@:#-f}"); args=("${(@)args:#--force}")

loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }
node_pid() { pgrep -f -- "-m backend.node_server run" | head -1; }

busy_ok() {  # true when it's safe (or forced) to interrupt PixelBro
  [[ $FORCE == 1 ]] && return 0
  local b
  b=$(.venv/bin/python -c "import sys; sys.path.insert(0,'scripts'); import safe_restart as s; print(', '.join(s.busy()))" 2>&1)
  if [[ $? -ne 0 ]]; then echo "Couldn't check whether PixelBro is busy (${${b##*$'\n'}:0:160}). Add -f to go ahead anyway."; return 1; fi
  if [[ -n "$b" ]]; then echo "PixelBro is busy: $b"; echo "Add -f to stop it anyway (that work is lost)."; return 1; fi
  return 0
}

unload_models() {  # hand the Mac's memory back: unload whatever Ollama has loaded
  local models
  models=$(curl -s -m 3 http://127.0.0.1:11434/api/ps | .venv/bin/python -c "import json,sys; print(' '.join(m['name'] for m in json.load(sys.stdin).get('models', [])))" 2>/dev/null)
  for m in ${=models}; do
    curl -s -m 20 http://127.0.0.1:11434/api/generate -d "{\"model\":\"$m\",\"keep_alive\":0}" >/dev/null && echo "Unloaded $m"
  done
}

node_status() {
  local pid=$(node_pid)
  if [[ -n "$pid" ]]; then echo "Mac node is running (pid $pid)."; else echo "Mac node is not running."; fi
  loaded && echo "Auto-start at login: on" || echo "Auto-start: off until 'pixelbro start' or the next login"
  local h
  h=$(curl -s -m 5 -A 'Mozilla/5.0 (Macintosh)' http://127.0.0.1:6969/__host_health 2>/dev/null)
  if echo "$h" | grep -q '"brain_reachable": *true'; then
    echo "Server (VPS) reachable through http://127.0.0.1:6969 (Host browser lock enabled)"
  else
    echo "Server not reachable through http://127.0.0.1:6969"
  fi
}

server_cmd() {
  if [[ -z "$VPS" ]]; then
    echo "VPS target not configured. Set PIXELBRO_VPS or add PIXELBRO_VPS=root@<ip> to '$STATE_DIR/deploy.env'."
    exit 1
  fi
  case "${1:-status}" in
    status) ssh -o BatchMode=yes -o ConnectTimeout=8 $VPS 'echo "Server: $(systemctl is-active pixelbro) (since $(systemctl show -p ActiveEnterTimestamp --value pixelbro))"' ;;
    start) ssh -o BatchMode=yes $VPS 'systemctl start pixelbro && systemctl is-active pixelbro' ;;
    stop)
      busy_ok || exit 1
      echo "Stopping the server: PixelBro goes offline for everyone until 'pixelbro server start'."
      ssh -o BatchMode=yes $VPS 'systemctl stop pixelbro; echo "Server: $(systemctl is-active pixelbro)"' ;;
    restart)
      busy_ok || exit 1
      ssh -o BatchMode=yes $VPS 'systemctl restart pixelbro && sleep 5 && echo "Server: $(systemctl is-active pixelbro)"' ;;
    logs) ssh -o BatchMode=yes $VPS 'journalctl -u pixelbro -n 40 -f --no-pager' ;;
    *) echo "usage: pixelbro server status | start | stop | restart | logs"; exit 1 ;;
  esac
}

case "${args[1]:-status}" in
  status) node_status ;;
  start)
    loaded || launchctl bootstrap "$DOMAIN" "$PLIST"
    [[ -n "$(node_pid)" ]] || launchctl kickstart "$DOMAIN/$LABEL"
    sleep 5; node_status ;;
  stop)
    busy_ok || exit 1
    # bootout, not kill: launchd's KeepAlive would start a killed node straight back up
    loaded && launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null
    for i in {1..10}; do [[ -z "$(node_pid)" ]] && break; sleep 1; done
    [[ -n "$(node_pid)" ]] && pkill -TERM -f -- "-m backend.node_server run"
    unload_models
    if [[ -z "$(node_pid)" ]]; then
      echo "PixelBro's Mac node stopped. It starts again with 'pixelbro start' or at the next login."
      echo "(The brain on the VPS keeps running; the household gets backup replies from GPU helpers. 'pixelbro server stop' stops it too.)"
    else
      echo "The Mac node didn't stop (pid $(node_pid))."; exit 1
    fi ;;
  restart)
    busy_ok || exit 1
    loaded || launchctl bootstrap "$DOMAIN" "$PLIST"
    launchctl kickstart -k "$DOMAIN/$LABEL"; sleep 5; node_status ;;
  unlock)
    ./.venv/bin/python -m backend.node_server unlock ;;
  lock)
    ./.venv/bin/python -m backend.node_server lock ;;
  logs)
    if [[ -f "$STATE_DIR/logs/node.log" ]]; then tail -n 40 -f "$STATE_DIR/logs/node.log"; else tail -n 40 -f logs/node.log; fi ;;
  server) server_cmd "${args[2]:-status}" ;;
  *) echo "usage: pixelbro status | start | stop | restart | unlock | lock | logs | server <status|start|stop|restart|logs>  [-f]"; exit 1 ;;
esac
