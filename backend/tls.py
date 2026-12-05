"""
Built-in HTTPS for remote devices.

PixelBro runs its own small certificate authority (CA). Each remote device installs the CA once
(iPhone profile / certificate download from /trust); after that the server certificate, which is
re-issued automatically whenever the LAN or public IP changes, is trusted like any other site.

Also verifies ECDSA P-256 signatures from browser device keys (WebCrypto) with the system `openssl`,
so no extra Python dependencies are needed.
"""

import base64
import hashlib
import ipaddress
import json
import os
import re
import socket
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CERT_DIR = PROJECT_ROOT / "certs"
CA_KEY = CERT_DIR / "pixelbro-ca.key"
CA_CERT = CERT_DIR / "pixelbro-ca.pem"
SERVER_KEY = CERT_DIR / "server.key"
SERVER_CERT = CERT_DIR / "server.pem"
SERVER_META = CERT_DIR / "server.json"

CA_DAYS = 3650
SERVER_DAYS = 397  # Apple rejects TLS server certificates valid for more than 398 days
RENEW_BEFORE_SEC = 30 * 24 * 3600

_OPENSSL = "/usr/bin/openssl" if Path("/usr/bin/openssl").exists() else "openssl"


def _run(*args: str, input_bytes: Optional[bytes] = None) -> bytes:
    return subprocess.run(
        [_OPENSSL, *args], input=input_bytes, capture_output=True, check=True, timeout=30
    ).stdout


def _ensure_dir() -> None:
    CERT_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(CERT_DIR, 0o700)


def _write_private(path: Path) -> None:
    os.chmod(path, 0o600)


def ensure_ca() -> None:
    """Creates the PixelBro root CA on first run (EC P-256, 10 years)."""
    _ensure_dir()
    if CA_KEY.exists() and CA_CERT.exists():
        return
    _run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(CA_KEY))
    _write_private(CA_KEY)
    with tempfile.NamedTemporaryFile("w", suffix=".cnf", delete=False) as cnf:
        cnf.write(
            "[req]\ndistinguished_name=dn\nprompt=no\n[dn]\nCN=PixelBro Local Root CA\nO=PixelBro\n"
            "[v3_ca]\nbasicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\n"
            "subjectKeyIdentifier=hash\n"
            # Name-constrained: it can only vouch for this Mac's local names and private addresses, so even a leaked
            # key could never impersonate a real website on a device that trusts it.
            "nameConstraints=critical,permitted;DNS:localhost,permitted;DNS:local,permitted;DNS:.local,"
            "permitted;IP:127.0.0.0/255.0.0.0,permitted;IP:10.0.0.0/255.0.0.0,"
            "permitted;IP:172.16.0.0/255.240.0.0,permitted;IP:192.168.0.0/255.255.0.0\n"
        )
        cnf_path = cnf.name
    try:
        _run(
            "req", "-x509", "-new", "-key", str(CA_KEY), "-sha256", "-days", str(CA_DAYS),
            "-config", cnf_path, "-extensions", "v3_ca", "-out", str(CA_CERT),
        )
    finally:
        os.unlink(cnf_path)


def current_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        finally:
            s.close()
    except Exception:
        return "127.0.0.1"


def current_public_ip(timeout: float = 3.0) -> str:
    try:
        import httpx

        r = httpx.get("https://api.ipify.org?format=json", timeout=timeout)
        if r.status_code == 200:
            ip = r.json().get("ip", "")
            if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip):
                return ip
    except Exception:
        pass
    return ""


def desired_names(lan_ip: str, public_ip: str) -> Dict[str, List[str]]:
    host = socket.gethostname().split(".")[0].lower()
    dns = sorted({"localhost", f"{host}.local"})
    # Private addresses only: the local CA is name-constrained to them (a public IP would make the whole
    # certificate invalid). Reaching PixelBro from outside uses the Let's Encrypt domain certificate.
    def private(ip: str) -> bool:
        try:
            return ipaddress.ip_address(ip).is_private
        except ValueError:
            return False

    ips = sorted({ip for ip in ("127.0.0.1", lan_ip, public_ip) if ip and private(ip)})
    return {"dns": dns, "ips": ips}


def _read_meta() -> Dict:
    try:
        return json.loads(SERVER_META.read_text())
    except Exception:
        return {}


def server_cert_needs_renewal(names: Dict[str, List[str]]) -> bool:
    meta = _read_meta()
    if not (SERVER_KEY.exists() and SERVER_CERT.exists()):
        return True
    if meta.get("dns") != names["dns"] or meta.get("ips") != names["ips"]:
        return True
    return float(meta.get("not_after", 0)) - time.time() < RENEW_BEFORE_SEC


