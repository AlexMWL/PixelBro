"""
Signed self-updates for the Android app's native part (the APK).

The screens are a signed web bundle both apps share (backend/ios_update.py). When the Android shell itself changes,
its APK is published here: the manifest (version code, size, SHA-256 of the APK) is signed with the same
passphrase-locked Ed25519 key as the bundles, so the app accepts an APK only if the manifest carries that key's
signature and the file matches it. Android adds its own check on top: an update installs only when it is signed with
the same app signing key as the installed app (certs/android_release.jks).

Publishing happens on the server, which holds the keys (the APK itself is signed by backend/apk_signing.py): `publish()` copies the freshly built release APK into
android_app/release/ next to its signed manifest; the server serves them to paired phones.
"""

import base64
import hashlib
import json
import shutil
import time
from pathlib import Path
from typing import Any, Dict, Optional

from . import ios_update

PROJECT = Path(__file__).resolve().parent.parent
BUILD_DIR = PROJECT / "Android" / "app" / "build" / "outputs" / "apk" / "release"
REL_DIR = PROJECT / "android_app" / "release"
LATEST = REL_DIR / "latest.json"
APP_ID = "pixelbro-android-apk"
MAX_APK_BYTES = 200 * 1024 * 1024


def local_build() -> Optional[Dict[str, Any]]:
    """The release APK last built on this machine: {"version_code", "version_name", "path"}."""
    try:
        meta = json.loads((BUILD_DIR / "output-metadata.json").read_text(encoding="utf-8"))
        el = meta["elements"][0]
        path = BUILD_DIR / el["outputFile"]
        if not path.is_file():
            return None
        return {"version_code": int(el["versionCode"]), "version_name": str(el.get("versionName") or ""), "path": path}
    except (OSError, ValueError, KeyError, IndexError):
        return None


def release() -> Optional[Dict[str, Any]]:
    try:
        return json.loads(LATEST.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def release_info() -> Dict[str, Any]:
    r = release()
    if not r:
        return {}
    m = json.loads(base64.b64decode(r["manifest"]))
    return {k: m.get(k) for k in ("version_code", "version_name", "size", "sha256", "min_sdk", "created_at")}


def apk_path(version_code: int) -> Optional[Path]:
    """The published APK, only if it's the one the signed manifest describes."""
    info = release_info()
    if not info or int(info["version_code"]) != int(version_code):
        return None
    p = REL_DIR / f"PixelBro-{int(version_code)}.apk"
    return p if p.is_file() else None


def status() -> Dict[str, Any]:
    pub = release_info()
    loc = local_build()
    return {
        "published": pub,
        "local": {k: v for k, v in (loc or {}).items() if k != "path"},
        "update_available": bool(loc and ios_update.key_set() and loc["version_code"] > int(pub.get("version_code") or 0)),
    }


def publish(passphrase: str = "", apk: Optional[Path] = None, version_code: int = 0, version_name: str = "") -> Dict[str, Any]:
    """Signs an APK and offers it to every Android phone: the release built on this machine, or an uploaded one
    (backend/app_packages.py) with its version code and name."""
    loc = {"path": apk, "version_code": int(version_code), "version_name": version_name} if apk else local_build()
    if not loc:
        raise ios_update.UpdateError("Build the Android release first (./gradlew assembleRelease in Android/).")
    pub = release_info()
    if pub and loc["version_code"] <= int(pub["version_code"]):
        raise ios_update.UpdateError(f"Version code {loc['version_code']} isn't newer than the published {pub['version_code']}.")
    data = loc["path"].read_bytes()
    if len(data) > MAX_APK_BYTES:
        raise ios_update.UpdateError("The APK is too big.")
    manifest = {"format": 1, "app": APP_ID, "version_code": loc["version_code"], "version_name": loc["version_name"],
                "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "min_sdk": 33, "created_at": int(time.time())}
    mb = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    sig = ios_update._sign(ios_update._passphrase(passphrase), mb)
    REL_DIR.mkdir(parents=True, exist_ok=True)
    dest = REL_DIR / f"PixelBro-{loc['version_code']}.apk"
    tmp = dest.with_suffix(".tmp")
    shutil.copyfile(loc["path"], tmp)
    tmp.replace(dest)
    new = {"manifest": base64.b64encode(mb).decode(), "signature": base64.b64encode(sig).decode()}
    tmp_json = LATEST.with_suffix(".tmp")
    tmp_json.write_text(json.dumps(new), encoding="utf-8")
    tmp_json.replace(LATEST)
    for old in REL_DIR.glob("PixelBro-*.apk"):  # only the published APK stays
        if old != dest:
            old.unlink(missing_ok=True)
    return {"ok": True, "version_code": loc["version_code"], "version_name": loc["version_name"], "size": len(data)}
