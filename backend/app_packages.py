"""
Update packages, kept on the server and signed by the server when they're deployed.

The host uploads a package (from the Mac: scripts/upload_apps.py):
  - "screens": a zip of the app's screens (ios_app/web), shared by the iPhone and Android apps;
  - "android": a release APK of the Android app, with its version code and name (unsigned: the server signs it
    with the Android key when it's deployed, backend/apk_signing.py);
  - "legion": the GPU helpers' worker code (legion_worker/worker: pixelbro_worker/ + requirements.txt); deploying
    puts it in the server's legion_worker folder, signs it with the server's key and installs it on the Legion.
It is checked and stored in app_packages/ next to a small record. Nothing is offered to phones until the host
deploys it: then the server signs it with the update key (certs/ios_update.key, unlocked with the passphrase
remembered on the server) and publishes it the same way as before (backend/ios_update.py, android_update.py).

Release archive (2026-11-19): every release that was ever deployed stays here (with its notes and deploy history),
so the server is the repository of past releases. Uploads that were never deployed are cleared after a while.
Rolling back: deploying an older screens release sends it out again under a new, higher build number (phones only
move forward), so every phone switches back to that version. Android can't do that: the version code is part of
the signed APK and Android refuses to install an older one over a newer one, so old APKs are kept for download only.
"""

import hashlib
import io
import json
import os
import re
import secrets
import shutil
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import android_update, ios_update

PROJECT = Path(__file__).resolve().parent.parent
STORE = PROJECT / "app_packages"
MAX_ZIP_BYTES = 30 * 1024 * 1024
MAX_APK_BYTES = android_update.MAX_APK_BYTES
KEEP_UNDEPLOYED = 5     # uploads never deployed: the newest few are kept...
UNDEPLOYED_DAYS = 30    # ...and none older than this
KEEP_APKS = 20          # deployed Android releases kept (~25 MB each); screens releases are small and all kept


class PackageError(Exception):
    pass


def _dir() -> Path:
    STORE.mkdir(parents=True, exist_ok=True)
    STORE.chmod(0o700)
    return STORE


def _record_path(pid: str) -> Path:
    return _dir() / f"{pid}.json"


def _save(rec: Dict[str, Any]) -> None:
    p = _record_path(rec["id"])
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec), encoding="utf-8")
    tmp.replace(p)