def ensure_server_cert(lan_ip: Optional[str] = None, public_ip: Optional[str] = None) -> Dict[str, List[str]]:
    """Issues (or re-issues) the server certificate for the current names. Returns the names covered."""
    ensure_ca()
    lan_ip = lan_ip or current_lan_ip()
    if public_ip is None:
        public_ip = current_public_ip() or _read_meta().get("public_ip", "")
    names = desired_names(lan_ip, public_ip)
    if not server_cert_needs_renewal(names):
        return names

    san = ",".join([f"DNS:{d}" for d in names["dns"]] + [f"IP:{i}" for i in names["ips"]])
    _run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(SERVER_KEY))
    _write_private(SERVER_KEY)
    with tempfile.TemporaryDirectory() as tmp:
        csr = Path(tmp) / "server.csr"
        ext = Path(tmp) / "server.ext"
        cnf = Path(tmp) / "req.cnf"
        cnf.write_text("[req]\ndistinguished_name=dn\nprompt=no\n[dn]\nCN=PixelBro\nO=PixelBro\n")
        ext.write_text(
            "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
            f"extendedKeyUsage=serverAuth\nsubjectAltName={san}\n"
        )
        _run("req", "-new", "-key", str(SERVER_KEY), "-config", str(cnf), "-out", str(csr))
        _run(
            "x509", "-req", "-in", str(csr), "-CA", str(CA_CERT), "-CAkey", str(CA_KEY),
            "-CAcreateserial", "-CAserial", str(CERT_DIR / "pixelbro-ca.srl"),
            "-days", str(SERVER_DAYS), "-sha256", "-extfile", str(ext), "-out", str(SERVER_CERT),
        )
    SERVER_META.write_text(
        json.dumps({**names, "public_ip": public_ip, "lan_ip": lan_ip, "issued_at": time.time(),
                    "not_after": time.time() + SERVER_DAYS * 86400})
    )
    return names


def ca_der() -> bytes:
    return _run("x509", "-in", str(CA_CERT), "-outform", "DER")


def ca_fingerprint() -> str:
    """SHA-256 fingerprint of the CA, shown on the host and the install page so it can be compared."""
    digest = hashlib.sha256(ca_der()).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def ca_mobileconfig() -> bytes:
    """Unsigned iOS configuration profile that installs the PixelBro root CA."""
    der = ca_der()
    fp = hashlib.sha256(der).hexdigest()
    payload_uuid = str(uuid.UUID(fp[:32])).upper()
    profile_uuid = str(uuid.UUID(fp[32:64])).upper()
    b64 = base64.encodebytes(der).decode("ascii")
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>PayloadContent</key>
  <array>
    <dict>
      <key>PayloadCertificateFileName</key><string>pixelbro-ca.cer</string>
      <key>PayloadContent</key><data>
{b64}</data>
      <key>PayloadDescription</key><string>Lets this device trust the PixelBro server's HTTPS certificate.</string>
      <key>PayloadDisplayName</key><string>PixelBro Local Root CA</string>
      <key>PayloadIdentifier</key><string>ai.pixelbro.local.ca.{payload_uuid}</string>
      <key>PayloadType</key><string>com.apple.security.root</string>
      <key>PayloadUUID</key><string>{payload_uuid}</string>
      <key>PayloadVersion</key><integer>1</integer>
    </dict>
  </array>
  <key>PayloadDisplayName</key><string>PixelBro Secure Connection</string>
  <key>PayloadDescription</key><string>Installs the certificate PixelBro uses for encrypted connections.</string>
  <key>PayloadIdentifier</key><string>ai.pixelbro.local.profile.{profile_uuid}</string>
  <key>PayloadOrganization</key><string>PixelBro</string>
  <key>PayloadRemovalDisallowed</key><false/>
  <key>PayloadType</key><string>Configuration</string>
  <key>PayloadUUID</key><string>{profile_uuid}</string>
  <key>PayloadVersion</key><integer>1</integer>
</dict>
</plist>
"""
    return xml.encode("utf-8")


# ==================== DEVICE KEY SIGNATURES (WebCrypto ECDSA P-256) ====================
# SubjectPublicKeyInfo prefix for an uncompressed P-256 public key (id-ecPublicKey + prime256v1).
_P256_SPKI_PREFIX = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")


def parse_device_public_key(spki_b64: str) -> Optional[bytes]:
    """Accepts only a base64 SPKI P-256 public key (91 bytes) as exported by WebCrypto."""
    try:
        der = base64.b64decode(spki_b64, validate=True)
    except Exception:
        return None
    if len(der) != 91 or not der.startswith(_P256_SPKI_PREFIX) or der[26] != 0x04:
        return None
    return der


def _der_int(b: bytes) -> bytes:
    b = b.lstrip(b"\x00") or b"\x00"
    if b[0] & 0x80:
        b = b"\x00" + b
    return b"\x02" + bytes([len(b)]) + b


def verify_device_signature(spki_der: bytes, message: bytes, raw_sig: bytes) -> bool:
    """Verifies a WebCrypto ECDSA P-256 / SHA-256 signature (raw r||s, 64 bytes)."""
    if len(raw_sig) != 64 or len(spki_der) != 91:
        return False
    body = _der_int(raw_sig[:32]) + _der_int(raw_sig[32:])
    der_sig = b"\x30" + bytes([len(body)]) + body
    pem = (
        "-----BEGIN PUBLIC KEY-----\n"
        + "\n".join(base64.b64encode(spki_der).decode()[i:i + 64] for i in range(0, 124, 64))
        + "\n-----END PUBLIC KEY-----\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        kp, sp, mp = Path(tmp) / "k.pem", Path(tmp) / "s.der", Path(tmp) / "m.bin"
        kp.write_text(pem)
        sp.write_bytes(der_sig)
        mp.write_bytes(message)
        res = subprocess.run(
            [_OPENSSL, "dgst", "-sha256", "-verify", str(kp), "-signature", str(sp), str(mp)],
            capture_output=True, timeout=10,
        )
    return res.returncode == 0 and b"Verified OK" in res.stdout
