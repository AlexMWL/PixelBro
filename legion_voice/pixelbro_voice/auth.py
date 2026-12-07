"""Native PixelBro device authentication (P-256 ECDSA keypair + rolling HttpOnly cookie).

Matches backend/tls.py (`parse_device_public_key` / `verify_device_signature`) and
backend/main.py (`/api/v1/auth/pair`, `/api/v1/auth/challenge`, `/api/v1/auth/key-login`):
- Pair ONCE with an 8-character PixelBro verification code or guest code.
- Stores the ECDSA P-256 private key and `device_id` locally in `data_dir()`.
- Persists the rolling session cookie and automatically signs a fresh challenge whenever the
  session expires so the voice node stays signed in indefinitely without re-pairing.
- Loopback URLs (e.g. `http://127.0.0.1:6969` via Mac Host proxy) work without pairing.
"""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

import httpx

from . import config

COOKIE_NAME = "pixelbro_device_token"
USER_AGENT = "PixelBroVoiceNode/0.1 (Windows; Lenovo Legion)"


def _crypto():
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils
    return hashes, serialization, ec, utils


def _key_path() -> Path:
    return config.data_dir() / "device_key.pem"


def _session_path() -> Path:
    return config.data_dir() / "session.json"


def _chmod_private(path: Path) -> None:
    if sys.platform != "win32":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def ensure_keypair() -> Tuple[Any, str]:
    """Loads or generates the device's ECDSA P-256 keypair and returns `(private_key, spki_b64)`."""
    _hashes, serialization, ec, _utils = _crypto()
    kp = _key_path()
    if kp.exists():
        priv = serialization.load_pem_private_key(kp.read_bytes(), password=None)
        if not isinstance(priv, ec.EllipticCurvePrivateKey):
            raise RuntimeError("Invalid device key file")
    else:
        priv = ec.generate_private_key(ec.SECP256R1())
        pem = priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        kp.write_bytes(pem)
        _chmod_private(kp)
    spki_der = priv.public_key().public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return priv, base64.b64encode(spki_der).decode("ascii")


def sign_nonce(priv: Any, nonce: str) -> str:
    """Signs `nonce` with ECDSA P-256 / SHA-256 and encodes raw 64-byte `r || s` in base64
    (exact WebCrypto format expected by backend/tls.py:verify_device_signature)."""
    hashes, _serialization, ec, utils = _crypto()
    der_sig = priv.sign(nonce.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
    r, s = utils.decode_dss_signature(der_sig)
    raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return base64.b64encode(raw).decode("ascii")


def is_local_host_url(server_url: str) -> bool:
    host = (urlparse(server_url).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def load_cookie() -> str:
    sp = _session_path()
    if not sp.exists():
        return ""
    try:
        data = json.loads(sp.read_text(encoding="utf-8"))
        return str(data.get("cookie") or "")
    except Exception:
        return ""


def save_cookie(token: str) -> None:
    if not token:
        return
    sp = _session_path()
    tmp = sp.with_suffix(".tmp")
    tmp.write_text(json.dumps({"cookie": token}) + "\n", encoding="utf-8")
    tmp.replace(sp)
    _chmod_private(sp)


def extract_cookie_from_response(resp: httpx.Response) -> Optional[str]:
    val = resp.cookies.get(COOKIE_NAME)
    if val:
        return val
    for hdr in resp.headers.get_list("set-cookie"):
        prefix = f"{COOKIE_NAME}="
        if hdr.startswith(prefix):
            raw = hdr[len(prefix):].split(";", 1)[0].strip()
            if raw:
                return raw
    return None


def pair_device(
    code: str,
    server_url: Optional[str] = None,
    device_name: Optional[str] = None,
    verify_tls: Optional[bool] = None,
) -> Dict[str, Any]:
    """Pairs this voice node with the PixelBro Brain using an 8-character code."""
    cfg = config.load()
    base = (server_url or cfg["server_url"]).rstrip("/")
    name = (device_name or cfg["device_name"]).strip() or "Lenovo Legion Voice"
    verify = cfg["verify_tls"] if verify_tls is None else verify_tls

    _, spki_b64 = ensure_keypair()
    payload: Dict[str, Any] = {
        "code": code.strip(),
        "device_name": name,
    }
    if base.lower().startswith("https://") or is_local_host_url(base):
        payload["public_key"] = spki_b64

    with httpx.Client(base_url=base, verify=verify, timeout=20.0, headers={"User-Agent": USER_AGENT}) as client:
        resp = client.post("/api/v1/auth/pair", json=payload)
        if resp.status_code != 200:
            try:
                detail = resp.json().get("detail") or resp.text
            except Exception:
                detail = resp.text
            raise RuntimeError(f"Pairing failed ({resp.status_code}): {detail}")
        data = resp.json()
        cookie = extract_cookie_from_response(resp)
        if cookie:
            save_cookie(cookie)
        device = data.get("device") or {}
        cfg["server_url"] = base
        cfg["device_name"] = device.get("device_name") or name
        cfg["device_id"] = device.get("device_id") or ""
        cfg["verify_tls"] = verify
        config.save(cfg)
        return data


def key_login(client: httpx.Client, device_id: str) -> str:
    """Authenticates using the stored P-256 device key and saves the fresh session cookie."""
    if not device_id:
        raise RuntimeError("Voice node is not paired yet. Run: python -m pixelbro_voice pair --code <CODE>")
    priv, _ = ensure_keypair()
    ch = client.post("/api/v1/auth/challenge", json={"device_id": device_id})
    if ch.status_code != 200:
        raise RuntimeError(f"Auth challenge failed ({ch.status_code}): {ch.text[:200]}")
    nonce = ch.json().get("nonce") or ""
    if not nonce:
        raise RuntimeError("Auth challenge returned no nonce")
    sig = sign_nonce(priv, nonce)
    login = client.post("/api/v1/auth/key-login", json={
        "device_id": device_id,
        "nonce": nonce,
        "signature": sig,
    })
    if login.status_code != 200:
        raise RuntimeError(f"Device key login failed ({login.status_code}): {login.text[:200]}")
    cookie = extract_cookie_from_response(login)
    if not cookie:
        raise RuntimeError("Device key login succeeded but no session cookie was returned")
    save_cookie(cookie)
    return cookie
