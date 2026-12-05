"""Signed remote updates for the PixelBro iPhone app, the same way as the Legion's worker.

The iPhone app is a fixed native shell (Xcode/PixelBro) that runs an updatable web bundle (ios_app/web). Native code
can't be replaced on iOS, so everything that changes often (screens, app logic) lives in the bundle, and the shell
keeps the device key, the pinned connection, Face ID and the on-device AI.

The bundle is signed with its own Ed25519 key, certs/ios_update.key (scrypt + AES under a passphrase, made exactly
like the Legion's). Its public key is written to ios_app/update_key.pub and copied into the Xcode project, so the
key the iPhone trusts is pinned by building the shell in Xcode: a hacked Mac can't make the phones trust a new key.
Publishing signs a manifest (build number, version, the minimum shell version, every file's SHA-256) and keeps the
release in ios_app/release/latest.json. Phones fetch it, check the signature and hashes, install it next to the old
version and go back by themselves if the new one doesn't start (Shell/WebAppStore.swift).
"""

import asyncio
import base64
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import legion_update as lu

PROJECT = Path(__file__).resolve().parent.parent
KEY_PATH = PROJECT / "certs" / "ios_update.key"
PASS_PATH = PROJECT / "certs" / "ios_update.pass"
APP_DIR = PROJECT / "ios_app"
WEB_DIR = APP_DIR / "web"
PUB_PATH = APP_DIR / "update_key.pub"
XCODE_PUB_PATH = PROJECT / "Xcode" / "PixelBro" / "PixelBro" / "Shell" / "update_key.pub"
RELEASE_PATH = APP_DIR / "release" / "latest.json"
ALLOWED_EXT = {".html", ".js", ".css", ".json", ".svg", ".png", ".jpg", ".webp", ".woff2", ".txt", ".ico"}
SAFE_PATH = re.compile(r"^[A-Za-z0-9_\-][A-Za-z0-9_\-./]*$")
MAX_BYTES = 20 * 1024 * 1024
APP_ID = "pixelbro-ios"
_busy = asyncio.Lock()
_fails: List[float] = []
# What each phone last said it runs (device_id -> report), for the status panel
reports: Dict[str, Dict[str, Any]] = {}


class UpdateError(Exception):
    pass


# ------------------------------------------------------------------ key (same scheme as the Legion's)
def key_set() -> bool:
    return KEY_PATH.is_file()


def remembered() -> bool:
    return PASS_PATH.is_file()


def _legion_passphrase() -> str:
    if lu.PASS_PATH.is_file():
        return lu.PASS_PATH.read_text(encoding="utf-8").rstrip("\n")
    raise UpdateError("The Legion's update passphrase isn't remembered on this Mac, so type a passphrase instead.")


def create_key(passphrase: str, replace: bool = False, keep: bool = True, use_legion: bool = False) -> Dict[str, Any]:
    if use_legion:
        passphrase = _legion_passphrase()
    if len(passphrase or "") < lu.MIN_PASSPHRASE:
        raise UpdateError(f"Use a passphrase of at least {lu.MIN_PASSPHRASE} characters.")
    if key_set() and not replace:
        raise UpdateError("An iPhone update key already exists.")
    exe = _exe()
    import subprocess

    gen = subprocess.run([exe, "genpkey", "-algorithm", "ed25519"], capture_output=True, timeout=60)
    if gen.returncode != 0:
        raise UpdateError("openssl couldn't create a key.")
    enc = lu._run_with_secret([exe, "pkcs8", "-topk8", "-scrypt", "-v2", "aes-256-cbc", "-passout", "fd:N"],
                              passphrase, stdin=gen.stdout)
    if enc.returncode != 0 or b"ENCRYPTED PRIVATE KEY" not in enc.stdout:
        raise UpdateError("openssl couldn't encrypt the key.")
    pub = lu._run_with_secret([exe, "pkey", "-passin", "fd:N", "-pubout"], passphrase, stdin=enc.stdout)
    if pub.returncode != 0 or b"PUBLIC KEY" not in pub.stdout:
        raise UpdateError("openssl couldn't read the new key back.")
    lu._write_private(KEY_PATH, enc.stdout)
    APP_DIR.mkdir(exist_ok=True)
    PUB_PATH.write_bytes(pub.stdout)
    # The Xcode project bundles this into the shell: building it once pins the key on the iPhone
    XCODE_PUB_PATH.parent.mkdir(parents=True, exist_ok=True)
    XCODE_PUB_PATH.write_bytes(pub.stdout)
    if keep:
        lu._write_private(PASS_PATH, passphrase.encode())
    else:
        PASS_PATH.unlink(missing_ok=True)
    return status()


