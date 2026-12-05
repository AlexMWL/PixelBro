"""
Live registry of long-running generation jobs (image, song, video, reasoning, coding) and standby replies.

Jobs run on the server independently of any page, so people can leave and come back; pages read this
registry (telemetry + "jobs_updated" WebSocket pushes) to draw one activity alert per job, each with a
progress bar. Progress is time-based against an estimate that learns from real run times on this Mac,
scaled by the job's size (clip length x resolution for video, song length for music).
"""

import asyncio
import json
import secrets
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from .database import get_conn

# Seconds per "unit" of work before any history exists (video measured on this M1 Pro: 4 s 704x448 = 314 s)
_DEFAULT_SEC_PER_UNIT = {
    "video": 330.0,     # unit = 97 frames at 704x448
    "movie": 330.0,     # same unit, summed over its shots (learns its own rate: it includes stitching and the score)
    "music": 90.0,      # unit = 60 s of song
    "diffusion": 35.0,  # unit = one image
    "reasoning": 150.0,
    "coding": 120.0,
}
# Seconds the main model spends writing the prompt/lyrics/scene before the specialist starts (learned per kind as
# "<kind>_write"). The bar covers both phases, so it runs once from start to finish instead of restarting.
_DEFAULT_WRITE_SEC = {"movie": 420.0, "video": 30.0, "music": 45.0, "diffusion": 15.0, "reasoning": 10.0, "coding": 10.0}
_LABELS = {"movie": "Movie", "video": "Video", "music": "Song", "diffusion": "Image", "reasoning": "Deep reasoning", "coding": "Coding"}
_DONE_LINGER_SEC = 8  # finished jobs stay visible briefly so everyone sees them complete
_TIMING_KEY = "job_timing"


def video_units(duration_sec: float, resolution: str, frame_rate: int = 24) -> float:
    from .video import frames_for

    try:
        w, h = (int(x) for x in resolution.split("x"))
    except ValueError:
        w, h = 704, 448
    return max(0.2, frames_for(duration_sec, frame_rate) * w * h / (97 * 704 * 448))


