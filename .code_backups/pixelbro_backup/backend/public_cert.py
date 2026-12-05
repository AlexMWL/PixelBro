"""
Publicly trusted HTTPS via a free DuckDNS name + Let's Encrypt.

- certs/public.json        {"domain": "<name>.duckdns.org"}   (which name to use)
- certs/duckdns.token      the DuckDNS account token (owner-only file, never logged)
- certs/letsencrypt/...    certbot's state; the live certificate is config/live/<domain>/{fullchain,privkey}.pem

Ownership of the name is proven with a DNS-01 challenge through DuckDNS's own API (TXT record), so no
extra router ports are needed. The server keeps the name pointed at the current home IP and renews the
certificate automatically (Let's Encrypt certificates last 90 days; certbot renews at 30 days left).

Run directly:  .venv/bin/python -m backend.public_cert issue   (first certificate)
               .venv/bin/python -m backend.public_cert hook-auth | hook-cleanup   (called by certbot)
"""

import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CERT_DIR = PROJECT_ROOT / "certs"
CONFIG_FILE = CERT_DIR / "public.json"
TOKEN_FILE = CERT_DIR / "duckdns.token"
LE_DIR = CERT_DIR / "letsencrypt"
CERTBOT = PROJECT_ROOT / ".certbot-venv" / "bin" / "certbot"
APP_PYTHON = PROJECT_ROOT / ".venv" / "bin" / "python"

_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.duckdns\.org$")
DNS_PROPAGATION_WAIT_SEC = 45


def configured_domain() -> str:
    try:
        domain = json.loads(CONFIG_FILE.read_text()).get("domain", "").strip().lower()
    except Exception:
        return ""
    return domain if _DOMAIN_RE.fullmatch(domain) else ""


def _token() -> str:
    try:
        tok = TOKEN_FILE.read_text().strip()
    except Exception:
        return ""
    return tok if re.fullmatch(r"[0-9a-fA-F-]{20,64}", tok) else ""


def is_ready() -> bool:
    return bool(configured_domain() and _token())


def live_paths(domain: Optional[str] = None):
    domain = domain or configured_domain()
    live = LE_DIR / "config" / "live" / domain
    return live / "fullchain.pem", live / "privkey.pem"


def has_certificate() -> bool:
    if not configured_domain():
        return False
    chain, key = live_paths()
    return chain.exists() and key.exists()


def _tls_context() -> ssl.SSLContext:
    """Verified TLS for outgoing calls. python.org builds don't read the macOS keychain, so use certifi."""
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _duckdns(params: dict) -> str:
    """Calls the DuckDNS update API. The token is sent only to duckdns.org over HTTPS."""
    sub = configured_domain().split(".")[0]
    query = urllib.parse.urlencode({"domains": sub, "token": _token(), **params})
    with urllib.request.urlopen(f"https://www.duckdns.org/update?{query}", timeout=15, context=_tls_context()) as r:
        return r.read().decode("utf-8", "replace").strip()


def update_ip() -> bool:
    """Points the DuckDNS name at this network's current public IP (DuckDNS detects it when ip is blank)."""
    if not is_ready():
        return False
    try:
        return _duckdns({"ip": ""}).startswith("OK")
    except Exception:
        return False


def _hook_auth() -> int:
    validation = os.environ.get("CERTBOT_VALIDATION", "")
    if not (is_ready() and validation):
        return 1
    if not _duckdns({"txt": validation, "verbose": "true"}).startswith("OK"):
        return 1
    time.sleep(DNS_PROPAGATION_WAIT_SEC)  # let DuckDNS's nameservers serve the new TXT record
    return 0


def _hook_cleanup() -> int:
    if is_ready():
        try:
            _duckdns({"txt": "removed", "clear": "true"})
        except Exception:
            pass
    return 0


def _certbot_base() -> list:
    return [
        str(CERTBOT),
        "--config-dir", str(LE_DIR / "config"),
        "--work-dir", str(LE_DIR / "work"),
        "--logs-dir", str(LE_DIR / "logs"),
        "--non-interactive",
    ]


def issue() -> subprocess.CompletedProcess:
    """First certificate for the configured domain (Let's Encrypt terms accepted by the operator)."""
    domain = configured_domain()
    hook = f"{APP_PYTHON} -m backend.public_cert"
    cmd = _certbot_base() + [
        "certonly",
        "--manual",
        "--preferred-challenges", "dns",
        "--manual-auth-hook", f"cd {PROJECT_ROOT} && {hook} hook-auth",
        "--manual-cleanup-hook", f"cd {PROJECT_ROOT} && {hook} hook-cleanup",
        "--agree-tos",
        "--register-unsafely-without-email",
        "--key-type", "ecdsa",
        "-d", domain,
    ]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=600)


def renew() -> subprocess.CompletedProcess:
    """Renews when within 30 days of expiry (certbot no-ops otherwise). Hooks come from the saved config."""
    return subprocess.run(_certbot_base() + ["renew", "--quiet"], capture_output=True, text=True, timeout=600)


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "hook-auth":
        sys.exit(_hook_auth())
    if action == "hook-cleanup":
        sys.exit(_hook_cleanup())
    if action == "update-ip":
        print("OK" if update_ip() else "FAILED")
        sys.exit(0)
    if action == "issue":
        if not is_ready():
            print("Missing certs/public.json domain or certs/duckdns.token")
            sys.exit(1)
        print("Updating DuckDNS IP:", "OK" if update_ip() else "FAILED")
        res = issue()
        print(res.stdout[-2000:])
        print(res.stderr[-2000:])
        sys.exit(res.returncode)
    print(__doc__)
