"""Gives PixelBro's server the APNs key it signs iPhone notifications with (Apple Developer › Certificates, IDs &
Profiles › Keys › a key with "Apple Push Notifications service (APNs)"). Run on the Mac (it goes through the Mac's
host link, so only the Host can do it):

    .venv/bin/python scripts/set_apns_key.py ~/Downloads/AuthKey_ABCDE12345.p8 --team-id ABCDE12345

The Key ID is read from the file name (AuthKey_<KEYID>.p8) unless --key-id is given. The key is kept only on the
server (certs/apns.p8, owner-only); delete the downloaded file afterwards if you like (Apple lets you download it once).
"""
import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path

HOST = "http://127.0.0.1:6969"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("p8", type=Path)
    ap.add_argument("--team-id", required=True)
    ap.add_argument("--key-id", default="")
    a = ap.parse_args()
    key_id = a.key_id or (re.search(r"AuthKey_([A-Z0-9]{10})", a.p8.name) or [None, ""])[1]
    if not key_id:
        raise SystemExit("Give --key-id (the file isn't named AuthKey_<KEYID>.p8).")
    body = json.dumps({"p8": a.p8.read_text(), "key_id": key_id, "team_id": a.team_id.strip()}).encode()
    req = urllib.request.Request(f"{HOST}/api/v1/notify/apns", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (Macintosh) set_apns_key"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            print("APNs key set on the server:", json.loads(r.read()))
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"The server refused it: {exc.read().decode()[:300]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
