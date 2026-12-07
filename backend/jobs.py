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
from .eta import CURRENT_JOB, eta_runner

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
_LABELS = {"studio": "PixelBro is creating", "movie": "Movie", "video": "Video", "music": "Song", "diffusion": "Image", "reasoning": "Deep reasoning", "coding": "Coding", "pixelos": "App fix"}
_DONE_LINGER_SEC = 8  # finished jobs stay visible briefly so everyone sees them complete
_TIMING_KEY = "job_timing"
_SAMPLES_KEY = "job_timing_samples"
_SAMPLES_KEPT = 7  # recent runs per key; the estimate is their median, so one cold start or odd run barely moves it
_FINISH_PAD_SEC = 8.0  # after the last step: decoding, saving, putting the main model back


def video_units(duration_sec: float, resolution: str, frame_rate: int = 24) -> float:
    from .video import frames_for

    try:
        w, h = (int(x) for x in resolution.split("x"))
    except ValueError:
        w, h = 704, 448
    return max(0.2, frames_for(duration_sec, frame_rate) * w * h / (97 * 704 * 448))


def _moving(job: Dict[str, Any], now: float) -> float:
    """Reported progress moving toward the next milestone at the pace of this job's earlier steps (never reaching it:
    only the step really finishing gets it there)."""
    f, to = job.get("fraction") or 0.0, job.get("fraction_to") or job.get("fraction") or 0.0
    est = job.get("step_sec") or 30.0
    return round(f + (to - f) * min(0.92, max(0.0, now - (job.get("step_at") or now)) / est), 3)


