"""
Signing keys and their passphrases, generated and kept by the server (since 2026-11-19; nothing is signed on the
Mac any more and nobody types a passphrase).

Keys (Ed25519, encrypted on disk with scrypt + AES-256, each with its own passphrase file, all 0600 in certs/):
  - ios_update     signs the app screens for the iPhone and Android apps (public key pinned in both app builds)
  - legion_update  signs the GPU helpers' worker code (public key pinned by the worker installer)
The passphrase of each is a long random secret the server made itself. maintain() (at every start) re-encrypts a key
whose passphrase isn't server-made (the old hand-picked one) under a fresh secret. The key pair itself never changes,
so phones and helpers keep trusting it without reinstalling. A key that doesn't exist yet is created with a
generated secret (fresh installs).
"""
import os
import secrets
import subprocess
from pathlib import Path
from typing import Dict, List

PROJECT = Path(__file__).resolve().parent.parent
CERTS = PROJECT / "certs"
NAMES = ("ios_update", "legion_update")
SECRET_BYTES = 36  # -> 48 url-safe characters; hand-picked passphrases were 12


class VaultError(Exception):
    pass


def key_path(name: str) -> Path:
    return CERTS / f"{name}.key"


def secret_path(name: str) -> Path:
    return CERTS / f"{name}.pass"


def new_secret() -> str:
    return secrets.token_urlsafe(SECRET_BYTES)


def server_made(name: str) -> bool:
    try:
        return len(secret_path(name).read_text(encoding="utf-8").strip()) >= 40
    except OSError:
        return False


def secret(name: str) -> str:
    try:
        return secret_path(name).read_text(encoding="utf-8").rstrip("\n")
    except OSError:
        raise VaultError(f"The {name.replace('_', ' ')} passphrase is missing on the server.")


def _openssl() -> str:
    from .legion_update import _openssl as find

    return find()


def _run(cmd: List[str], secret_in: str = "", secret_out: str = "", stdin: bytes = b"") -> subprocess.CompletedProcess:
    """openssl with passphrases on private pipes: fd:IN / fd:OUT in cmd become the real descriptors."""
    fds: List[int] = []
    try:
        mapping = {}
        for tag, value in (("fd:IN", secret_in), ("fd:OUT", secret_out)):
            if value:
                r, w = os.pipe()
                os.write(w, value.encode() + b"\n")
                os.close(w)
                fds.append(r)
                mapping[tag] = f"fd:{r}"
        cmd = [mapping.get(c, c) for c in cmd]
        return subprocess.run(cmd, input=stdin, capture_output=True, timeout=120, pass_fds=tuple(fds))
    finally:
        for fd in fds:
            os.close(fd)


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(mode=0o700, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def public_key(name: str, pw: str) -> bytes:
    r = _run([_openssl(), "pkey", "-in", str(key_path(name)), "-passin", "fd:IN", "-pubout"], secret_in=pw)
    if r.returncode != 0 or b"PUBLIC KEY" not in r.stdout:
        raise VaultError(f"The {name} passphrase on the server doesn't unlock its key.")
    return r.stdout


def rotate(name: str) -> None:
    """Re-encrypts the key under a fresh server-made secret (same key pair). Verified before anything is replaced;
    the old pair is restored if the new one doesn't unlock."""
    exe, kp, sp = _openssl(), key_path(name), secret_path(name)
    old_pw, old_key = secret(name), kp.read_bytes()
    pub = public_key(name, old_pw)
    new_pw = new_secret()
    r = _run([exe, "pkcs8", "-topk8", "-scrypt", "-v2", "aes-256-cbc", "-in", str(kp), "-passin", "fd:IN",
              "-passout", "fd:OUT"], secret_in=old_pw, secret_out=new_pw)
    if r.returncode != 0 or b"ENCRYPTED PRIVATE KEY" not in r.stdout:
        raise VaultError(f"openssl couldn't re-encrypt the {name} key.")
    _write_private(kp, r.stdout)
    _write_private(sp, new_pw.encode())
    try:
        if public_key(name, new_pw) != pub:
            raise VaultError("public key changed")
    except VaultError:
        _write_private(kp, old_key)
        _write_private(sp, old_pw.encode())
        raise


def maintain() -> Dict[str, str]:
    """At start: every existing key gets a server-made passphrase. Returns what happened per key."""
    out: Dict[str, str] = {}
    for name in NAMES:
        if not key_path(name).is_file():
            out[name] = "no key yet (made with a generated passphrase when first needed)"
        elif not secret_path(name).is_file():
            out[name] = "passphrase missing: can't sign until it's restored"
        elif server_made(name):
            out[name] = "ok"
        else:
            try:
                rotate(name)
                out[name] = "now protected by a server-made passphrase"
            except Exception as exc:
                out[name] = f"couldn't switch to a server-made passphrase: {exc}"
    return out


def status() -> Dict[str, Dict[str, bool]]:
    return {n: {"key": key_path(n).is_file(), "managed": key_path(n).is_file() and server_made(n)} for n in NAMES}
