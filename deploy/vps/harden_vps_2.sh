#!/usr/bin/env bash
# PixelBro VPS hardening, round 2 (from the security audit and pentest of 2026-11-29). Run it from the Mac (it runs
# as root on the server):
#
#   ssh root@155.133.199.47 'bash -s' < deploy/vps/harden_vps_2.sh
#
# Optional, only if you want SSH reachable over Tailscale only (see the note at step 4 first):
#
#   ssh root@155.133.199.47 'bash -s -- --ssh-tailnet-only' < deploy/vps/harden_vps_2.sh
#
# What it does:
#   1. fail2ban: repeat offenders are banned for longer each time (1 h, then 2 h, 4 h ... up to a week), and a
#      "recidive" jail bans an address for a week once it has been banned 3 times in a day. The same few addresses
#      were coming back every hour (about 150-200 failed SSH logins a day). Tailscale addresses are never banned.
#   2. SSH: drops the older, weaker message-authentication codes (hmac-sha1, umac-64) and key exchanges
#      (nistp curves, group14); keeps everything any current Mac/iPhone/Windows SSH client uses. Checked with
#      `sshd -t` before it's applied; undone automatically if the check fails.
#   3. Kernel: this server isn't a router, so it stops sending ICMP redirects.
#   4. (only with --ssh-tailnet-only) SSH accepted only from Tailscale, closed to the internet. Before using it, make
#      sure Tailscale works on the Mac (`tailscale status`) and that you know how to open your VPS provider's web
#      console (Contabo: customer panel > VPS > "VNC" access), which still works if Tailscale is ever down.
# Nothing here touches PixelBro itself or needs a PixelBro restart. Safe to run again.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run as root."; exit 1; }
TAILNET_ONLY=0
[ "${1:-}" = "--ssh-tailnet-only" ] && TAILNET_ONLY=1

echo "== 1/4 fail2ban: longer bans for repeat offenders"
cat > /etc/fail2ban/jail.d/pixelbro-2.local <<'EOF'
# Written by PixelBro's harden_vps_2.sh (read after pixelbro.local)
[DEFAULT]
# 1 h for a first ban, doubling for each repeat, at most 1 week
bantime.increment = true
bantime.factor    = 2
bantime.maxtime   = 1w
ignoreip = 127.0.0.1/8 ::1 100.64.0.0/10 fd7a:115c:a1e0::/48

[recidive]
# banned 3 times within a day: banned from every port for a week
enabled  = true
backend  = auto
logpath  = /var/log/fail2ban.log
findtime = 1d
maxretry = 3
bantime  = 1w
EOF
chmod 644 /etc/fail2ban/jail.d/pixelbro-2.local
if ! fail2ban-client -t >/dev/null 2>&1; then
  echo "fail2ban didn't accept the new settings; removing them."
  rm -f /etc/fail2ban/jail.d/pixelbro-2.local
else
  systemctl restart fail2ban
fi

echo "== 2/4 SSH: modern algorithms only"
SSHCONF=/etc/ssh/sshd_config.d/01-pixelbro-crypto.conf
cat > "$SSHCONF" <<'EOF'
# Written by PixelBro's harden_vps_2.sh
KexAlgorithms sntrup761x25519-sha512@openssh.com,curve25519-sha256,curve25519-sha256@libssh.org,diffie-hellman-group16-sha512,diffie-hellman-group18-sha512,diffie-hellman-group-exchange-sha256
Ciphers chacha20-poly1305@openssh.com,aes256-gcm@openssh.com,aes128-gcm@openssh.com,aes256-ctr,aes192-ctr,aes128-ctr
MACs hmac-sha2-512-etm@openssh.com,hmac-sha2-256-etm@openssh.com,umac-128-etm@openssh.com,hmac-sha2-512,hmac-sha2-256
EOF
chmod 644 "$SSHCONF"
if ! sshd -t; then
  echo "The SSH settings didn't validate; removing them."
  rm -f "$SSHCONF"
else
  systemctl try-reload-or-restart ssh.service || true
fi

echo "== 3/4 Kernel: no ICMP redirects"
cat > /etc/sysctl.d/90-pixelbro.conf <<'EOF'
# Written by PixelBro's harden_vps_2.sh: this server doesn't route traffic for anyone
net.ipv4.conf.all.send_redirects = 0
net.ipv4.conf.default.send_redirects = 0
EOF
sysctl -q --system >/dev/null

if [ "$TAILNET_ONLY" = 1 ]; then
  echo "== 4/4 SSH over Tailscale only"
  if ! tailscale status >/dev/null 2>&1; then
    echo "Tailscale isn't running here: leaving SSH open to the internet so you can't be locked out."
  else
    ufw allow in on tailscale0 to any port 22 proto tcp >/dev/null
    ufw delete allow OpenSSH >/dev/null 2>&1 || true
    ufw delete allow 22/tcp >/dev/null 2>&1 || true
    echo "SSH now only from Tailscale: use  ssh root@100.92.218.47  from the Mac."
  fi
else
  echo "== 4/4 skipped (SSH stays reachable from the internet, key-only)"
fi

echo
echo "== Result"
sshd -T 2>/dev/null | grep -E '^(passwordauthentication|permitrootlogin|macs|kexalgorithms) ' | cut -c1-160
fail2ban-client status | sed -n '2,3p'
sysctl net.ipv4.conf.all.send_redirects
ufw status | grep -E '^(22|OpenSSH|Anywhere on tailscale0)' || true
echo "Done."