class JobTracker:
    def __init__(self) -> None:
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._on_change: Optional[Callable[[], Awaitable[None]]] = None
        self._publishing: set = set()
        self._tasks: Dict[str, "asyncio.Task"] = {}  # job -> the task doing it, so its owner can cancel it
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
        try:
            conn = get_conn()
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (_SAMPLES_KEY,)).fetchone()
            conn.close()
            self._samples = {k: [float(x) for x in v][-_SAMPLES_KEPT:] for k, v in json.loads(row["value"]).items()} if row else {}
        except Exception:
            self._samples = {}

    def _save_timing(self) -> None:
        try:
            conn = get_conn()
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (_TIMING_KEY, json.dumps(self._timing)))
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (_SAMPLES_KEY, json.dumps(self._samples)))
            conn.commit()
            conn.close()
        except Exception:
            pass

    def _learn(self, key: str, value: float) -> None:
        """Adds one real run time; the key's estimate becomes the median of its recent runs."""
        runs = (self._samples.get(key) or ([self._timing[key]] if key in self._timing else []))[-(_SAMPLES_KEPT - 1):]
        runs.append(round(value, 1))
        self._samples[key] = runs
        ordered = sorted(runs)
        mid = len(ordered) // 2
        self._timing[key] = round(ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2, 1)

    def _sec_per_unit(self, kind: str, device: str = "", model: str = "") -> float:
        if kind == "movie" and "movie" not in self._timing:
            kind = "video"  # until a movie has finished, its shots cost what clips do
        base = f"{kind}@{device}" if device else kind
        # Most specific first: this model on this device, then this device (the Legion learns its own pace), then the kind
        for key in ((f"{base}#{model}" if model else ""), base, kind):
            if key and key in self._timing:
                return self._timing[key]
        return _DEFAULT_SEC_PER_UNIT.get(kind, 60.0)

    @staticmethod
    def _timing_key(job: Dict[str, Any], with_model: bool = False) -> str:
        key = f"{job['kind']}@{job['device']}" if job.get("device") else job["kind"]
        return f"{key}#{job['model']}" if with_model and job.get("model") else key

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
            "fraction": None,   # real progress a job reports (0..1), e.g. "part 3 of 8"; else estimated from the clock
            "fraction_to": None,  # the next milestone: progress moves toward it with the clock, never past it
            "step_at": 0.0,       # when the current milestone was reached
            "step_sec": 0.0,      # how long this job's steps have been taking (moving average)
            "main_started_at": None,  # when the specialist phase (rendering, composing...) began
            "preview_url": "",  # a live draft of the result (videos, images), replaced at the same URL every step
            "preview_rev": 0,  # bumped on every new draft, so clients know to reload it
            "device": device[:40],
            "model": "",  # the specialist model, once known: picture/song models run at very different speeds
            "steps": None,  # live (done, total, first_step_at, last_step_at) for jobs that report denoising steps
            "retry": False,  # handed to another device after a failure: its writing phase is already done
            "ok": None,
        }
        if kind != "standby":
            CURRENT_JOB.set(job_id)   # the model's output in this task counts toward this job's time left
        eta_runner.start(self)
        self._changed()
        return job_id

    def update(self, job_id: str, *, stage: Optional[str] = None, title: Optional[str] = None,
               units: Optional[float] = None, working: bool = False, main_phase: bool = False,
               preview_url: Optional[str] = None, device: Optional[str] = None, model: Optional[str] = None,
               step: Optional[tuple] = None, fraction: Optional[float] = None, fraction_to: Optional[float] = None) -> None:
        """`step`: (done, total) denoising steps of the specialist, when it reports them."""
        job = self._jobs.get(job_id)
        if not job:
            return
        if (device is not None and device[:40] != job["device"] and job["kind"] != "standby" and job["started_at"]
                and not job["finished_at"]):
            # Handed to another device (the Legion or phone couldn't): time spent there says nothing about this one,
            # so the clock and the step count start again, and the writing already done isn't learned twice
            job.update(device=device[:40], started_at=None, main_started_at=None, steps=None, retry=True, model="")
            job["status"] = "queued"
        if working and job["status"] == "queued":
            job["status"], job["started_at"] = "working", time.time()
        if model is not None:
            job["model"] = str(model)[:60]
        if fraction is not None:
            f = max(0.0, min(0.97, float(fraction)))
            now = time.time()
            if job.get("step_at") and f > (job.get("fraction") or 0):   # learn this job's pace from its own steps
                took = now - job["step_at"]
                job["step_sec"] = took if not job.get("step_sec") else 0.6 * job["step_sec"] + 0.4 * took
            job["fraction"], job["step_at"] = f, now
            job["fraction_to"] = max(f, min(0.97, float(fraction_to))) if fraction_to is not None else f
        if main_phase and job["started_at"] and not job["main_started_at"]:
            now = time.time()
            job["main_started_at"] = now
            if not job["retry"]:  # learn how long the writing phase takes for this kind
                self._learn(f"{self._timing_key(job)}_write", now - job["started_at"])
                self._save_timing()
        if step is not None and job["main_started_at"]:
            try:
                done, total = int(step[0]), int(step[1])
            except (TypeError, ValueError, IndexError):
                done = total = 0
            if total > 0 and 0 < done <= total:
                now = time.time()
                prev = job["steps"]
                first = prev[2] if prev and prev[1] == total and done >= prev[0] else now
                job["steps"] = (done, total, first if done > 1 else now, now)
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

    def attach(self, job_id: str, task: "asyncio.Task") -> None:
        self._tasks[job_id] = task
        self._changed()

    def cancel(self, job_id: str) -> bool:
        """Cancels a waiting or running job (its task stops at the next await; the caller tidies up)."""
        job, task = self._jobs.get(job_id), self._tasks.get(job_id)
        if not job or job["finished_at"] or not task or task.done():
            return False
        job["cancel_requested"] = True
        job["stage"] = "Cancelling…"
        self._changed()
        task.cancel()
        return True

    def cancel_requested(self, job_id: str) -> bool:
        return bool((self._jobs.get(job_id) or {}).get("cancel_requested"))

    def finish(self, job_id: str, ok: bool) -> None:
        job = self._jobs.get(job_id)
        self._tasks.pop(job_id, None)
        if not job or job["finished_at"]:
            return
        now = time.time()
        stage = "Done" if ok else ("Cancelled" if job.get("cancel_requested") else "Didn't finish")
        job.update(status="done" if ok else "failed", finished_at=now, ok=ok, stage=stage, preview_url="")
        try:
            eta_runner.finished(job, ok)
        except Exception as exc:
            print(f"[eta] couldn't learn from {job_id}: {exc}", flush=True)
        kind = job["kind"]
        if ok and kind in _DEFAULT_SEC_PER_UNIT and job["started_at"]:
            # Per-unit time covers the specialist phase only; the writing phase is learned on its own
            actual = (now - (job["main_started_at"] or job["started_at"])) / job["units"]
            self._learn(self._timing_key(job), actual)
            if job.get("model"):
                self._learn(self._timing_key(job, with_model=True), actual)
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

    def _prior(self, job: Dict[str, Any], now: float) -> Optional[int]:
        """The tracker's own length estimate (learned per kind and size, denoising steps): the time-left runner
        (backend/eta.py) starts from it and corrects it with what the job is really doing."""
        elapsed = round(now - job["started_at"]) if job["started_at"] else 0
        est = None
        if job["kind"] != "standby":
            main_est = self._sec_per_unit(job["kind"], job.get("device", ""), job.get("model", "")) * job["units"]
            if job["main_started_at"]:
                write = job["main_started_at"] - job["started_at"]  # writing is done: its real length
                main_elapsed = now - job["main_started_at"]
                st = job["steps"]
                if st and st[0] >= 2 and st[3] > st[2]:
                    # Measured pace of the denoising steps: trust it more the further along it is
                    done, total, first, last = st
                    left = max(0.0, (last - first) / (done - 1) * (total - done) - (now - last))
                    from_steps = main_elapsed + left + _FINISH_PAD_SEC
                    weight = min(1.0, 0.3 + 0.7 * done / total)
                    main_est = weight * from_steps + (1 - weight) * max(main_est, main_elapsed + _FINISH_PAD_SEC)
            elif job["retry"]:
                write = elapsed  # writing was done on the first device
            else:
                write = (self._timing.get(f"{self._timing_key(job)}_write") or self._timing.get(f"{job['kind']}_write")
                         or _DEFAULT_WRITE_SEC.get(job["kind"], 15.0))
                write = max(write, elapsed + 5)  # writing is running long: stretch it rather than eat into the rest
            est = round(write + main_est)
        return est

    # -- view -------------------------------------------------------------------------------------
    def snapshot(self) -> List[Dict[str, Any]]:
        now = time.time()
        out = []
        for job in sorted(self._jobs.values(), key=lambda j: j["created_at"]):
            if job["finished_at"] and now - job["finished_at"] > _DONE_LINGER_SEC:
                continue
            view = {k: job[k] for k in ("id", "kind", "label", "title", "chat_id", "profile_id", "profile_name", "status", "stage",
                                        "preview_url", "preview_rev", "device")}
            # Its owner (or the Host) can cancel it: anything with a task attached, and movies (their own stop)
            view["cancellable"] = (not job["finished_at"] and not job.get("cancel_requested")
                                   and (job["id"] in self._tasks or job["kind"] == "movie"))
            elapsed = round(now - job["started_at"]) if job["started_at"] else 0
            est = self._prior(job, now)
            if job["status"] == "queued" and job["kind"] != "standby":   # the runner's learned length for jobs still waiting
                est = round(eta_runner._prior_total(job, est)[0])
            if job["status"] == "done":
                progress = 1.0
            elif job["status"] == "working" and est:
                progress = min(0.97, elapsed / est)  # hold short of full until it actually finishes
            else:
                progress = None  # queued, failed or indeterminate (standby replies)
            eta = eta_runner.view(job["id"], now - job["started_at"]) if job["status"] == "working" and job["started_at"] else None
            if eta:   # the time-left runner's answer wins: one estimate for the bar, the countdown and the queue
                est, progress = eta["estimate_sec"], eta["progress"]
            view.update(
                elapsed_sec=elapsed,
                estimate_sec=est,
                remaining_sec=(eta["remaining_sec"] if eta else max(0, est - elapsed)) if est and job["status"] == "working" else None,
                progress=progress if eta else _moving(job, now) if job.get("fraction") is not None and job["status"] == "working" else progress,
                eta=bool(eta),
                eta_conf=eta["eta_conf"] if eta else None,
                fraction=job.get("fraction") if job["status"] == "working" else None,
                fraction_to=job.get("fraction_to") if job["status"] == "working" else None,
                step_elapsed=round(now - job["step_at"], 1) if job.get("step_at") and job["status"] == "working" else 0,
                step_sec=round(job.get("step_sec") or 30.0, 1),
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
