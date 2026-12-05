"""A record of the jobs this PC has done, for the dashboard: what kind, which model and size, who sent it, how long it
waited and took, and how it ended. Never the prompts. The last 300 are kept in cache\\history.json."""

import json
import os
import threading
import time
from typing import Any, Dict, List, Optional

from . import config

KEEP = 300
_FILE = config.CACHE_DIR / "history.json"
_lock = threading.Lock()
_jobs: List[Dict[str, Any]] = []
_loaded = False
_seq = 0


def _load() -> None:
    global _loaded, _seq
    if _loaded:
        return
    _loaded = True
    try:
        data = json.loads(_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            # Jobs that were still going when the worker stopped didn't finish
            for j in data:
                if j.get("status") in ("queued", "running"):
                    j.update(status="interrupted", finished_at=j.get("finished_at") or j.get("started_at") or j.get("queued_at"))
            _jobs.extend(data[-KEEP:])
            _seq = max([int(j.get("id", 0)) for j in _jobs] + [0])
    except (OSError, ValueError):
        pass


def _save() -> None:
    try:
        config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_jobs[-KEEP:]), encoding="utf-8")
        os.replace(tmp, _FILE)
    except OSError:
        pass


def add(kind: str, detail: str, source: str) -> int:
    global _seq
    with _lock:
        _load()
        _seq += 1
        _jobs.append({"id": _seq, "kind": kind, "detail": detail[:160], "source": source[:60], "status": "queued",
                      "queued_at": time.time(), "started_at": None, "finished_at": None, "error": ""})
        del _jobs[:-KEEP]
        return _seq


def _find(job_id: int) -> Optional[Dict[str, Any]]:
    for j in reversed(_jobs):
        if j["id"] == job_id:
            return j
    return None


def start(job_id: int) -> None:
    with _lock:
        j = _find(job_id)
        if j and j["status"] == "queued":
            j.update(status="running", started_at=time.time())


def finish(job_id: int, status: str, error: str = "") -> None:
    with _lock:
        j = _find(job_id)
        if not j or j["status"] in ("done", "failed", "cancelled"):
            return
        j.update(status=status, finished_at=time.time(), error=(error or "")[:200])
        if not j["started_at"]:
            j["started_at"] = j["finished_at"]
        _save()


def recent(limit: int = 100) -> List[Dict[str, Any]]:
    with _lock:
        _load()
        return [dict(j) for j in reversed(_jobs[-limit:])]


def clear() -> None:
    with _lock:
        _load()
        _jobs.clear()
        _save()


def totals() -> Dict[str, Any]:
    """Counts since the history began (for the dashboard's summary line)."""
    with _lock:
        _load()
        done = [j for j in _jobs if j["status"] == "done"]
        busy = sum((j["finished_at"] or 0) - (j["started_at"] or 0) for j in done if j["started_at"] and j["finished_at"])
        by_kind: Dict[str, int] = {}
        for j in done:
            by_kind[j["kind"]] = by_kind.get(j["kind"], 0) + 1
        return {"done": len(done), "failed": sum(1 for j in _jobs if j["status"] == "failed"),
                "busy_sec": round(busy), "by_kind": by_kind}
