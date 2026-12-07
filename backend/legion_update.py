"""Remote updates for the Legion's worker, signed on this Mac.

The signing key (Ed25519) lives in certs/legion_update.key, encrypted with scrypt + AES-256 under a passphrase. Its
owner chose to have the passphrase remembered on this Mac (certs/legion_update.pass, owner-only) so updates are one
click; they can forget it again, and then it's typed for each update. Its public key is written
to legion_worker/update_key.pub, and the PC's installer pins it from there, so only someone at the PC can change
which key the PC trusts. An update is the worker package (legion_worker/worker/pixelbro_worker) as a zip, plus a
signed manifest with a build number (newer only) and every file's SHA-256. See legion_worker/.../update.py.

openssl does the cryptography (this environment has no `cryptography` package); the passphrase reaches it through a
pipe, never the command line or environment.
"""

import asyncio
import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from . import legion

PROJECT = Path(__file__).resolve().parent.parent
KEY_PATH = PROJECT / "certs" / "legion_update.key"
WORKER_DIR = PROJECT / "legion_worker"
PKG_DIR = WORKER_DIR / "worker" / "pixelbro_worker"
REQUIREMENTS = WORKER_DIR / "worker" / "requirements.txt"
PUB_PATH = WORKER_DIR / "update_key.pub"
PASS_PATH = PROJECT / "certs" / "legion_update.pass"
ALLOWED_EXT = {".py", ".html", ".ico", ".txt", ".json", ".css", ".js", ".png", ".svg"}  # same as the worker
MIN_PASSPHRASE = 12
FAIL_LIMIT, LOCKOUT_SEC = 5, 15 * 60
_fails: List[float] = []
_busy = asyncio.Lock()


class UpdateError(Exception):
    pass


# ------------------------------------------------------------------ openssl
def _openssl() -> str:
    """An OpenSSL 3+ (Ed25519 signing with scrypt-protected keys); macOS's own LibreSSL can't."""
    for exe in ("/opt/homebrew/bin/openssl", "/usr/local/bin/openssl", shutil.which("openssl") or ""):
        if exe and os.path.exists(exe):
            try:
                out = subprocess.run([exe, "version"], capture_output=True, text=True, timeout=10).stdout
            except (OSError, subprocess.SubprocessError):
                continue
            m = re.match(r"OpenSSL (\d+)\.", out)
            if m and int(m.group(1)) >= 3:
                return exe
    raise UpdateError("Signing updates needs OpenSSL 3 or newer (brew install openssl).")


def _run_with_secret(cmd: List[str], secret: str, stdin: Optional[bytes] = None) -> subprocess.CompletedProcess:
    """Runs openssl with the passphrase on a private pipe (`fd:N` in cmd is replaced with the real fd)."""
    r_fd, w_fd = os.pipe()
    try:
        os.write(w_fd, secret.encode() + b"\n")
        os.close(w_fd)
        w_fd = -1
        cmd = [c.replace("fd:N", f"fd:{r_fd}") for c in cmd]
        return subprocess.run(cmd, input=stdin, capture_output=True, timeout=120, pass_fds=(r_fd,))
    finally:
        os.close(r_fd)
        if w_fd >= 0:
            os.close(w_fd)


def _check_lockout() -> None:
    now = time.time()
    _fails[:] = [t for t in _fails if now - t < LOCKOUT_SEC]
    if len(_fails) >= FAIL_LIMIT:
        raise UpdateError(f"Too many wrong passphrases. Try again in {int((LOCKOUT_SEC - (now - _fails[0])) / 60) + 1} minutes.")


# ------------------------------------------------------------------ key
def key_set() -> bool:
    return KEY_PATH.is_file()


def create_key(passphrase: str, replace: bool = False, keep: bool = True) -> Dict[str, Any]:
    if len(passphrase or "") < MIN_PASSPHRASE:
        raise UpdateError(f"Use a passphrase of at least {MIN_PASSPHRASE} characters.")
    if key_set() and not replace:
        raise UpdateError("An update key already exists.")
    exe = _openssl()
    gen = subprocess.run([exe, "genpkey", "-algorithm", "ed25519"], capture_output=True, timeout=60)
    if gen.returncode != 0:
        raise UpdateError("openssl couldn't create a key.")
    # The unlocked key only ever exists in this pipe; it's encrypted (scrypt + AES-256) before reaching the disk
    enc = _run_with_secret([exe, "pkcs8", "-topk8", "-scrypt", "-v2", "aes-256-cbc", "-passout", "fd:N"],
                           passphrase, stdin=gen.stdout)
    if enc.returncode != 0 or b"ENCRYPTED PRIVATE KEY" not in enc.stdout:
        raise UpdateError("openssl couldn't encrypt the key.")
    pub = _run_with_secret([exe, "pkey", "-passin", "fd:N", "-pubout"], passphrase, stdin=enc.stdout)
    if pub.returncode != 0 or b"PUBLIC KEY" not in pub.stdout:
        raise UpdateError("openssl couldn't read the new key back.")
    _write_private(KEY_PATH, enc.stdout)
    PUB_PATH.write_bytes(pub.stdout)
    if keep:
        _write_private(PASS_PATH, passphrase.encode())
    else:
        PASS_PATH.unlink(missing_ok=True)
    return status_local()


