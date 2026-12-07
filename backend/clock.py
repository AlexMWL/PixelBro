"""
The household's time zone.

Schedules are wall-clock times: research at 09:00 and 21:00, quiet hours for proactive messages, reminders
("tomorrow at 9"), the daily briefing's "today". They must follow where the family lives, not where the server is.
The brain on a VPS runs in its provider's zone (Europe/Berlin there: 9 hours off California, so from 2026-11-18 to
2026-11-19 every scheduled run fired at the wrong hour). So the brain takes the zone from the primary Mac node
(its /v1/health reports it), remembers it in settings (key "household_timezone") and applies it to this process
with TZ + tzset(), which makes time.localtime() and datetime.now() household-local everywhere.
"""
import json
import os
import time
from typing import Optional

SETTINGS_KEY = "household_timezone"


def local_zone_name() -> str:
    """This machine's zone (macOS and Linux link /etc/localtime into the zoneinfo tree)."""
    try:
        target = os.path.realpath("/etc/localtime")
    except OSError:
        return ""
    return target.split("zoneinfo/", 1)[1] if "zoneinfo/" in target else ""


def _valid(name: str) -> bool:
    if not name or len(name) > 64:
        return False
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo(name)
        return True
    except Exception:
        return False


def current() -> str:
    return os.environ.get("TZ") or local_zone_name() or "UTC"


def apply(name: str) -> bool:
    """Switches this process to `name`. True if it changed."""
    if not _valid(name) or os.environ.get("TZ") == name:
        return False
    os.environ["TZ"] = name
    time.tzset()
    return True


def _remembered() -> str:
    from .database import get_conn

    conn = get_conn()
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (SETTINGS_KEY,)).fetchone()
    finally:
        conn.close()
    try:
        return str(json.loads(row["value"])) if row else ""
    except (TypeError, ValueError):
        return ""


def _remember(name: str) -> None:
    from .database import get_conn

    conn = get_conn()
    try:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (SETTINGS_KEY, json.dumps(name)))
        conn.commit()
    finally:
        conn.close()


def startup() -> None:
    """At start: the remembered household zone (brain), so schedules are right even before the Mac checks in."""
    name = _remembered()
    if name and apply(name):
        print(f"[clock] household time zone: {name}", flush=True)


def adopt_from_node(name: Optional[str]) -> None:
    """The primary Mac reported its zone: follow it (and remember it) when it differs."""
    if not name or not _valid(name):
        return
    if name != _remembered():
        _remember(name)
    if apply(name):
        print(f"[clock] household time zone now {name} (from the Mac)", flush=True)