def get(pid: str) -> Optional[Dict[str, Any]]:
    if not pid or not pid.isalnum() or len(pid) > 40:
        return None
    base = os.path.abspath(str(_dir()))
    rec_path = os.path.normpath(os.path.join(base, f"{pid}.json"))
    if not rec_path.startswith(base + os.sep):
        return None
    try:
        return json.loads(Path(rec_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def listing() -> List[Dict[str, Any]]:
    out = []
    for p in _dir().glob("*.json"):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda r: -r["uploaded_at"])


def state() -> Dict[str, Any]:
    recs = listing()
    return {"packages": recs, "published": {"screens": ios_update.release_info(), "android": android_update.release_info()},
            "can_sign": not (ios_update.key_set() and not ios_update.remembered()),  # the server makes a missing key itself
            "archive": {"releases": sum(1 for r in recs if r.get("status") in ("live", "deployed")),
                        "bytes": sum(int(r.get("size") or 0) for r in recs)}}


def _remove(rec: Dict[str, Any]) -> None:
    (_dir() / rec["file"]).unlink(missing_ok=True)
    _record_path(rec["id"]).unlink(missing_ok=True)


def _prune() -> None:
    """Keeps every deployed release (the archive), except the oldest Android ones beyond KEEP_APKS; uploads that were
    never deployed are kept only while recent."""
    now = time.time()
    undeployed = [r for r in listing() if r.get("status") == "uploaded"]
    for i, r in enumerate(undeployed):
        if i >= KEEP_UNDEPLOYED or now - float(r.get("uploaded_at") or 0) > UNDEPLOYED_DAYS * 86400:
            _remove(r)
    apks = [r for r in listing() if r["kind"] == "android" and r.get("status") == "deployed"]
    for r in apks[KEEP_APKS:]:
        _remove(r)


def file_path(pid: str) -> Optional[Path]:
    """The stored package file (for downloading from the archive)."""
    rec = get(pid)
    path = (_dir() / rec["file"]) if rec else None
    return path if path and path.is_file() else None


# ------------------------------------------------------------------ uploading
def upload(kind: str, data: bytes, uploaded_by: str, version_code: int = 0, version_name: str = "", build: int = 0,
           notes: str = "") -> Dict[str, Any]:
    pid = secrets.token_hex(8)
    rec: Dict[str, Any] = {"id": pid, "kind": kind, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                           "uploaded_at": time.time(), "uploaded_by": uploaded_by[:80], "status": "uploaded",
                           "notes": " ".join(str(notes or "").split())[:500]}
    if kind == "screens":
        rec.update(_check_screens(data))
        rec["build_hint"] = int(build or 0)
        rec["file"] = f"{pid}.zip"
    elif kind == "legion":
        rec.update(_check_legion(data))
        rec["file"] = f"{pid}.zip"
    elif kind == "android":
        _check_apk(data)
        if version_code <= 0:
            raise PackageError("The APK's version code is missing.")
        rec.update(version_code=int(version_code), version_name=str(version_name or "")[:40], file=f"{pid}.apk")
    else:
        raise PackageError("Unknown package type.")
    path = _dir() / rec["file"]
    path.write_bytes(data)
    path.chmod(0o600)
    _save(rec)
    _prune()
    return rec


def _check_screens(data: bytes) -> Dict[str, Any]:
    if len(data) > MAX_ZIP_BYTES:
        raise PackageError("The screens package is too big.")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise PackageError("The screens package isn't a zip file.")
    names = [n for n in z.namelist() if not n.endswith("/")]
    total = 0
    for n in names:
        if not ios_update.SAFE_PATH.match(n) or ".." in n.split("/") or n.startswith("/"):
            raise PackageError(f"Bad path in the package: {n[:80]}")
        if Path(n).suffix.lower() not in ios_update.ALLOWED_EXT:
            raise PackageError(f"File type not allowed in the screens: {n[:80]}")
        total += z.getinfo(n).file_size
    if total > ios_update.MAX_BYTES:
        raise PackageError("The screens are over 20 MB unpacked.")
    if "index.html" not in names or "manifest.json" not in names:
        raise PackageError("The package has no index.html or manifest.json at its top level.")
    try:
        info = json.loads(z.read("manifest.json"))
    except ValueError:
        raise PackageError("The package's manifest.json isn't valid.")
    files = {n: hashlib.sha256(z.read(n)).hexdigest() for n in names}
    return {"version": str(info.get("version") or "?")[:40], "code_hash": ios_update.code_hash(files), "files": len(names)}


def _check_legion(data: bytes) -> Dict[str, Any]:
    from . import legion_update

    if len(data) > MAX_ZIP_BYTES:
        raise PackageError("The worker package is too big.")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise PackageError("The worker package isn't a zip file.")
    names = [n for n in z.namelist() if not n.endswith("/")]
    for n in names:
        parts = n.split("/")
        if n.startswith("/") or ".." in parts or not (n == "requirements.txt" or parts[0] == "pixelbro_worker"):
            raise PackageError(f"Bad path in the worker package: {n[:80]}")
        if n != "requirements.txt" and Path(n).suffix.lower() not in legion_update.ALLOWED_EXT:
            raise PackageError(f"File type not allowed in the worker: {n[:80]}")
    if "requirements.txt" not in names or "pixelbro_worker/__init__.py" not in names:
        raise PackageError("The worker package needs pixelbro_worker/ and requirements.txt.")
    m = re.search(r'__version__\s*=\s*["\']([^"\']+)', z.read("pixelbro_worker/__init__.py").decode("utf-8", "replace"))
    return {"version": (m.group(1) if m else "?")[:40], "files": len(names)}


def _check_apk(data: bytes) -> None:
    if len(data) > MAX_APK_BYTES:
        raise PackageError("The APK is too big.")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        if "AndroidManifest.xml" not in z.namelist() or not any(n.startswith("classes") and n.endswith(".dex") for n in z.namelist()):
            raise PackageError("That isn't an Android app (APK).")
    except zipfile.BadZipFile:
        raise PackageError("That isn't an Android app (APK).")


# ------------------------------------------------------------------ deploying
async def deploy(pid: str, deployed_by: str) -> Dict[str, Any]:
    """Signs the package on this server and offers it to every phone."""
    rec = get(pid)
    if not rec:
        raise PackageError("No such package.")
    path = _dir() / rec["file"]
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != rec["sha256"]:
        raise PackageError("The stored package is missing or damaged; upload it again.")
    if rec["kind"] == "legion":
        return await _deploy_legion(rec, path, deployed_by)
    if ios_update.key_set() and not ios_update.remembered():
        raise PackageError("The server's update passphrase is missing, so it can't sign.")
    rerelease = False
    if rec["kind"] == "android":
        live = android_update.release_info() or {}
        if int(live.get("version_code") or 0) >= int(rec["version_code"]):
            raise PackageError("Android only installs a newer version over an older one, so this APK can't be sent out "
                               "again. Download it from the archive to install it by hand, or build a newer one.")
    try:
        if rec["kind"] == "screens":
            with tempfile.TemporaryDirectory() as d:
                with zipfile.ZipFile(path) as z:
                    z.extractall(d)  # paths were checked at upload
                live_build = int((ios_update.release_info() or {}).get("build") or 0)
                hint = int(rec.get("build_hint") or 0)
                # An older release goes out again under a new, higher build number: phones only move forward
                rerelease = bool(rec.get("deploys")) or bool(hint and hint <= live_build)
                res = await ios_update.publish("", root=Path(d), build=None if rerelease or not hint else hint)
                # The server's own copy follows what's deployed (status pages compare against it)
                staging = ios_update.WEB_DIR.with_name("web.new")
                shutil.rmtree(staging, ignore_errors=True)
                shutil.copytree(d, staging)
                old = ios_update.WEB_DIR.with_name("web.old")
                shutil.rmtree(old, ignore_errors=True)
                if ios_update.WEB_DIR.exists():
                    ios_update.WEB_DIR.rename(old)
                staging.rename(ios_update.WEB_DIR)
                shutil.rmtree(old, ignore_errors=True)
            rec.update(build=res["build"])
        else:
            import asyncio

            from . import apk_signing

            # Signed here with the Android key (the Mac uploads it unsigned), then published
            with tempfile.TemporaryDirectory() as d:
                signed = await asyncio.to_thread(apk_signing.sign, path, Path(d) / "signed.apk")
                res = await asyncio.to_thread(android_update.publish, "", signed, rec["version_code"], rec.get("version_name", ""))
    except apk_signing_error() as exc:
        raise PackageError(str(exc))
    except ios_update.UpdateError as exc:
        raise PackageError(str(exc))
    for other in listing():  # only one package of each kind is the live one
        if other["kind"] == rec["kind"] and other.get("status") == "live" and other["id"] != pid:
            other["status"] = "deployed"
            _save(other)
    now = time.time()
    rec.update(status="live", deployed_at=now, deployed_by=deployed_by[:80])
    rec["deploys"] = (rec.get("deploys") or [])[-19:] + [{"at": now, "by": deployed_by[:80], "build": rec.get("build"),
                                                          "rerelease": rerelease}]
    _save(rec)
    return {"ok": True, "package": rec, "rerelease": rerelease, **res}


async def _deploy_legion(rec: Dict[str, Any], path: Path, deployed_by: str) -> Dict[str, Any]:
    """Puts the worker code in the server's legion_worker folder (the old one is kept until the new one is in place),
    then the server signs it with its own key and installs it on the Legion (backend/legion_update.push)."""
    from . import legion_update

    wdir = legion_update.PKG_DIR.parent  # legion_worker/worker
    with tempfile.TemporaryDirectory(dir=str(wdir.parent)) as d:
        with zipfile.ZipFile(path) as z:
            z.extractall(d)  # paths were checked at upload
        staged, old = Path(d) / "pixelbro_worker", wdir / "pixelbro_worker.old"
        shutil.rmtree(old, ignore_errors=True)
        if legion_update.PKG_DIR.exists():
            legion_update.PKG_DIR.rename(old)
        shutil.move(str(staged), str(legion_update.PKG_DIR))
        shutil.copyfile(Path(d) / "requirements.txt", legion_update.REQUIREMENTS)
        shutil.rmtree(old, ignore_errors=True)
    try:
        res = await legion_update.push("")
    except legion_update.UpdateError as exc:
        if "isn't reachable" in str(exc) or "middle of a job" in str(exc):
            # Off or busy: the server sends it by itself once the Legion is back and idle
            legion_update.mark_pending(str(exc))
            raise PackageError(f"The code is on the server and waits for the Legion: it installs by itself once the "
                               f"Legion is back online and idle ({exc})")
        raise PackageError(f"The code is on the server, but the Legion didn't take it: {exc}")
    for other in listing():
        if other["kind"] == "legion" and other.get("status") == "live" and other["id"] != rec["id"]:
            other["status"] = "deployed"
            _save(other)
    now = time.time()
    rec.update(status="live", deployed_at=now, deployed_by=deployed_by[:80], build=res.get("build"))
    rec["deploys"] = (rec.get("deploys") or [])[-19:] + [{"at": now, "by": deployed_by[:80], "build": res.get("build")}]
    _save(rec)
    return {"ok": True, "package": rec, **res}


def apk_signing_error() -> type:
    from .apk_signing import SigningError

    return SigningError


def delete(pid: str) -> bool:
    rec = get(pid)
    if not rec or rec.get("status") == "live":
        return False
    base = os.path.abspath(str(_dir()))
    pkg_file = os.path.normpath(os.path.join(base, str(rec.get("file") or "")))
    rec_file = os.path.normpath(os.path.join(base, f"{pid}.json"))
    if pkg_file.startswith(base + os.sep):
        Path(pkg_file).unlink(missing_ok=True)
    if rec_file.startswith(base + os.sep):
        Path(rec_file).unlink(missing_ok=True)
    return True
