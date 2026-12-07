#!/bin/bash
# Lets PixelBro's play-test browser (backend/playtest.py: Playwright's headless Chromium, installed 2026-12-02 for the
# pixelbro user) keep Chromium's own security sandbox on Ubuntu 23.10+.
#
# Ubuntu restricts unprivileged user namespaces with AppArmor (kernel.apparmor_restrict_unprivileged_userns = 1), and
# Chromium's sandbox needs them, so the browser refuses to start ("No usable sandbox!"). Rather than switching the
# sandbox off (--no-sandbox), this adds a profile that allows user namespaces for that one binary only - the same
# thing Ubuntu's own Chrome/Chromium packages ship. Nothing else on the server changes.
#
# Run as root on the VPS:  bash /opt/pixelbro/scripts/allow_playtest_sandbox.sh
# Undo:                    rm /etc/apparmor.d/pixelbro-playtest && apparmor_parser -R pixelbro-playtest
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then echo "Run this as root." >&2; exit 1; fi
BIN_GLOB='/var/lib/pixelbro/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell'
if ! ls $BIN_GLOB >/dev/null 2>&1; then echo "The play-test browser isn't installed at $BIN_GLOB" >&2; exit 1; fi

cat > /etc/apparmor.d/pixelbro-playtest <<EOF
# PixelBro's play-test browser (backend/playtest.py): may create user namespaces, so Chromium's own sandbox works
abi <abi/4.0>,
include <tunables/global>

profile pixelbro-playtest $BIN_GLOB flags=(unconfined) {
  userns,

  include if exists <local/pixelbro-playtest>
}
EOF
apparmor_parser -r /etc/apparmor.d/pixelbro-playtest
echo "Done: the play-test browser can use Chromium's sandbox."