def remembered() -> bool:
    return PASS_PATH.is_file()


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(mode=0o700, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def remember(passphrase: str) -> Dict[str, Any]:
    """Keeps the passphrase on this Mac (owner-only file) so updates need no typing. Checked first."""
    _sign(passphrase, b"pixelbro passphrase check")  # raises if it doesn't unlock the key
    _write_private(PASS_PATH, passphrase.encode())
    return status_local()


def forget() -> Dict[str, Any]:
    PASS_PATH.unlink(missing_ok=True)
    return status_local()


def _passphrase(given: str = "") -> str:
    """The server-made passphrase (backend/keyvault.py); nobody types one any more. A key that doesn't exist yet
    (fresh install) is created here with a generated passphrase (the worker installer then pins its public key)."""
    from . import keyvault

    if not key_set():
        create_key(keyvault.new_secret(), keep=True)
    try:
        return keyvault.secret("legion_update")
    except keyvault.VaultError as exc:
        raise UpdateError(str(exc))


def _sign(passphrase: str, data: bytes) -> bytes:
    _check_lockout()
    if not key_set():
        raise UpdateError("Set an update passphrase first.")
    exe = _openssl()
    with tempfile.TemporaryDirectory() as d:
        src, out = os.path.join(d, "manifest"), os.path.join(d, "sig")
        Path(src).write_bytes(data)
        r = _run_with_secret([exe, "pkeyutl", "-sign", "-inkey", str(KEY_PATH), "-passin", "fd:N", "-rawin",
                              "-in", src, "-out", out], passphrase)
        if r.returncode != 0 or not os.path.exists(out):
            _fails.append(time.time())
            raise UpdateError("That passphrase doesn't unlock the update key.")
        sig = Path(out).read_bytes()
    _fails.clear()
    if len(sig) != 64:
        raise UpdateError("openssl produced an unexpected signature.")
    return sig


# ------------------------------------------------------------------ package
def _file_list() -> Dict[str, str]:
    """Same selection and hashing as the worker's update.py, so the two code hashes compare."""
    out: Dict[str, str] = {}
    for p in sorted(PKG_DIR.rglob("*")):
        rel = p.relative_to(PKG_DIR).as_posix()
        if not p.is_file() or "__pycache__" in rel.split("/") or any(part.startswith(".") for part in rel.split("/")):
            continue
        if p.suffix.lower() in ALLOWED_EXT:
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _code_hash(files: Dict[str, str]) -> str:
    return hashlib.sha256("\n".join(f"{k}:{v}" for k, v in sorted(files.items())).encode()).hexdigest()


def local_version() -> str:
    m = re.search(r'__version__\s*=\s*"([^"]+)"', (PKG_DIR / "__init__.py").read_text(encoding="utf-8"))
    return m.group(1) if m else "?"


_hash_cache: Dict[str, Any] = {"at": 0.0, "v": ""}


def local_code_hash() -> str:
    if time.time() - _hash_cache["at"] > 30:
        _hash_cache.update(at=time.time(), v=_code_hash(_file_list()))
    return _hash_cache["v"]


def local_build(files: Optional[Dict[str, str]] = None) -> int:
    """The build number the worker code as it is now gets when it's packaged: the time its newest file was saved,
    and always above the build the Legion runs. Known before installing, so the update shows its build number."""
    files = files if files is not None else _file_list()
    times = [int((PKG_DIR / rel).stat().st_mtime) for rel in files]
    if REQUIREMENTS.is_file():
        times.append(int(REQUIREMENTS.stat().st_mtime))
    running = int(((legion._health.get("data") or {}).get("update") or {}).get("build") or 0)
    return max(max(times, default=int(time.time())), running + 1)


def build_package() -> Dict[str, Any]:
    files = _file_list()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in files:
            z.write(PKG_DIR / rel, rel)
    req = REQUIREMENTS.read_text(encoding="utf-8")
    # The package list travels inside the signed manifest: the PC installs it when it differs from its own
    manifest = {"format": 1, "build": local_build(files), "version": local_version(), "files": files,
                "requirements": hashlib.sha256(req.encode()).hexdigest(), "requirements_text": req,
                "code_hash": _code_hash(files)}
    return {"manifest": json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode(), "package": buf.getvalue(),
            "info": manifest}


# ------------------------------------------------------------------ status / push
def status_local() -> Dict[str, Any]:
    return {"key_set": key_set(), "remembered": remembered(), "local_version": local_version(),
            "local_code_hash": local_code_hash()}


def update_available(health: Optional[Dict[str, Any]] = None) -> bool:
    """True when the paired PC can take signed updates and runs different code than this Mac has."""
    h = health if health is not None else (legion._health.get("data") or {})
    up = h.get("update") or {}
    return bool(key_set() and up.get("supported") and up.get("key") and up.get("code_hash")
                and up.get("code_hash") != local_code_hash())


def status() -> Dict[str, Any]:
    h = legion._health.get("data") or {}
    up = h.get("update") or {}
    legion_state = ("offline" if not h else "no updater" if not up.get("supported")
                    else "no key" if not up.get("key") else "ready")
    return {**status_local(), "online": bool(h), "legion_version": h.get("version", ""), "legion_build": up.get("build", 0),
            "legion_state": legion_state, "last": up.get("last") or {}, "update_available": update_available(h),
            "local_build": local_build() if update_available(h) else None,
            "busy": _busy.locked()}


async def push(passphrase: str) -> Dict[str, Any]:
    """Signs the worker code (on the server, with its own key) and installs it on the PC; waits for the PC to come
    back running it."""
    if _busy.locked():
        raise UpdateError("An update is already being sent.")
    async with _busy:
        snap = await legion.status_snapshot(refresh=True)
        if not snap.get("online"):
            raise UpdateError("The Legion isn't reachable right now.")
        up = (snap.get("health") or {}).get("update") or {}
        if not up.get("supported"):
            raise UpdateError("The worker on the PC is too old to update itself: install it from the folder once.")
        if not up.get("key"):
            raise UpdateError("The PC doesn't have the update key yet: copy the legion_worker folder over and run "
                              "the installer once.")
        if (snap.get("health") or {}).get("busy"):
            raise UpdateError("The Legion is in the middle of a job. Try again when it's idle.")
        pkg = await asyncio.to_thread(build_package)
        sig = await asyncio.to_thread(_sign, _passphrase(passphrase), pkg["manifest"])
        body = {"manifest": base64.b64encode(pkg["manifest"]).decode(), "signature": base64.b64encode(sig).decode(),
                "package": base64.b64encode(pkg["package"]).decode()}
        try:
            async with legion.client(timeout=httpx.Timeout(120.0, connect=8.0)) as c:
                r = await c.post("/v1/update", json=body)
        except httpx.HTTPError as exc:
            raise UpdateError(f"Couldn't send the update: {legion._friendly(exc)}")
        if r.status_code != 200:
            try:
                detail = r.json().get("detail") or f"HTTP {r.status_code}"
            except ValueError:
                detail = f"HTTP {r.status_code}"
            raise UpdateError(f"The PC refused the update: {detail}")
        want = pkg["info"]["code_hash"]
        packages = bool(r.json().get("packages"))
        deadline = time.time() + (45 * 60 if packages else 120)  # installing Python packages can take a while
        await asyncio.sleep(6)
        while time.time() < deadline:
            s = await legion.status_snapshot(refresh=True)
            got = ((s.get("health") or {}).get("update") or {})
            if got.get("code_hash") == want:
                return {"ok": True, "version": pkg["info"]["version"], "build": pkg["info"]["build"]}
            last = got.get("last") or {}
            if last.get("result") == "failed" and last.get("build") == pkg["info"]["build"]:
                raise UpdateError(f"The PC couldn't install the update: {last.get('why') or 'unknown error'}. It kept "
                                  "the previous version.")
            if last.get("result") == "rolled back" and last.get("build") == pkg["info"]["build"]:
                raise UpdateError("The PC installed the update, but the new code wouldn't stay running, so it went "
                                  "back to the previous version.")
            await asyncio.sleep(4)
        raise UpdateError("The PC accepted the update but hasn't come back running it yet. Check it in a minute.")


# ------------------------------------------------------------------ waiting for an offline Legion
# A worker release deployed while the Legion is off stays in the server's legion_worker folder; this sends it once the
# PC is back online and idle (one attempt per hour at most if the PC turns it down).
PENDING_FLAG = Path(__file__).resolve().parent.parent / "cache" / "legion_update_pending"


def mark_pending(reason: str) -> None:
    PENDING_FLAG.parent.mkdir(parents=True, exist_ok=True)
    PENDING_FLAG.write_text(json.dumps({"since": time.time(), "reason": reason[:300]}), encoding="utf-8")


def pending() -> bool:
    return PENDING_FLAG.is_file()


async def send_when_online_loop(check_every_sec: float = 60.0) -> None:
    last_try = 0.0
    while True:
        await asyncio.sleep(check_every_sec)
        if not pending() or _busy.locked() or time.time() - last_try < 3600:
            continue
        try:
            snap = await legion.status_snapshot(refresh=True)
            h = snap.get("health") or {}
            if not snap.get("online") or h.get("busy"):
                continue
            if not update_available(h):
                PENDING_FLAG.unlink(missing_ok=True)  # it already runs this code
                continue
            last_try = time.time()
            res = await push("")
            PENDING_FLAG.unlink(missing_ok=True)
            print(f"[legion] the waiting worker update was installed (build {res.get('build')})", flush=True)
        except Exception as exc:
            print(f"[legion] sending the waiting worker update failed, trying again in an hour: {exc}", flush=True)