class JobTracker:
    def __init__(self) -> None:
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._on_change: Optional[Callable[[], Awaitable[None]]] = None
        self._publishing: set = set()
        self._timing: Dict[str, float] = {}
        self._load_timing()

    # -- learned timings --------------------------------------------------------------------------
    def _load_timing(self) -> None:
        try:
            conn = get_conn()
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (_TIMING_KEY,)).fetchone()
            conn.close()
            self._timing = {k: float(v) for k, v in json.loads(row["value"]).items()} if row else {}
        except Exception:
            self._timing = {}

    def _save_timing(self) -> None:
        try:
            conn = get_conn()
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (_TIMING_KEY, json.dumps(self._timing)))
            conn.commit()
            conn.close()
        except Exception:
            pass

    def _sec_per_unit(self, kind: str, device: str = "") -> float:
        if kind == "movie" and "movie" not in self._timing:
            kind = "video"  # until a movie has finished, its shots cost what clips do
        if device and f"{kind}@{device}" in self._timing:
            return self._timing[f"{kind}@{device}"]  # the Legion learns its own pace
        return self._timing.get(kind) or _DEFAULT_SEC_PER_UNIT.get(kind, 60.0)

    @staticmethod
    def _timing_key(job: Dict[str, Any]) -> str:
        return f"{job['kind']}@{job['device']}" if job.get("device") else job["kind"]

    # -- lifecycle --------------------------------------------------------------------------------
    def set_listener(self, cb: Callable[[], Awaitable[None]]) -> None:
        self._on_change = cb

    def _changed(self) -> None:
        if self._on_change:
            try:
                task = asyncio.get_running_loop().create_task(self._on_change())
            except RuntimeError:
                return  # no event loop (called from a worker thread or a script)
            self._publishing.add(task)  # keep a reference until it has run
            task.add_done_callback(self._publishing.discard)

    def start(self, kind: str, chat_id: str, profile_id: str, profile_name: str, queued: bool = False,
              device: str = "") -> str:
        """`device`: where it runs when that isn't the Mac (the Legion's name)."""
        job_id = secrets.token_hex(6)
        now = time.time()
        self._jobs[job_id] = {
            "id": job_id,
            "kind": kind,
            "label": _LABELS.get(kind, "Standby reply" if kind == "standby" else kind.title()),
            "title": "",
            "chat_id": chat_id,
            "profile_id": profile_id,
            "profile_name": profile_name,
            "status": "queued" if queued else "working",
            "stage": "Waiting for the current job to finish" if queued else "Starting",
            "created_at": now,
            "started_at": None if queued else now,
            "finished_at": None,
            "units": 1.0,
            "main_started_at": None,  # when the specialist phase (rendering, composing...) began
            "preview_url": "",  # a live draft of the result (videos, images), replaced at the same URL every step
            "preview_rev": 0,  # bumped on every new draft, so clients know to reload it
            "device": device[:40],
            "ok": None,
        }
        self._changed()
        return job_id

    def update(self, job_id: str, *, stage: Optional[str] = None, title: Optional[str] = None,
               units: Optional[float] = None, working: bool = False, main_phase: bool = False,
               preview_url: Optional[str] = None, device: Optional[str] = None) -> None:
        job = self._jobs.get(job_id)
        if not job:
            return
        if working and job["status"] == "queued":
            job["status"], job["started_at"] = "working", time.time()
        if main_phase and job["started_at"] and not job["main_started_at"]:
            now = time.time()
            job["main_started_at"] = now
            # Learn how long the writing phase takes for this kind
            wkey = f"{self._timing_key(job)}_write"
            actual = now - job["started_at"]
            prev = self._timing.get(wkey)
            self._timing[wkey] = round(actual if prev is None else 0.6 * prev + 0.4 * actual, 1)
            self._save_timing()
        if stage is not None:
            job["stage"] = stage
        if title is not None:
            job["title"] = title[:80]
        if units is not None:
            job["units"] = max(0.1, float(units))
        if preview_url is not None:
            job["preview_url"] = preview_url
            job["preview_rev"] += 1
        if device is not None:
            job["device"] = device[:40]
        self._changed()

    def finish(self, job_id: str, ok: bool) -> None:
        job = self._jobs.get(job_id)
        if not job or job["finished_at"]:
            return
        now = time.time()
        job.update(status="done" if ok else "failed", finished_at=now, ok=ok, stage="Done" if ok else "Didn't finish",
                   preview_url="")
        kind = job["kind"]
        if ok and kind in _DEFAULT_SEC_PER_UNIT and job["started_at"]:
            # Per-unit time covers the specialist phase only; the writing phase is learned on its own
            actual = (now - (job["main_started_at"] or job["started_at"])) / job["units"]
            key = self._timing_key(job)
            prev = self._timing.get(key)
            self._timing[key] = round(actual if prev is None else 0.6 * prev + 0.4 * actual, 1)
            self._save_timing()
        self._changed()
        try:
            asyncio.get_running_loop().call_later(_DONE_LINGER_SEC + 0.5, self._prune)
        except RuntimeError:
            pass

    def _prune(self) -> None:
        now = time.time()
        stale = [j for j, v in self._jobs.items() if v["finished_at"] and now - v["finished_at"] > _DONE_LINGER_SEC]
        for j in stale:
            del self._jobs[j]
        if stale:
            self._changed()

    def active_for_profile(self, profile_id: str) -> int:
        """Heavy jobs this person has waiting or running (standby replies don't count)."""
        return sum(1 for j in self._jobs.values()
                   if j["kind"] != "standby" and j["profile_id"] == profile_id and not j["finished_at"])

    def queue_ahead(self, job_id: str) -> Dict[str, Any]:
        """For a queued job: how many heavy jobs run before it and roughly when it starts."""
        snap = {v["id"]: v for v in self.snapshot()}
        me = snap.get(job_id)
        return {"position": me.get("queue_position") if me else None, "starts_in_sec": me.get("starts_in_sec") if me else None}

    # -- view -------------------------------------------------------------------------------------
    def snapshot(self) -> List[Dict[str, Any]]:
        now = time.time()
        out = []
        for job in sorted(self._jobs.values(), key=lambda j: j["created_at"]):
            if job["finished_at"] and now - job["finished_at"] > _DONE_LINGER_SEC:
                continue
            view = {k: job[k] for k in ("id", "kind", "label", "title", "chat_id", "profile_id", "profile_name", "status", "stage",
                                        "preview_url", "preview_rev", "device")}
            elapsed = round(now - job["started_at"]) if job["started_at"] else 0
            est = None
            if job["kind"] != "standby":
                main_est = self._sec_per_unit(job["kind"], job.get("device", "")) * job["units"]
                if job["main_started_at"]:
                    write = job["main_started_at"] - job["started_at"]  # writing is done: its real length
                else:
                    write = (self._timing.get(f"{self._timing_key(job)}_write") or self._timing.get(f"{job['kind']}_write")
                             or _DEFAULT_WRITE_SEC.get(job["kind"], 15.0))
                    write = max(write, elapsed + 5)  # writing is running long: stretch it rather than eat into the rest
                est = round(write + main_est)
            if job["status"] == "done":
                progress = 1.0
            elif job["status"] == "working" and est:
                progress = min(0.97, elapsed / est)  # hold short of full until it actually finishes
            else:
                progress = None  # queued, failed or indeterminate (standby replies)
            view.update(
                elapsed_sec=elapsed,
                estimate_sec=est,
                remaining_sec=max(0, est - elapsed) if est and job["status"] == "working" else None,
                progress=progress,
            )
            out.append(view)
        # The heavy queue is first come, first served (asyncio.Lock wakes waiters in order): number the queued
        # jobs and add up the time left on everything ahead of each one.
        ahead_sec = 0.0
        position = 0
        for view in out:
            if view["kind"] == "standby" or view["status"] in ("done", "failed"):
                continue
            if view["status"] == "working":
                ahead_sec += view["remaining_sec"] or 0
                position += 1
            elif view["status"] == "queued":
                position += 1
                view["queue_position"] = position  # 2 = next in line after the one running
                view["starts_in_sec"] = round(ahead_sec)
                ahead_sec += view["estimate_sec"] or 0
        return out


job_tracker = JobTracker()
