"""
The time-left runner (2026-11-30, the user's spec: "a runner to run alongside the process with the sole purpose of
estimating how long until the model finishes its task").

The job tracker used to guess a job's length once, from a fixed per-kind average, and never corrected it by what the
job was really doing: app builds and fixes (kind "pixelos") had no learned time at all, their reported progress
("part 3 of 8") had nothing to do with time, and the bar and the "N min left" disagreed. This runner is a background
task on the server, beside the jobs, that does nothing but estimate. Once a second, for every running job, it looks at:

  * the learned length of this kind of job (per unit of size, per device), from finished runs;
  * the milestones the job reports (`fraction`), turned into time through a learned *progress curve*: how far through
    its time a job of this kind really is when it reports a given milestone (planning may report 8% but take 30%);
  * the model's live output: every streamed chunk of the model working for the job is counted (runtime_manager
    reports them through the CURRENT_JOB context), against how long that kind of answer usually is and how fast the
    model is writing right now, so a long answer or a slow model shows up straight away;
  * the denoising steps of picture/video/song models, through the tracker's own step pace.

It blends them (trusting measured progress more the further the job has got), corrects for its own past bias (how
wrong it was, on average, for this kind of job), and smooths the result so the countdown ticks down one second per
second and corrects gently instead of jumping. When a job finishes it learns from it: the length, the curve, the
answer lengths and its own error. Pages get the result through the tracker's snapshot (estimate_sec, remaining_sec,
progress, eta_conf) and a jobs_updated push every few seconds while anything runs.

No model is used: it's arithmetic on timings, so it never competes with the work it is timing.
"""
import asyncio
import bisect
import contextvars
import hashlib
import json
import time
from typing import Any, Dict, List, Optional, Tuple

from .database import get_conn

CURRENT_JOB: contextvars.ContextVar[str] = contextvars.ContextVar("pixelbro_current_job", default="")

TICK_SEC = 1.0
PUSH_EVERY_SEC = 5.0        # pages get fresh numbers this often while a job runs (they count down in between)
_STORE_KEY = "eta_runner"
_KEPT = 9                   # recent runs remembered per key (medians, so one odd run barely moves anything)
_CURVE_KEPT = 7
_SAMPLE_EVERY = 5.0         # predictions recorded this often during a run, to measure the runner's own error
_DEFAULT_TOTAL = {          # seconds per unit before anything was learned (kinds the tracker has no default for)
    "pixelos:Building": 480.0, "pixelos:Editing": 240.0, "pixelos:Fixing": 300.0, "pixelos": 300.0, "studio": 360.0,
}
_DEFAULT_TAIL = 4.0         # seconds from the model's last answer to the job really finishing (saving, checks)


def _median(xs: List[float]) -> Optional[float]:
    if not xs:
        return None
    s = sorted(xs)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


def _call_key(messages: List[Dict[str, Any]], slot: str) -> str:
    """Which kind of model call this is (plan, code block, review...): the start of its system prompt."""
    system = next((m.get("content") or "" for m in messages if m.get("role") == "system"), "")
    return f"{slot}:{hashlib.sha256(system[:300].encode('utf-8', 'replace')).hexdigest()[:10]}"