def remember(passphrase: str, use_legion: bool = False) -> Dict[str, Any]:
    if use_legion:
        passphrase = _legion_passphrase()
    _sign(passphrase, b"pixelbro passphrase check")
    lu._write_private(PASS_PATH, passphrase.encode())
    return status()


def forget() -> Dict[str, Any]:
    PASS_PATH.unlink(missing_ok=True)
    return status()


def _exe() -> str:
    try:
        return lu._openssl()
    except lu.UpdateError as exc:
        raise UpdateError(str(exc))


def _passphrase(given: str = "") -> str:
    """The server-made passphrase (backend/keyvault.py); nobody types one any more. A key that doesn't exist yet
    (fresh install) is created here with a generated passphrase."""
    from . import keyvault

    if not key_set():
        create_key(keyvault.new_secret(), keep=True)
    try:
        return keyvault.secret("ios_update")
    except keyvault.VaultError as exc:
        raise UpdateError(str(exc))


def _check_lockout() -> None:
    now = time.time()
    _fails[:] = [t for t in _fails if now - t < lu.LOCKOUT_SEC]
    if len(_fails) >= lu.FAIL_LIMIT:
        mins = int((lu.LOCKOUT_SEC - (now - _fails[0])) / 60) + 1
        raise UpdateError(f"Too many wrong passphrases. Try again in {mins} minutes.")


def _sign(passphrase: str, data: bytes) -> bytes:
    _check_lockout()
    if not key_set():
        raise UpdateError("Create the iPhone update key first.")
    exe = _exe()
    with tempfile.TemporaryDirectory() as d:
        src, out = os.path.join(d, "manifest"), os.path.join(d, "sig")
        Path(src).write_bytes(data)
        for attempt in range(3):  # openssl now and then fails with the right passphrase (cause unknown): retry
            r = lu._run_with_secret([exe, "pkeyutl", "-sign", "-inkey", str(KEY_PATH), "-passin", "fd:N", "-rawin",
                                     "-in", src, "-out", out], passphrase)
            if r.returncode == 0 and os.path.exists(out):
                break
            time.sleep(1.5)
        if r.returncode != 0 or not os.path.exists(out):
            err = (r.stderr or b"").decode(errors="replace")
            # Only a real decryption failure counts toward the lockout; anything else is reported as it is
            if "bad decrypt" in err or "unable to load" in err.lower() or not err:
                _fails.append(time.time())
                raise UpdateError("That passphrase doesn't unlock the iPhone update key.")
            raise UpdateError(f"Signing failed: {err.strip().splitlines()[0][:200]}")
        sig = Path(out).read_bytes()
    _fails.clear()
    if len(sig) != 64:
        raise UpdateError("openssl produced an unexpected signature.")
    return sig


# ------------------------------------------------------------------ bundle
def app_info(root: Path = WEB_DIR) -> Dict[str, Any]:
    try:
        return json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def file_list(root: Path = WEB_DIR) -> Dict[str, str]:
    out: Dict[str, str] = {}
    total = 0
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if not p.is_file() or any(part.startswith(".") for part in rel.split("/")):
            continue
        if p.suffix.lower() not in ALLOWED_EXT or not SAFE_PATH.match(rel) or ".." in rel.split("/"):
            continue
        data = p.read_bytes()
        total += len(data)
        out[rel] = hashlib.sha256(data).hexdigest()
    if total > MAX_BYTES:
        raise UpdateError("The iPhone app bundle is over 20 MB.")
    return out


def code_hash(files: Dict[str, str]) -> str:
    return hashlib.sha256("\n".join(f"{k}:{v}" for k, v in sorted(files.items())).encode()).hexdigest()


def local_build(files: Optional[Dict[str, str]] = None) -> int:
    """The build number the bundle as it is now gets when it's published: the time its newest file was saved, and
    always above the published one. Known before publishing, so an update can be shown with its build number, and
    the same code keeps the same number."""
    files = files if files is not None else file_list()
    newest = max((int((WEB_DIR / rel).stat().st_mtime) for rel in files), default=int(time.time()))
    pub = release_info() or {}
    return max(newest, int(pub.get("build") or 0) + 1)


def build_manifest(build: Optional[int] = None, root: Path = WEB_DIR) -> Dict[str, Any]:
    files = file_list(root)
    if "index.html" not in files:
        raise UpdateError("The app bundle has no index.html.")
    info = app_info(root)
    return {"format": 1, "app": APP_ID, "build": int(build or time.time()), "version": str(info.get("version", "?")),
            "min_shell": int(info.get("min_shell", 1)), "files": files, "code_hash": code_hash(files),
            "created_at": int(time.time())}


def manifest_bytes(manifest: Dict[str, Any]) -> bytes:
    return json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()


