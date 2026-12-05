#!/usr/bin/env bash
# PixelBro VPS hardening. Run it from the Mac (it runs as root on the server):
#
#   ssh root@155.133.199.47 'bash -s' < deploy/vps/harden_vps.sh
#
# What it does (from the security audit of 2026-11-19):
#   1. SSH: key-only logins. Root's password stops working over SSH (it was being guessed ~10,000 times a day);
#      the Mac's key keeps working. Aborts before changing anything if root has no SSH key.
#   2. fail2ban: an address that keeps failing SSH logins is banned for an hour. Tailscale addresses are never
#      banned.
#   3. Remote desktop: reachable only over Tailscale (connect to 100.92.218.47:3389), no longer from the internet
#      (its log doesn't record who tried, so it can't be guarded by fail2ban: keeping it off the internet is the fix).
#   4. Turns off printing (CUPS) and network discovery (Avahi): desktop services a server doesn't need.
#   5. Extra sandboxing for the PixelBro service (takes effect at its next restart).
# Safe to run again. Prints the resulting settings at the end.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run as root."; exit 1; }

echo "== 1/5 SSH: key-only logins"
if ! grep -qE '^(ssh-|ecdsa-)' /root/.ssh/authorized_keys 2>/dev/null; then
  echo "Root has no SSH key in /root/.ssh/authorized_keys: stopping so you can't be locked out."
  exit 1
fi
cat > /etc/ssh/sshd_config.d/00-pixelbro-hardening.conf <<'EOF'
# Written by PixelBro's harden_vps.sh. sshd reads these files in name order and the first value wins,
# so this file (00-) overrides cloud-init's "PasswordAuthentication yes" in 50-cloud-init.conf.
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
PermitEmptyPasswords no
X11Forwarding no
AllowAgentForwarding no
MaxAuthTries 3
LoginGraceTime 30
EOF
chmod 644 /etc/ssh/sshd_config.d/00-pixelbro-hardening.conf
if ! sshd -t; then
  echo "The new SSH settings didn't validate; removing them."
  rm -f /etc/ssh/sshd_config.d/00-pixelbro-hardening.conf
  exit 1
fi
systemctl try-reload-or-restart ssh.service || true

echo "== 2/5 fail2ban"
DEBIAN_FRONTEND=noninteractive apt-get install -y -q fail2ban python3-systemd >/dev/null
cat > /etc/fail2ban/jail.d/pixelbro.local <<'EOF'
# Written by PixelBro's harden_vps.sh
[DEFAULT]
bantime  = 1h
findtime = 10m
maxretry = 5
# localhost and the Tailscale network (your own devices) are never banned
ignoreip = 127.0.0.1/8 ::1 100.64.0.0/10 fd7a:115c:a1e0::/48
backend  = systemd

[sshd]
enabled = true
EOF
rm -f /etc/fail2ban/filter.d/xrdp-pixelbro.conf
systemctl enable fail2ban >/dev/null 2>&1
systemctl restart fail2ban

echo "== 3/5 Remote desktop: Tailscale only"
ufw --force delete allow 3389 >/dev/null 2>&1 || true
ufw --force delete allow 3389/tcp >/dev/null 2>&1 || true
ufw allow in on tailscale0 >/dev/null

echo "== 4/5 Turning off printing and network discovery"
for u in cups-browsed.service cups.service cups.socket cups.path avahi-daemon.service avahi-daemon.socket; do
  systemctl disable --now "$u" >/dev/null 2>&1 || true
done

echo "== 5/5 PixelBro service sandbox (applies at its next restart)"
mkdir -p /etc/systemd/system/pixelbro.service.d
cat > /etc/systemd/system/pixelbro.service.d/hardening.conf <<'EOF'
# Written by PixelBro's harden_vps.sh: on top of the sandbox in pixelbro.service
[Service]
ProtectProc=invisible
ProtectClock=true
ProtectHostname=true
ProtectKernelLogs=true
RestrictNamespaces=true
RestrictRealtime=true
SystemCallArchitectures=native
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX AF_NETLINK
EOF
systemctl daemon-reload

echo
echo "== Result"
sshd -T | grep -E '^(passwordauthentication|kbdinteractiveauthentication|permitrootlogin|x11forwarding|allowagentforwarding|maxauthtries) '
ufw status | grep -E '3389|tailscale0|^Status' || true
fail2ban-client status | sed -n '1,3p'
echo "Done. SSH now needs the Mac's key; remote desktop works at 100.92.218.47 over Tailscale."
