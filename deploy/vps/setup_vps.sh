#!/usr/bin/env bash
# PixelBro brain: one-time setup of a fresh Ubuntu 24.04 / Debian 12 VPS (CPU only, no models).
# Run as root ON THE VPS:   bash setup_vps.sh
# Optional: TS_AUTHKEY=tskey-... bash setup_vps.sh   (joins your tailnet without the browser login)
#
# What it does (nothing else on the server is changed):
#   1. system packages: python build deps, ffmpeg (stitching movies, song conversion), sqlite3, openssl, ufw, rsync
#   2. Tailscale, joined to your tailnet (the Mac and the Legion reach the brain only through it)
#   3. a `pixelbro` service user owning /opt/pixelbro (mode 700)
#   4. Python 3.15 (via uv, same as the Mac) in /opt/pixelbro/.venv, plus certbot in /opt/pixelbro/.certbot-venv
#   5. the systemd unit (installed, NOT started: run migrate_to_vps.sh from the Mac first)
#   6. firewall: only SSH, 80, 443 and 6969 from the internet; everything from the tailnet
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "Run this as root (sudo bash setup_vps.sh)."; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
APP=/opt/pixelbro
PY_VERSION=3.15

echo "==> 1/6 System packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q ca-certificates curl ffmpeg sqlite3 openssl rsync ufw

echo "==> 2/6 Tailscale"
if ! command -v tailscale >/dev/null; then
  # Tailscale's own installer (adds their apt repository); see https://tailscale.com/download/linux
  curl -fsSL https://tailscale.com/install.sh | sh
fi
systemctl enable --now tailscaled
if ! tailscale ip -4 >/dev/null 2>&1; then
  if [[ -n "${TS_AUTHKEY:-}" ]]; then
    tailscale up --authkey "$TS_AUTHKEY" --hostname pixelbro-brain
  else
    echo "    Log this server into your tailnet with the link below:"
    tailscale up --hostname pixelbro-brain
  fi
fi
TS_IP="$(tailscale ip -4 | head -1)"
echo "    Tailscale address: $TS_IP"

echo "==> 3/6 Service user and folder"
id pixelbro >/dev/null 2>&1 || useradd --system --create-home --home-dir /var/lib/pixelbro --shell /usr/sbin/nologin pixelbro
mkdir -p "$APP"
chown pixelbro:pixelbro "$APP"
chmod 700 "$APP"

echo "==> 4/6 Python $PY_VERSION and packages"
if ! command -v uv >/dev/null; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin INSTALLER_NO_MODIFY_PATH=1 sh
fi
install -o pixelbro -g pixelbro -m 600 "$HERE/requirements-brain.txt" "$APP/.requirements-brain.txt"
sudo -u pixelbro -H bash -c "
  set -e
  cd $APP
  export UV_PYTHON_INSTALL_DIR=/var/lib/pixelbro/python
  [[ -x .venv/bin/python ]] || uv venv --python $PY_VERSION .venv
  uv pip install --python .venv/bin/python -r .requirements-brain.txt
  [[ -x .certbot-venv/bin/certbot ]] || { uv venv --python $PY_VERSION .certbot-venv && uv pip install --python .certbot-venv/bin/python certbot; }
"

echo "==> 5/6 systemd unit (not started yet)"
install -m 644 "$HERE/pixelbro.service" /etc/systemd/system/pixelbro.service
systemctl daemon-reload
systemctl enable pixelbro.service >/dev/null

echo "==> 6/6 Firewall"
ufw --force default deny incoming >/dev/null
ufw --force default allow outgoing >/dev/null
ufw allow OpenSSH >/dev/null
ufw allow 80/tcp >/dev/null      # bare domain -> https redirect, Let's Encrypt never needs it (DNS challenge)
ufw allow 443/tcp >/dev/null     # bare domain redirect
ufw allow 6969/tcp >/dev/null    # PixelBro for phones and browsers
ufw allow in on tailscale0 >/dev/null
ufw --force enable >/dev/null
ufw status verbose | sed 's/^/    /'

cat <<EOF

Done. This server's Tailscale address is $TS_IP.
Next, on the Mac:   deploy/migrate_to_vps.sh root@<this server>        (copies PixelBro over and starts it)
EOF