def bundle_files(manifest: Dict[str, Any], root: Path = WEB_DIR) -> Dict[str, str]:
    return {rel: base64.b64encode((root / rel).read_bytes()).decode() for rel in manifest["files"]}


def factory_payload() -> Dict[str, Any]:
    """The copy built into the shell (no signature needed: it's inside the code-signed app)."""
    m = build_manifest(local_build())  # same numbering as publishing: newer code always means a higher build
    return {"manifest": m, "files": bundle_files(m)}


# ------------------------------------------------------------------ release
_release_cache: Dict[str, Any] = {"mtime": 0.0, "v": None}


def release() -> Optional[Dict[str, Any]]:
    try:
        mtime = RELEASE_PATH.stat().st_mtime
    except OSError:
        return None
    if _release_cache["mtime"] != mtime:
        try:
            _release_cache.update(mtime=mtime, v=json.loads(RELEASE_PATH.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None
    return _release_cache["v"]


def release_info() -> Dict[str, Any]:
    r = release()
    if not r:
        return {}
    m = json.loads(base64.b64decode(r["manifest"]))
    return {"build": m["build"], "version": m["version"], "code_hash": m["code_hash"], "min_shell": m["min_shell"],
            "created_at": m.get("created_at", 0)}


def local_code_hash() -> str:
    try:
        return code_hash(file_list())
    except UpdateError:
        return ""


def _device_exists(device_id: str) -> bool:
    """Reports from devices that were removed since (test simulators, revoked phones) aren't listed."""
    try:
        from . import database
        return database.get_active_device(device_id) is not None
    except Exception:
        return True


def status() -> Dict[str, Any]:
    pub = release_info()
    local = local_code_hash()
    pinned = XCODE_PUB_PATH.is_file() and PUB_PATH.is_file() and XCODE_PUB_PATH.read_bytes() == PUB_PATH.read_bytes()
    return {
        "key_set": key_set(), "remembered": remembered(), "legion_remembered": lu.remembered(),
        "local_version": str(app_info().get("version", "?")), "local_code_hash": local,
        "published": pub, "update_available": bool(key_set() and local and local != pub.get("code_hash")),
        "local_build": local_build() if key_set() and local and local != pub.get("code_hash") else None,
        "key_in_xcode": pinned, "busy": _busy.locked(),
        "devices": sorted((r for r in reports.values() if _device_exists(r.get("device_id", ""))),
                          key=lambda r: -float(r.get("at", 0))),
    }


async def publish(passphrase: str, root: Optional[Path] = None, build: Optional[int] = None) -> Dict[str, Any]:
    """Signs a bundle and offers it to every phone: ios_app/web as it is here, or an uploaded package unpacked at
    `root` (backend/app_packages.py), with `build` as its build number when it's newer than the published one."""
    if _busy.locked():
        raise UpdateError("An app update is already being published.")
    async with _busy:
        prev = release_info()
        src = root or WEB_DIR
        manifest = await asyncio.to_thread(lambda: build_manifest(build or (local_build() if root is None else int(time.time())), src))
        if prev and manifest["build"] <= prev["build"]:
            manifest["build"] = prev["build"] + 1
        mb = manifest_bytes(manifest)
        sig = await asyncio.to_thread(_sign, _passphrase(passphrase), mb)
        files = await asyncio.to_thread(bundle_files, manifest, src)
        body = {"manifest": base64.b64encode(mb).decode(), "signature": base64.b64encode(sig).decode(), "files": files}
        RELEASE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = RELEASE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(body), encoding="utf-8")
        os.replace(tmp, RELEASE_PATH)
        return {"ok": True, "build": manifest["build"], "version": manifest["version"]}


def note_report(ctx: Dict[str, Any], body: Dict[str, Any]) -> None:
    dev = str(ctx.get("device_id") or "")
    if not dev:
        return
    state = str(body.get("state") or "")[:40]
    prev = reports.get(dev, {})
    entry = {
        "device_id": dev, "device_name": str(ctx.get("device_name") or "")[:80],
        "build": int(body.get("build") or 0), "version": str(body.get("version") or "")[:40],
        "shell": int(body.get("shell") or 0), "state": state,
        "why": str(body.get("why") or "")[:300], "at": time.time(), "problem": prev.get("problem"),
    }
    if state in ("rolled back", "rejected", "needs new shell"):
        # Kept apart so the "running" report that follows doesn't hide it
        entry["problem"] = {"state": state, "build": entry["build"], "why": entry["why"], "at": entry["at"]}
        if prev.get("build"):
            entry.update(build=prev["build"], version=prev.get("version", ""), state=prev.get("state", ""), why="")
    reports[dev] = entry
