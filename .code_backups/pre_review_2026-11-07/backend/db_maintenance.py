"""
Database upkeep: an integrity check at startup and rolling online backups of pixelbro_data.db.

Backups use SQLite's online backup API, so they are consistent even while chats are being written, and they never
block the server for more than a moment (copied in small page batches off the event loop). Private chats never
survive a restart, so they are stripped from each copy before it is kept. Copies are owner-only, live outside
static/, and the newest few daily copies are kept.
"""

import asyncio
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List

from .database import DB_PATH

BACKUP_DIR = DB_PATH.parent / "backups" / "db"
KEEP_DAILY = 7
BACKUP_EVERY_SEC = 24 * 3600
_CHECK_EVERY_SEC = 3600
_state: Dict[str, Any] = {"task": None, "last_check": None}


def integrity_check() -> Dict[str, Any]:
    """quick_check reads every page (about a second for this database); 'ok' means no corruption was found."""
    started = time.time()
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=30)
    try:
        rows = [r[0] for r in conn.execute("PRAGMA quick_check").fetchall()]
    finally:
        conn.close()
    ok = rows == ["ok"]
    _state["last_check"] = {"ok": ok, "detail": "ok" if ok else "; ".join(rows[:5]), "at": time.time(),
                            "elapsed_sec": round(time.time() - started, 2)}
    return _state["last_check"]


def list_backups() -> List[Dict[str, Any]]:
    if not BACKUP_DIR.is_dir():
        return []
    out = []
    for p in sorted(BACKUP_DIR.glob("pixelbro_data-*.db"), reverse=True):
        st = p.stat()
        out.append({"name": p.name, "bytes": st.st_size, "created_at": st.st_mtime})
    return out


def _strip_private(path: Path) -> None:
    """Private (ephemeral) chats are gone after a restart; a backup must not keep them either."""
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA secure_delete = ON")
        ids = [r[0] for r in conn.execute("SELECT chat_id FROM chat_threads WHERE is_ephemeral = 1")]
        for table in ("images", "tracks", "videos"):
            try:
                conn.execute(f"DELETE FROM {table} WHERE is_ephemeral = 1")
            except sqlite3.OperationalError:
                pass
        if ids:
            marks = ",".join("?" * len(ids))
            conn.execute(f"DELETE FROM messages WHERE chat_id IN ({marks})", ids)
            conn.execute(f"DELETE FROM chat_threads WHERE chat_id IN ({marks})", ids)
        conn.commit()
        conn.execute("VACUUM")
    finally:
        conn.close()


def backup_now() -> Dict[str, Any]:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(BACKUP_DIR.parent, 0o700)
    os.chmod(BACKUP_DIR, 0o700)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    final = BACKUP_DIR / f"pixelbro_data-{stamp}.db"
    tmp = final.with_suffix(".db.part")
    started = time.time()
    src = sqlite3.connect(str(DB_PATH), timeout=30)
    dst = sqlite3.connect(str(tmp))
    try:
        os.chmod(tmp, 0o600)
        src.backup(dst, pages=256, sleep=0.005)  # small batches, so writers are never held up for long
    finally:
        dst.close()
        src.close()
    _strip_private(tmp)
    check = sqlite3.connect(str(tmp))
    try:
        ok = check.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    finally:
        check.close()
    if not ok:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("the backup copy failed its integrity check")
    tmp.replace(final)
    os.chmod(final, 0o600)
    for old in list_backups()[KEEP_DAILY:]:
        (BACKUP_DIR / old["name"]).unlink(missing_ok=True)
    return {"name": final.name, "bytes": final.stat().st_size, "elapsed_sec": round(time.time() - started, 2)}


def status() -> Dict[str, Any]:
    backups = list_backups()
    return {"integrity": _state["last_check"], "backups": backups, "keep": KEEP_DAILY,
            "next_backup_due_in_sec": max(0, round((backups[0]["created_at"] + BACKUP_EVERY_SEC) - time.time())) if backups else 0}


async def _loop() -> None:
    await asyncio.sleep(60)  # let startup finish first
    while True:
        try:
            latest = list_backups()
            if not latest or time.time() - latest[0]["created_at"] >= BACKUP_EVERY_SEC:
                res = await asyncio.to_thread(backup_now)
                print(f"[db] backup {res['name']} ({res['bytes'] // 1024} KB, {res['elapsed_sec']}s)")
        except Exception as exc:
            print(f"[db] backup failed: {exc}")
        await asyncio.sleep(_CHECK_EVERY_SEC)


def start() -> None:
    try:
        res = integrity_check()
        print(f"[db] integrity {'ok' if res['ok'] else 'PROBLEM: ' + res['detail']} ({res['elapsed_sec']}s)")
    except Exception as exc:
        print(f"[db] integrity check could not run: {exc}")
    if _state["task"] is None or _state["task"].done():
        _state["task"] = asyncio.get_running_loop().create_task(_loop())


async def shutdown() -> None:
    task = _state.get("task")
    if task and not task.done():
        task.cancel()
