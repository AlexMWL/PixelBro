"""TLS certificate, request authentication and pairing.

- The worker serves HTTPS with its own self-signed certificate. The Mac pins that exact certificate when it pairs,
  so nothing else on the network can pose as the worker or read the traffic.
- Every request carries `Authorization: Bearer <pairing code>`.
- Pairing (`POST /pair`, no code sent): the Mac sends a random nonce; the worker answers with
  HMAC-SHA256(code, nonce + SHA-256(its certificate)). Only a worker that knows the code can produce it, and it is
  bound to the certificate the Mac is talking to, so a machine in the middle can't pass itself off as the worker.
  The Mac sends the code itself only after this check, over the pinned connection.
- Repeated bad codes from one address are locked out for a while.
"""

import datetime
import hashlib
import hmac
import ipaddress
import socket
import time
from typing import Dict, List, Tuple

from . import config

FAIL_WINDOW_SEC = 600
FAIL_LIMIT = 10
LOCKOUT_SEC = 600


def _local_ips() -> List[str]:
    ips = {"127.0.0.1"}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ips)


def _openssl_certificate(name: str) -> None:
    """Fallback when the `cryptography` package is missing (it's always installed on the PC; this is for testing
    elsewhere): the same certificate made with the openssl command."""
    import shutil
    import subprocess
    import tempfile

    exe = shutil.which("openssl")
    if not exe:
        raise RuntimeError("Can't create the certificate: neither the cryptography package nor openssl is available.")
    sans = ",".join(["DNS:localhost"] + [f"IP:{ip}" for ip in _local_ips()])
    conf = (
        "[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n"
        f"[dn]\nCN=PixelBro Worker ({name})\n"
        "[ext]\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyAgreement\n"
        f"extendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\nsubjectAltName={sans}\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        cfg = f"{tmp}/req.cnf"
        with open(cfg, "w") as f:
            f.write(conf)
        subprocess.run([exe, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(config.KEY_PATH)],
                       check=True, capture_output=True)
        subprocess.run([exe, "req", "-new", "-x509", "-key", str(config.KEY_PATH), "-out", str(config.CERT_PATH),
                        "-days", "3650", "-sha256", "-config", cfg], check=True, capture_output=True)


def ensure_certificate(name: str, force: bool = False) -> bytes:
    """Creates the worker's key and self-signed certificate (P-256, 10 years) if missing; returns the cert (DER)."""
    config.ensure_dirs()
    if config.CERT_PATH.exists() and config.KEY_PATH.exists() and not force:
        return cert_der()
    try:
        import cryptography  # noqa: F401
    except ImportError:
        _openssl_certificate(name)
        if not config.IS_WINDOWS:
            import os
            os.chmod(config.KEY_PATH, 0o600)
        return cert_der()
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    host = socket.gethostname() or "pixelbro-worker"
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"PixelBro Worker ({name})"[:64])])
    now = datetime.datetime.now(datetime.timezone.utc)
    san: List[x509.GeneralName] = [x509.DNSName("localhost")]
    try:
        san.append(x509.DNSName(host.encode("idna").decode()))
    except UnicodeError:
        pass
    for ip in _local_ips():
        san.append(x509.IPAddress(ipaddress.ip_address(ip)))
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=False, content_commitment=False,
                                     data_encipherment=False, key_agreement=True, key_cert_sign=False, crl_sign=False,
                                     encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(ski, critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski), critical=False)
        .sign(key, hashes.SHA256())
    )
    config.KEY_PATH.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    config.CERT_PATH.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    if not config.IS_WINDOWS:
        import os
        os.chmod(config.KEY_PATH, 0o600)
    return cert.public_bytes(serialization.Encoding.DER)


def cert_der() -> bytes:
    import ssl

    return ssl.PEM_cert_to_DER_cert(config.CERT_PATH.read_text(encoding="ascii"))


def fingerprint(der: bytes) -> str:
    digest = hashlib.sha256(der).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def pair_proof(token: str, nonce_hex: str, der: bytes) -> str:
    nonce = bytes.fromhex(nonce_hex)
    return hmac.new(token.encode(), nonce + hashlib.sha256(der).digest(), hashlib.sha256).hexdigest()


class AuthGuard:
    """Constant-time code check with a per-address lockout after repeated failures."""

    def __init__(self) -> None:
        self._fails: Dict[str, List[float]] = {}
        self._locked_until: Dict[str, float] = {}

    def locked(self, ip: str) -> bool:
        return self._locked_until.get(ip, 0) > time.time()

    def check(self, ip: str, header: str, token: str) -> Tuple[bool, str]:
        if self.locked(ip):
            return False, "Too many wrong pairing codes from this address. Try again in a few minutes."
        presented = header[7:].strip() if header.lower().startswith("bearer ") else ""
        if token and presented and hmac.compare_digest(config.normalize_code(presented).encode(), token.encode()):
            self._fails.pop(ip, None)
            return True, ""
        self.fail(ip)
        return False, "Wrong or missing pairing code."

    def fail(self, ip: str) -> None:
        now = time.time()
        recent = [t for t in self._fails.get(ip, []) if now - t < FAIL_WINDOW_SEC] + [now]
        self._fails[ip] = recent
        if len(recent) >= FAIL_LIMIT:
            self._locked_until[ip] = now + LOCKOUT_SEC
            self._fails.pop(ip, None)
