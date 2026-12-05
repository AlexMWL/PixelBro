"""
Publicly trusted HTTPS via a free DuckDNS name + Let's Encrypt.

- certs/public.json        {"domain": "<name>.duckdns.org", "aliases": ["<old-name>.duckdns.org"]}
                           domain = the name PixelBro answers on; aliases = older names that are kept
                           on the same certificate only so they can redirect to the domain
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


def configured_aliases() -> list:
    try:
        raw = json.loads(CONFIG_FILE.read_text()).get("aliases", [])
    except Exception:
        return []
    primary = configured_domain()
    out = []
    for name in raw if isinstance(raw, list) else []:
        name = str(name).strip().lower()
        if _DOMAIN_RE.fullmatch(name) and name != primary and name not in out:
            out.append(name)
    return out


def all_names() -> list:
    """The primary domain first, then aliases. Every name here is on the certificate."""
    primary = configured_domain()
    return ([primary] if primary else []) + configured_aliases()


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


def _duckdns(params: dict, names: Optional[list] = None) -> str:
    """Calls the DuckDNS update API for the given names (default: all). The token goes only to duckdns.org over HTTPS."""
    subs = ",".join(n.split(".")[0] for n in (names or all_names()))
    query = urllib.parse.urlencode({"domains": subs, "token": _token(), **params})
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


def _hook_names() -> list:
    """Names a certbot hook may touch: the configured ones, plus any passed in for a first issuance."""
    extra = [n.strip().lower() for n in os.environ.get("PIXELBRO_CERT_NAMES", "").split(",") if n.strip()]
    return all_names() + [n for n in extra if _DOMAIN_RE.fullmatch(n)]


def _hook_auth() -> int:
    """certbot runs this once per name; each DuckDNS subdomain gets its own TXT record."""
    validation = os.environ.get("CERTBOT_VALIDATION", "")
    domain = os.environ.get("CERTBOT_DOMAIN", "").strip().lower()
    if not (_token() and validation and domain in _hook_names()):
        return 1
    if not _duckdns({"txt": validation, "verbose": "true"}, [domain]).startswith("OK"):
        return 1
    time.sleep(DNS_PROPAGATION_WAIT_SEC)  # let DuckDNS's nameservers serve the new TXT record
    return 0


def _hook_cleanup() -> int:
    domain = os.environ.get("CERTBOT_DOMAIN", "").strip().lower()
    if _token() and domain in _hook_names():
        try:
            _duckdns({"txt": "removed", "clear": "true"}, [domain])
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


def issue(names: Optional[list] = None) -> subprocess.CompletedProcess:
    """
    Certificate for the given names (default: domain + aliases), stored under the first name.
    Let's Encrypt terms were accepted by the operator.
    """
    names = [n for n in (names or all_names()) if _DOMAIN_RE.fullmatch(n)]
    if not names:
        raise ValueError("no valid domain names")
    hook = f"{APP_PYTHON} -m backend.public_cert"
    domain_args = []
    for n in names:
        domain_args += ["-d", n]
    cmd = _certbot_base() + [
        "certonly",
        "--manual",
        "--preferred-challenges", "dns",
        "--manual-auth-hook", f"cd {PROJECT_ROOT} && {hook} hook-auth",
        "--manual-cleanup-hook", f"cd {PROJECT_ROOT} && {hook} hook-cleanup",
        "--agree-tos",
        "--register-unsafely-without-email",
        "--key-type", "ecdsa",
        "--cert-name", names[0],
        *domain_args,
    ]
    env = {**os.environ, "PIXELBRO_CERT_NAMES": ",".join(names)}
    return subprocess.run(cmd, capture_output=True, text=True, timeout=900, env=env)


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
        # Optional explicit names (e.g. while moving to a new domain): issue new.duckdns.org old.duckdns.org
        names = [n.strip().lower() for n in sys.argv[2:]] or all_names()
        if not names or not _token():
            print("Missing domain names or certs/duckdns.token")
            sys.exit(1)
        try:
            print("Updating DuckDNS IP:", _duckdns({"ip": ""}, names))
        except Exception as exc:
            print("Updating DuckDNS IP: FAILED", type(exc).__name__)
        res = issue(names)
        print(res.stdout[-2000:])
        print(res.stderr[-2000:])
        sys.exit(res.returncode)
    print(__doc__)