class EtaRunner:
    def __init__(self) -> None:
        self._tracker: Any = None
        self._task: Optional[asyncio.Task] = None
        self._live: Dict[str, Dict[str, Any]] = {}     # job id -> the runner's working state for it
        self._calls: Dict[str, Dict[str, Any]] = {}    # job id -> the model call streaming for it right now
        self._learned: Dict[str, Any] = {"totals": {}, "curves": {}, "calls": {}, "bias": {}, "tails": {}, "errors": {}}
        self._loaded = False
        self._last_push = 0.0

    # -- storage ---------------------------------------------------------------------------------
    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            conn = get_conn()
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (_STORE_KEY,)).fetchone()
            conn.close()
            if row:
                data = json.loads(row["value"])
                for k in self._learned:
                    if isinstance(data.get(k), dict):
                        self._learned[k] = data[k]
        except Exception as exc:
            print(f"[eta] couldn't load what it learned: {exc}", flush=True)

    def _save(self) -> None:
        try:
            conn = get_conn()
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (_STORE_KEY, json.dumps(self._learned)))
            conn.commit()
            conn.close()
        except Exception as exc:
            print(f"[eta] couldn't save what it learned: {exc}", flush=True)

    def _remember(self, table: str, key: str, value: Any, kept: int = _KEPT) -> None:
        runs = list(self._learned[table].get(key) or [])[-(kept - 1):]
        runs.append(value)
        self._learned[table][key] = runs

    # -- keys --------------------------------------------------------------------------------------
    @staticmethod
    def _keys(job: Dict[str, Any]) -> List[str]:
        """Most specific first: kind and flavour (an app being built vs changed) on this device, then without device."""
        kind = job["kind"]
        flavour = (job.get("title") or "").split(" ")[0] if kind == "pixelos" else ""
        base = f"{kind}:{flavour}" if flavour in ("Building", "Editing", "Fixing") else kind
        dev = job.get("device") or ""
        out = [f"{base}@{dev}"] if dev else []
        out.append(base)
        if base != kind:
            out.append(kind)
        return out

    def _lookup(self, table: str, job: Dict[str, Any]) -> Tuple[Optional[str], Any]:
        for k in self._keys(job):
            if self._learned[table].get(k):
                return k, self._learned[table][k]
        return None, None

    # -- what the model is writing (runtime_manager calls these) ----------------------------------
    def call_started(self, messages: List[Dict[str, Any]], slot: str) -> Optional[str]:
        job_id = CURRENT_JOB.get()
        if not job_id or not self._tracker or job_id not in self._tracker._jobs:
            return None
        self._calls[job_id] = {"key": _call_key(messages, slot), "t0": time.time(), "chars": 0, "first": 0.0, "last": 0.0}
        live = self._live.get(job_id)
        if live:
            live["calls"] = live.get("calls", 0) + 1
        return job_id

    def streamed(self, job_id: Optional[str], n_chars: int) -> None:
        call = self._calls.get(job_id or "")
        if not call:
            return
        now = time.time()
        if not call["chars"]:
            call["first"] = now
        call["chars"] += n_chars
        call["last"] = now

    def call_ended(self, job_id: Optional[str], ok: bool) -> None:
        call = self._calls.pop(job_id or "", None)
        if not call:
            return
        if ok and call["chars"] > 20:
            rate = call["chars"] / max(0.5, call["last"] - call["first"]) if call["last"] > call["first"] else 0.0
            self._remember("calls", call["key"], [call["chars"], round(rate, 1)])
        live = self._live.get(job_id or "")
        if live is not None:
            live["last_call_end"] = time.time()

    # -- the estimate ------------------------------------------------------------------------------
    def _prior_total(self, job: Dict[str, Any], tracker_est: Optional[float]) -> Tuple[float, float]:
        """(expected total seconds, how sure: 0..1) before looking at this run's progress."""
        units = max(0.1, float(job.get("units") or 1.0))
        key, runs = self._lookup("totals", job)
        if runs:
            m = _median([float(x) for x in runs]) or 0.0
            return m * units, min(0.9, 0.35 + 0.08 * len(runs))
        for k in self._keys(job):   # kinds the tracker has no learned length for (app builds, free-time work)
            if k.split("@")[0] in _DEFAULT_TOTAL:
                return _DEFAULT_TOTAL[k.split("@")[0]] * units, 0.15
        if tracker_est:
            return float(tracker_est), 0.3
        return 120.0 * units, 0.1

    def _curve(self, job: Dict[str, Any]) -> Optional[List[Tuple[float, float]]]:
        """The learned map from a reported milestone to the share of the time gone: the median over recent runs."""
        _, runs = self._lookup("curves", job)
        if not runs:
            return None
        grid = [i / 20 for i in range(21)]
        pts = []
        for f in grid:
            vals = [self._interp(run, f) for run in runs if run]
            pts.append((f, _median(vals) or f))
        for i in range(1, len(pts)):   # keep it rising
            if pts[i][1] < pts[i - 1][1]:
                pts[i] = (pts[i][0], pts[i - 1][1])
        return pts

    @staticmethod
    def _interp(points: List[List[float]], f: float) -> float:
        pts = sorted((float(a), float(b)) for a, b in points)
        pts = [(0.0, 0.0)] + pts + [(1.0, 1.0)]
        xs = [p[0] for p in pts]
        i = bisect.bisect_left(xs, f)
        if i <= 0:
            return 0.0
        if i >= len(pts):
            return 1.0
        (x0, y0), (x1, y1) = pts[i - 1], pts[i]
        return y0 if x1 <= x0 else y0 + (y1 - y0) * (f - x0) / (x1 - x0)

    def _time_share(self, job: Dict[str, Any], f: float) -> float:
        curve = self._curve(job)
        return self._interp([[a, b] for a, b in curve], f) if curve else f

    def _call_left(self, job_id: str) -> Optional[Tuple[float, float]]:
        """For the model call streaming right now: (seconds it still needs, how far through it is 0..1)."""
        call = self._calls.get(job_id)
        if not call:
            return None
        lengths = self._call_lengths(call["key"])
        now = time.time()
        if not call["chars"] or not call["last"] or call["last"] <= call["first"]:
            # Still reading the prompt (or thinking): as long as such a call usually takes to start
            return None
        rate = call["chars"] / max(0.5, call["last"] - call["first"])
        if not lengths:
            return None
        # How long this answer will be, given how much it has written already: the usual length of such answers
        # that were at least this long (answers come in very different lengths), or a bit more than now when none were
        longer = sorted(x for x in lengths if x > call["chars"] * 1.02)
        # the longer side of those (70th percentile): a countdown stuck at "almost done" is worse than finishing early
        expected = longer[min(len(longer) - 1, int(len(longer) * 0.7))] if longer else call["chars"] * 1.25
        left_chars = expected - call["chars"]
        return max(0.0, left_chars / rate - (now - call["last"])), min(0.98, call["chars"] / expected)

    def _call_lengths(self, key: str) -> List[float]:
        return [float(x[0] if isinstance(x, list) else x) for x in self._learned["calls"].get(key) or []]

    def _speed(self, job_id: str) -> float:
        """How much slower (>1) or faster (<1) the model is writing right now than it usually writes this kind of
        answer: a busy or swapped-out model stretches everything still to come, not just this answer."""
        call = self._calls.get(job_id)
        if not call or call["chars"] < 200 or call["last"] - call["first"] < 3:
            return self._live.get(job_id, {}).get("speed", 1.0)
        rates = [float(x[1]) for x in self._learned["calls"].get(call["key"]) or [] if isinstance(x, list) and x[1]]
        usual = _median(rates)
        if not usual:
            return 1.0
        now_rate = call["chars"] / max(0.5, call["last"] - call["first"])
        speed = max(0.5, min(3.0, usual / max(now_rate, 0.1)))
        live = self._live.get(job_id)
        if live is not None:
            live["speed"] = speed   # remembered for the steps between answers
        return speed

    def _raw(self, job: Dict[str, Any], tracker_est: Optional[float], now: float) -> Tuple[float, float]:
        """(seconds left, confidence 0..1) from everything known right now, before smoothing."""
        elapsed = max(0.0, now - (job.get("started_at") or now))
        prior, sure = self._prior_total(job, tracker_est)
        speed = self._speed(job["id"])
        if speed != 1.0:
            prior = elapsed + max(0.0, prior - elapsed) * speed   # what's left of the usual length, at today's pace
        f = job.get("fraction")
        conf = sure
        if f is not None:
            # Milestones, made into time through the learned curve; between milestones the model's own output
            # (when it is writing) or the clock tells how far through the current step it is
            f_to = job.get("fraction_to") or f
            c0, c1 = self._time_share(job, f), self._time_share(job, max(f, f_to))
            step_elapsed = max(0.0, now - (job.get("step_at") or now))
            call = self._call_left(job["id"])
            if call and c1 > c0:
                within = call[1]
            else:
                step_expected = max(3.0, prior * (c1 - c0)) if c1 > c0 else 30.0
                within = min(0.9, step_elapsed / step_expected)
            c_now = c0 + (c1 - c0) * within
            if c_now > 0.04:
                w = min(0.92, 0.25 + c_now)          # measured progress counts more the further along
                total = w * (elapsed / c_now) + (1 - w) * prior
                conf = max(conf, min(0.95, 0.3 + c_now * 0.7))
            else:
                total = prior
            left = total - elapsed
            if call:
                left = max(left, call[0] + _DEFAULT_TAIL)   # the answer being written must at least finish
        else:
            left = prior - elapsed
            call = self._call_left(job["id"])
            if call:
                # A job that is one long answer (deep reasoning, coding): the answer's own pace says it best
                _, tails = self._lookup("tails", job)
                tail = _median([float(x) for x in tails]) if tails else _DEFAULT_TAIL
                by_stream = call[0] + tail
                w = min(0.8, 0.25 + 0.6 * call[1])
                left = w * by_stream + (1 - w) * left
                conf = max(conf, min(0.9, 0.3 + call[1] * 0.6))
            if job.get("steps") and tracker_est:
                # Denoising steps: the tracker already turns their measured pace into an estimate
                left = 0.5 * left + 0.5 * (tracker_est - elapsed)
                conf = max(conf, 0.6)
        if left < 2.0:
            # Past what was expected: it isn't done, so expect a little more, more the longer it overruns
            over = elapsed - max(prior, 1.0)
            left = max(2.0, min(120.0, 0.12 * max(0.0, over) + 5.0))
            conf = min(conf, 0.35)
        # Its own track record for this kind of job: if it has been low by 30%, it adds 30%
        _, bias = self._lookup("bias", job)
        if bias and len(bias) >= 3 and not (f is None and self._calls.get(job["id"])):
            # (not while one long answer is being measured directly: its own pace is better evidence)   # halfway (in ratio terms) toward its record: one odd run can't swing it
            left *= max(0.6, min(1.8, _median([float(x) for x in bias]) or 1.0)) ** 0.5
        return left, conf

    # -- the loop --------------------------------------------------------------------------------
    def start(self, tracker: Any) -> None:
        self._tracker = tracker
        self._load()
        if self._task and not self._task.done():
            return
        try:
            self._task = asyncio.get_running_loop().create_task(self._run())
        except RuntimeError:
            self._task = None   # no event loop (a script): estimates fall back to the tracker's own

    async def _run(self) -> None:
        print("[eta] time-left runner started", flush=True)
        while True:
            try:
                await asyncio.sleep(TICK_SEC)
                self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[eta] tick failed: {type(exc).__name__}: {exc}", flush=True)
                await asyncio.sleep(5)

    def tick(self, now: Optional[float] = None) -> None:
        tr = self._tracker
        if not tr:
            return
        now = now or time.time()
        working = []
        for job in list(tr._jobs.values()):
            if job["kind"] == "standby" or job["finished_at"] or job["status"] != "working" or not job.get("started_at"):
                continue
            live = self._live.get(job["id"])
            if not live or live["started_at"] != job["started_at"]:   # new, or handed to another device: start over
                live = self._live[job["id"]] = {"started_at": job["started_at"], "shown": None, "at": now, "samples": [],
                                                 "curve": [], "last_f": None, "conf": 0.0, "pushed": None}
            self._step(job, live, now)
            working.append(job["id"])
        for gone in [j for j in self._live if j not in tr._jobs]:
            self._live.pop(gone, None)
        if working and now - self._last_push >= PUSH_EVERY_SEC:
            self._last_push = now
            tr._changed()

    def _step(self, job: Dict[str, Any], live: Dict[str, Any], now: float) -> None:
        tracker_est = self._tracker._prior(job, now)
        raw, conf = self._raw(job, tracker_est, now)
        elapsed = now - job["started_at"]
        f = job.get("fraction")
        if f is not None and f != live["last_f"]:
            live["last_f"] = f
            live["curve"].append([round(f, 4), round(elapsed, 1)])
        shown = live["shown"]
        dt = max(0.0, now - live["at"])
        if shown is None:
            shown = raw
        else:
            shown = max(0.0, shown - dt)                       # the countdown ticks down by the clock...
            gap = raw - shown
            rate = 0.3 if abs(gap) > 0.25 * max(shown, 10) else 0.15
            shown += gap * min(1.0, rate * dt / TICK_SEC)      # ...and drifts toward the fresh estimate
        shown = max(1.0, shown)
        live.update(shown=shown, at=now, conf=conf, raw=raw)
        if not live["samples"] or now - live["samples"][-1][0] >= _SAMPLE_EVERY:
            live["samples"].append([now, round(elapsed, 1), round(raw, 1)])

    # -- results for the tracker's snapshot --------------------------------------------------------
    def view(self, job_id: str, elapsed: float) -> Optional[Dict[str, Any]]:
        live = self._live.get(job_id)
        if not live or live.get("shown") is None:
            return None
        left = live["shown"] - max(0.0, time.time() - live["at"])
        left = max(1.0, left)
        total = elapsed + left
        return {"remaining_sec": round(left), "estimate_sec": round(total),
                "progress": round(min(0.99, elapsed / total) if total > 0 else 0.0, 3), "eta_conf": round(live["conf"], 2)}

    # -- learning when a job ends ------------------------------------------------------------------
    def finished(self, job: Dict[str, Any], ok: bool) -> None:
        live = self._live.pop(job["id"], None)
        self._calls.pop(job["id"], None)
        if not ok or not live or not job.get("started_at") or live["started_at"] != job["started_at"]:
            return
        total = (job["finished_at"] or time.time()) - job["started_at"]
        if total < 2:
            return
        keys = self._keys(job)
        units = max(0.1, float(job.get("units") or 1.0))
        for k in keys:
            self._remember("totals", k, round(total / units, 1))
        if live["curve"]:
            pts = [[f, round(min(1.0, t / total), 4)] for f, t in live["curve"] if 0 < f < 1]
            if pts:
                for k in keys:
                    self._remember("curves", k, pts, _CURVE_KEPT)
        if live.get("last_call_end") and job.get("fraction") is None:
            for k in keys:
                self._remember("tails", k, round(max(0.0, job["finished_at"] - live["last_call_end"]), 1))
        # How wrong it was: actual time left / what it said, over the middle of the run
        ratios, errs = [], {}
        for _, el, raw in live["samples"]:
            share = el / total
            actual = total - el
            if 0.1 <= share <= 0.9 and raw > 1:
                ratios.append(actual / raw)
            for mark in (0.25, 0.5, 0.75):
                if abs(share - mark) < 0.08 and str(mark) not in errs:
                    errs[str(mark)] = round(abs(raw - actual) / max(actual, 1.0), 2)
        if ratios:
            r = _median(ratios) or 1.0
            for k in keys:
                self._remember("bias", k, round(max(0.4, min(2.5, r)), 3))
        if errs:
            for k in keys:
                self._remember("errors", k, errs)
        self._save()
        print(f"[eta] {keys[0]} took {total:.0f}s; error in time left at 25/50/75%: "
              f"{errs.get('0.25', '-')}/{errs.get('0.5', '-')}/{errs.get('0.75', '-')}", flush=True)

    def stats(self) -> Dict[str, Any]:
        """For the Host: what it has learned and how accurate it has been, per kind of job."""
        out = {}
        for k, runs in self._learned["totals"].items():
            if "@" in k:
                continue
            errs = self._learned["errors"].get(k) or []
            avg = {m: round(sum(e[m] for e in errs if m in e) / max(1, sum(1 for e in errs if m in e)), 2)
                   for m in ("0.25", "0.5", "0.75")} if errs else {}
            out[k] = {"runs": len(runs), "typical_sec_per_unit": _median([float(x) for x in runs]),
                      "bias": _median([float(x) for x in self._learned["bias"].get(k) or []]), "error_in_time_left": avg}
        return out


eta_runner = EtaRunner()
