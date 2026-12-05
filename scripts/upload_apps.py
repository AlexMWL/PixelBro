"""Upload app update packages to PixelBro's server, which keeps them and signs them when they're deployed.

    .venv/bin/python scripts/upload_apps.py                 # the screens (iPhone + Android), if they changed
    .venv/bin/python scripts/upload_apps.py --apk           # also the Android app (build it first:
                                                            #   cd Android && ./gradlew assembleRelease)
    .venv/bin/python scripts/upload_apps.py --deploy        # upload, then have the server sign and deploy

Without --deploy, packages wait on the server until they're deployed (Control › App updates, or --deploy).
Talks to the server through this Mac's host link (http://127.0.0.1:6969), so only the host can upload.
"""
import argparse
import io
import json
import sys
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
HOST = "http://127.0.0.1:6969"
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh)", "Origin": HOST}


def call(path: str, method: str = "GET", body: bytes = b"", ctype: str = "application/json"):
    req = urllib.request.Request(HOST + path, data=body if method != "GET" else None, method=method,
                                 headers={**HEADERS, "Content-Type": ctype})
    try:
        return json.loads(urllib.request.urlopen(req, timeout=600).read() or b"{}")
    except urllib.error.HTTPError as e:
        detail = json.loads(e.read() or b"{}").get("detail") or e.reason
        raise SystemExit(f"{path}: {e.code} {detail}")


def upload(kind: str, filename: str, data: bytes, fields: dict) -> dict:
    b = uuid.uuid4().hex
    parts = [f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode() for k, v in {"kind": kind, **fields}.items()]
    parts.append(f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
                 f"Content-Type: application/octet-stream\r\n\r\n".encode() + data + b"\r\n")
    return call("/api/v1/app-packages", "POST", b"".join(parts) + f"--{b}--\r\n".encode(), f"multipart/form-data; boundary={b}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apk", action="store_true", help="also upload the Android release APK")
    ap.add_argument("--no-screens", action="store_true")
    ap.add_argument("--legion", action="store_true", help="also upload the GPU helpers' worker code (the server signs it)")
    ap.add_argument("--deploy", action="store_true", help="have the server sign and deploy what was uploaded")
    ap.add_argument("--notes", default="", help="release notes kept with the release in the server's archive")
    a = ap.parse_args()
    from backend import android_update, ios_update

    st = call("/api/v1/app-packages")
    uploaded = []
    if not a.no_screens:
        files = ios_update.file_list()
        h = ios_update.code_hash(files)
        if h == (st["published"].get("screens") or {}).get("code_hash"):
            print("screens: unchanged since the deployed build")
        else:
            same = next((p for p in st["packages"] if p["kind"] == "screens" and p.get("code_hash") == h), None)
            if same:
                print("screens: already uploaded as", same["id"])
                uploaded.append(same)
            else:
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                    for rel in files:
                        z.write(ios_update.WEB_DIR / rel, rel)
                rec = upload("screens", "screens.zip", buf.getvalue(), {"build": ios_update.local_build(files), "notes": a.notes})
                print("screens: uploaded", rec["id"], rec["version"], f"({rec['files']} files)")
                uploaded.append(rec)
    if a.apk:
        loc = android_update.local_build()
        if not loc:
            raise SystemExit("Build the Android release first: cd Android && ./gradlew assembleRelease")
        rec = upload("android", f"PixelBro-{loc['version_code']}.apk", loc["path"].read_bytes(),
                     {"version_code": loc["version_code"], "version_name": loc["version_name"], "notes": a.notes})
        print("android app: uploaded", rec["id"], rec["version_name"], "build", rec["version_code"])
        uploaded.append(rec)
    if a.legion:
        from backend import legion_update

        files = legion_update._file_list()  # the worker's code files (allowed types, no caches)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for rel in files:
                z.write(legion_update.PKG_DIR / rel, f"pixelbro_worker/{rel}")
            z.write(legion_update.REQUIREMENTS, "requirements.txt")
        rec = upload("legion", "legion_worker.zip", buf.getvalue(), {"notes": a.notes})
        print("legion worker: uploaded", rec["id"], rec["version"], f"({rec['files']} files)")
        uploaded.append(rec)
    if a.deploy:
        for rec in uploaded:
            res = call(f"/api/v1/app-packages/{rec['id']}/deploy", "POST", b"{}")
            print("deployed:", rec["kind"], {k: v for k, v in res.items() if k != "package"})
    elif uploaded:
        print("Waiting on the server: deploy in Control › App updates, or run again with --deploy.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
