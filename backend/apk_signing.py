"""
Signs Android APKs on the server (since 2026-11-19 nothing is signed on the Mac): the Mac builds the release APK
unsigned and uploads it (scripts/upload_apps.py --apk); deploying it has the server sign it here with PixelBro's
Android key (certs/android_release.jks + .pass, owner-only, the same key the installed apps were signed with, so
phones accept it as an update) using Android's official apksigner (tools/apksigner.jar, run with Java), then checks
the signature before it's published.
"""
import shutil
import subprocess
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
KEYSTORE = PROJECT / "certs" / "android_release.jks"
KEYSTORE_PASS = PROJECT / "certs" / "android_release.pass"
APKSIGNER = PROJECT / "tools" / "apksigner.jar"


class SigningError(Exception):
    pass


def _java() -> str:
    exe = shutil.which("java")
    if not exe:
        raise SigningError("Java isn't installed on the server, so it can't sign Android apps.")
    return exe


def ready() -> bool:
    return KEYSTORE.is_file() and KEYSTORE_PASS.is_file() and APKSIGNER.is_file() and bool(shutil.which("java"))


def sign(src: Path, out: Path) -> Path:
    """Writes a signed copy of `src` (unsigned or not) to `out` and verifies it."""
    if not KEYSTORE.is_file() or not KEYSTORE_PASS.is_file():
        raise SigningError("The Android signing key isn't on the server.")
    if not APKSIGNER.is_file():
        raise SigningError("apksigner isn't on the server (tools/apksigner.jar).")
    java = _java()
    # (one --ks-pass file: given twice, apksigner would expect a two-line file; the key's password is the store's)
    r = subprocess.run([java, "-jar", str(APKSIGNER), "sign", "--ks", str(KEYSTORE), "--ks-pass", f"file:{KEYSTORE_PASS}",
                        "--v1-signing-enabled", "true", "--v2-signing-enabled", "true",
                        "--v3-signing-enabled", "true", "--out", str(out), str(src)],
                       capture_output=True, text=True, timeout=300)
    if r.returncode != 0 or not out.is_file():
        out.unlink(missing_ok=True)
        raise SigningError(f"apksigner couldn't sign it: {(r.stderr or r.stdout).strip()[-300:]}")
    v = subprocess.run([java, "-jar", str(APKSIGNER), "verify", str(out)], capture_output=True, text=True, timeout=300)
    if v.returncode != 0:
        out.unlink(missing_ok=True)
        raise SigningError(f"The signed APK didn't verify: {(v.stderr or v.stdout).strip()[-300:]}")
    out.with_name(out.name + ".idsig").unlink(missing_ok=True)  # v4 side file, not used
    return out
