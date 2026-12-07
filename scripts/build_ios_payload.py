#!/usr/bin/env python3
"""Copies ios_app/web into the Xcode project as the app's built-in version (Shell/FactoryWebApp.json).

Run it before building the app in Xcode when ios_app/web changed; phones then start on this version and take newer
signed ones the Mac publishes (Control › iPhone app). Also copies the update key's public half if one exists.
"""
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from backend import ios_update  # noqa: E402

out = ROOT / "Xcode" / "PixelBro" / "PixelBro" / "Shell" / "FactoryWebApp.json"
payload = ios_update.factory_payload()
out.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
if ios_update.PUB_PATH.is_file():
    shutil.copyfile(ios_update.PUB_PATH, ios_update.XCODE_PUB_PATH)
m = payload["manifest"]
print(f"Built-in iPhone app: version {m['version']}, build {m['build']}, {len(m['files'])} files -> {out.relative_to(ROOT)}")
