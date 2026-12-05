"""Restart PixelBro only when nobody would lose work. Usage: python scripts/safe_restart.py [max_wait_sec]

Waits (re-checking every 15 s) while any of these hold, and gives up rather than restarting:
  - a job is working or queued;           - Elevation is running;
  - the studio is creating something;     - a chat reply is being generated;
  - a private chat was active in the last 15 minutes (a restart erases private chats).
"""
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:6969"
PROJECT = Path(__file__).resolve().parent.parent


def get(path: str, timeout: float = 20):
    req = urllib.request.Request(BASE + path, headers={"User-Agent": "Mozilla/5.0 (Macintosh)"})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


def busy() -> list:
    why = []
    jobs = get("/api/v1/jobs").get("jobs", [])
    if any(j.get("status") in ("working", "queued") for j in jobs):
        why.append("job running")
    # brief=1: only the running flag (the full page also asks the Mac for its models, which can be slow)
    if (get("/api/v1/elevation?brief=1").get("status") or {}).get("running"):
        why.append("elevation running")
    try:
        if get("/api/v1/studio").get("running"):
            why.append("studio creating")
    except Exception:
        pass
    bus = str(get("/api/v1/telemetry").get("bus_state", ""))
    if bus and bus != "IDLE" and not bus.endswith("_READY"):
        why.append(f"reply in progress ({bus})")
    chats = get("/api/v1/chats")
    chats = chats.get("chats", chats) if isinstance(chats, dict) else chats
    now = time.time()
    if any(c.get("is_ephemeral") and now - float(c.get("updated_at") or 0) < 900 for c in chats):
        why.append("private chat active")
    return why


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
