"""Restart PixelBro only when nobody would lose work. Usage: python scripts/safe_restart.py [max_wait_sec]

Waits (re-checking every 15 s) while any of these hold, and gives up rather than restarting:
  - a job is working or queued;           - Elevation is running;
  - the studio is creating something;     - a chat reply is being generated;
  - a private chat was active in the last 15 minutes (a restart erases private chats).
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:6969"
PROJECT = Path(__file__).resolve().parent.parent


def _cli_token() -> str:
    env_dir = (os.environ.get("PIXELBRO_NODE_DIR") or "").strip()
    if env_dir:
        node_dir = Path(env_dir).expanduser()
    elif sys.platform == "darwin":
        node_dir = Path.home() / "Library" / "Application Support" / "PixelBro" / "node"
    else:
        node_dir = Path.home() / ".config" / "pixelbro" / "node"
    try:
        data = json.loads((node_dir / "host_access.json").read_text(encoding="utf-8"))
        return str(data.get("cli_token") or "")
    except (OSError, ValueError):
        return ""


def busy() -> list:
    tok = _cli_token()
    if not tok:
        raise RuntimeError("Missing local host_access.json CLI token")
    req = urllib.request.Request(
        BASE + "/__host_busy",
        headers={"User-Agent": "Mozilla/5.0 (Macintosh)", "X-PixelBro-Host-Auth": tok},
    )
    data = json.loads(urllib.request.urlopen(req, timeout=25).read())
    return list(data.get("busy") or [])


def main() -> int:
    limit = float(sys.argv[1]) if len(sys.argv) > 1 else 1800
    start = time.time()
    while True:
        why = busy()
        if not why:
            print("quiet: restarting", flush=True)
            # Since the brain moved to the VPS (2026-11-18) this Mac runs the node agent, not com.pixelbro.server
            # (pixelbro.sh restart only knows the old server agent and left the node running unchanged)
            import os

            domain = f"gui/{os.getuid()}"
            if subprocess.run(["launchctl", "print", f"{domain}/com.pixelbro.node"], capture_output=True).returncode == 0:
                subprocess.run(["launchctl", "kickstart", "-k", f"{domain}/com.pixelbro.node"], check=False)
                print("restarted the Mac node (com.pixelbro.node)", flush=True)
            else:
                subprocess.run([str(PROJECT / "pixelbro.sh"), "restart"], check=False)
            return 0
        if time.time() - start > limit:
            print("gave up, still busy:", ", ".join(why))
            return 2
        print("waiting:", ", ".join(why), flush=True)
        time.sleep(15)


if __name__ == "__main__":
    sys.exit(main())
