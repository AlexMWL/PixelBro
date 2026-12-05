"""
Movies: "make a 5 minute movie about ..." -> a film of up to MAX_MOVIE_SEC, stitched from many LTX-2.3 shots.

1. Plan (main model): an outline (title, logline, visual style, characters, scenes with lengths, a score style), then
   each scene broken into shots of SHOT_MIN-SHOT_MAX seconds. A shot either CONTINUES the previous one (same camera,
   the action carries on) or CUTS to a new angle. Every shot prompt carries the same style and character looks, so
   people and places stay recognisable from shot to shot.
2. Render, one shot at a time:
   - a continuing shot is made with `extend --distilled` from the previous shot: its last 25 frames and their audio
     are pinned, so motion and sound flow straight on, and only the new footage is kept;
   - a cut is a fresh text-to-video shot.
   Between shots the GPU is handed to anyone waiting (an image, a song), then the movie carries on.
3. Stitch with ffmpeg: shots within a scene are joined frame-exact; scenes meet with a short dissolve (picture and
   sound). Optionally a music score (ACE-Step, instrumental) is laid under the whole film.

Its owner (or the Host) can stop a movie at any time: the shots finished so far are still stitched and delivered.
"""

import asyncio
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .video import FFMPEG, FILM_LOOK, GENERATED_VIDEO_DIR, PROJECT_ROOT, frames_for, realism

MAX_MOVIE_SEC = 300
DEFAULT_MOVIE_SEC = 60
SHOT_MIN, SHOT_MAX = 4, 10
SCENE_DISSOLVE_SEC = 0.6
SCORE_VOLUME = 0.32  # under the shots' own sound (dialogue, ambience)
WORK_DIR = PROJECT_ROOT / "cache" / "movies"
FFPROBE = str(Path(FFMPEG).with_name("ffprobe"))

_stop_requests: set = set()
_rendering: set = set()  # movie jobs whose shot is the clip the video engine is rendering right now


def request_stop(job_id: str) -> None:
    _stop_requests.add(job_id)


def stop_requested(job_id: str) -> bool:
    return job_id in _stop_requests


def is_rendering(job_id: str) -> bool:
    return job_id in _rendering


# ------------------------------------------------------------------ request detection
def movie_length(prompt: str, explicit_length_sec: Optional[float]) -> Optional[int]:
    """Seconds of film if this video request is a movie: `/movie`, or a movie/film/short film, or any video longer
    than a single clip can be (over 20 s). None for an ordinary clip."""
    p = (prompt or "").lower().strip()
    wants_movie = p.startswith("/movie") or re.search(r"\b(movie|film|short\s+film|feature|episode|trailer)\b", p)
    if explicit_length_sec and explicit_length_sec > 20:
        return int(min(MAX_MOVIE_SEC, explicit_length_sec))
    if wants_movie:
        return int(min(MAX_MOVIE_SEC, max(30, explicit_length_sec or DEFAULT_MOVIE_SEC)))
    return None


def wants_score(prompt: str) -> bool:
    return not re.search(r"\b(no|without)\s+(music|score|soundtrack)\b|\bsilent\b", (prompt or "").lower())


# ------------------------------------------------------------------ planning
def _json_from(text: str) -> Dict[str, Any]:
    m = re.search(r"\{[\s\S]*\}", text or "")
    if not m:
        return {}
    try:
        return json.loads(m.group(0))
    except ValueError:
        # Small models sometimes add trailing commas
        try:
            return json.loads(re.sub(r",\s*([}\]])", r"\1", m.group(0)))
        except ValueError:
            return {}


def _fit_lengths(lengths: List[float], total: float, lo: float, hi: float) -> List[int]:
    """Scale lengths to add up to `total`, each kept within lo..hi (whole seconds)."""
    if not lengths:
        return []
    s = sum(lengths) or 1
    out = [max(lo, min(hi, round(x * total / s))) for x in lengths]
    # nudge the rounding error onto shots that have room
    diff = int(round(total - sum(out)))
    i = 0
    while diff and i < 4 * len(out):
        k = i % len(out)
        if diff > 0 and out[k] < hi:
            out[k] += 1
            diff -= 1
        elif diff < 0 and out[k] > lo:
            out[k] -= 1
            diff += 1
        i += 1
    return [int(x) for x in out]


async def plan_movie(request: str, total_sec: int, main_cfg: Dict[str, Any], history: str, score: bool) -> Dict[str, Any]:
    from .runtime_manager import runtime_manager

    async def ask(system: str, user: str, temperature: float = 0.7) -> Dict[str, Any]:
        for _ in range(2):
            res = await runtime_manager.generate_chat(
                "main", main_cfg, [{"role": "system", "content": system}, {"role": "user", "content": user}],
                keep_alive="10m", temperature=temperature, silent_bus=True,
            )
            data = _json_from(res.get("content") or "") if res.get("ok") else {}
            if data:
                return data
        return {}

    n_scenes = max(1, min(10, round(total_sec / 30)))
    outline = await ask(
        "You are PixelBro's film director, planning a short film made from AI-generated video shots (each shot comes "
        "with its own sound). Reply with ONLY JSON:\n"
        '{"title": "film title", "logline": "one sentence", '
        '"style": "the visual style every shot shares: medium, look, palette, lighting, lens. Photorealistic live-action '
        'footage on a real cinema camera unless the request asks for animation or another drawn or rendered style", '
        '"characters": [{"name": "short name", "look": "fixed visual description: age, build, face, hair, clothing, colours"}], '
        '"score": "instrumental music style for the soundtrack: genre, instruments, mood, tempo", '
        f'"scenes": [{{"summary": "what happens, 1-2 sentences", "setting": "where and when, concrete", "duration_sec": 30}}]}}\n'
        f"Rules: about {n_scenes} scenes whose durations add up to {total_sec} seconds; a clear beginning, middle and "
        "end; mostly visual storytelling with little dialogue; at most 3 characters; no on-screen text.",
        f"Recent conversation:\n{history}\n\nFilm request: {request}\nLength: {total_sec} seconds.",
    )
    title = str(outline.get("title") or "Untitled film").strip()[:80]
    style = str(outline.get("style") or "photorealistic live-action footage, natural light, 35mm film look").strip()[:400]
    characters = [
        {"name": str(c.get("name") or "").strip()[:40], "look": str(c.get("look") or "").strip()[:300]}
        for c in (outline.get("characters") or []) if isinstance(c, dict) and c.get("name")
    ][:4]
    scenes_in = [s for s in (outline.get("scenes") or []) if isinstance(s, dict)] or [{"summary": request, "setting": ""}]
    scene_lengths = _fit_lengths([float(s.get("duration_sec") or 30) for s in scenes_in], total_sec, SHOT_MIN, total_sec)
    cast = "\n".join(f"- {c['name']}: {c['look']}" for c in characters) or "- (no recurring characters)"

    scenes: List[Dict[str, Any]] = []
    for i, (sc, length) in enumerate(zip(scenes_in, scene_lengths)):
        n_shots = max(1, round(length / 7))
        data = await ask(
            "You are PixelBro's film director breaking one scene into shots for a text-to-video model that also makes "
            "the sound. Reply with ONLY JSON:\n"
            '{"shots": [{"prompt": "40-110 words, present tense: who is in shot (by their look), exactly what they do, '
            "the setting, lighting, camera framing and movement, and what we hear (ambience, sound effects, or a short "
            f'line of dialogue in quotes){"; no music" if score else ""}", "duration_sec": 7, "continues": false}}]}}\n'
            f"Rules: about {n_shots} shots adding up to {length} seconds, each {SHOT_MIN}-{SHOT_MAX} s. "
            '"continues": true means the shot carries straight on from the previous shot with the same camera in the same '
            "place, the action flowing on (use it for longer continuous moments, never for a change of place or a new "
            "camera angle); false means a cut to a new angle. The first shot is always "
            "a cut. Each shot is one continuous take with no cuts inside it. Describe characters by their look every time.",
            f"Film: {title}. {outline.get('logline') or ''}\nVisual style: {style}\nCharacters:\n{cast}\n\n"
            f"Scene {i + 1} of {len(scenes_in)}: {sc.get('summary') or ''}\nSetting: {sc.get('setting') or ''}",
            temperature=0.6,
        )
        shots_in = [s for s in (data.get("shots") or []) if isinstance(s, dict) and s.get("prompt")]
        if not shots_in:
            shots_in = [{"prompt": f"{sc.get('summary') or request}. {sc.get('setting') or ''}", "duration_sec": length}]
        # Long scenes with one shot: split it into continuing shots
        lengths = _fit_lengths([float(s.get("duration_sec") or 7) for s in shots_in], length, SHOT_MIN, SHOT_MAX)
        shots = []
        for k, (s, d) in enumerate(zip(shots_in, lengths)):
            text = re.sub(r"^\s*(?:(?:CUT|FADE|DISSOLVE|SMASH CUT|MATCH CUT)\s+(?:TO|IN|OUT)|FADE IN|INT\.|EXT\.)\s*[:.\-]*\s*", "",
                          str(s["prompt"]).strip(), flags=re.IGNORECASE)
            shots.append({"prompt": text[:1200], "duration_sec": d,
                          "continues": bool(s.get("continues")) and k > 0})
        while sum(x["duration_sec"] for x in shots) < length - 2:  # shots were capped at SHOT_MAX
            extra = min(SHOT_MAX, max(SHOT_MIN, length - sum(x["duration_sec"] for x in shots)))
            shots.append({"prompt": f"The action continues: {shots[-1]['prompt']}", "duration_sec": extra, "continues": True})
        scenes.append({"summary": str(sc.get("summary") or "")[:300], "setting": str(sc.get("setting") or "")[:200], "shots": shots})

    return {"title": title, "logline": str(outline.get("logline") or "")[:300], "style": style, "characters": characters,
            "score": str(outline.get("score") or "cinematic orchestral film score").strip()[:300] if score else "",
            "scenes": scenes}


def shot_prompt(plan: Dict[str, Any], shot: Dict[str, Any]) -> str:
    """The shot as written, plus the film's shared style and the look of each character it mentions."""
    text = shot["prompt"]
    if shot.get("continues"):
        # Extend otherwise sometimes cuts to a new angle part-way through the new footage
        text = "One continuous take with no cut, the same camera and setting as the moment before: " + text
    looks = [f"{c['name']}: {c['look']}" for c in plan["characters"] if c["name"] and c["name"].lower() in text.lower()]
    tail = f" Visual style: {plan['style']}."
    if looks:
        tail += " " + " ".join(looks)
    return (text + tail)[:1800]


def flat_shots(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for si, sc in enumerate(plan["scenes"]):
        for k, sh in enumerate(sc["shots"]):
            out.append({**sh, "scene": si, "continues": sh["continues"] and k > 0})
    return out


# ------------------------------------------------------------------ ffmpeg helpers
async def _run(*args: str, timeout: int = 1800) -> bool:
    p = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    try:
        _, err = await asyncio.wait_for(p.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        p.kill()
        return False
    if p.returncode != 0:
        print("[movie] ffmpeg failed:", (err or b"").decode("utf-8", "replace")[-600:])
    return p.returncode == 0


async def _probe(path: Path) -> Dict[str, Any]:
    p = await asyncio.create_subprocess_exec(
        FFPROBE, "-v", "error", "-show_entries", "stream=codec_type,nb_frames,width,height:format=duration", "-of", "json", str(path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    out, _ = await p.communicate()
    try:
        info = json.loads(out or b"{}")
    except ValueError:
        info = {}
    streams = info.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    return {
        "frames": int(video.get("nb_frames") or 0),
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
        "duration": float((info.get("format") or {}).get("duration") or 0),
    }


_ENC = ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]


async def normalize(src: Path, dst: Path, fps: int, size: str, start_frame: int = 0, film_look: bool = False) -> bool:
    """One shot in the film's common format (size, frame rate, stereo 48 kHz), from `start_frame` on (an extended
    shot keeps only its new footage). A shot without sound gets silence, so every shot joins the same way.
    `film_look`: the realistic finish single clips get (video.FILM_LOOK: gentle grade and fine grain)."""
    info = await _probe(src)
    w, h = size.split("x")
    vf = f"trim=start_frame={start_frame},setpts=PTS-STARTPTS,fps={fps},scale={w}:{h}:flags=lanczos,setsar=1"
    if film_look:
        vf += f",{FILM_LOOK}"
    if info["has_audio"]:
        args = ["-i", str(src), "-filter_complex",
                f"[0:v]{vf}[v];[0:a]atrim=start={start_frame / fps:.4f},asetpts=PTS-STARTPTS,aresample=48000[a]",
                "-map", "[v]", "-map", "[a]"]
    else:
        args = ["-i", str(src), "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-filter_complex", f"[0:v]{vf}[v]",
                "-map", "[v]", "-map", "1:a", "-shortest"]
    return await _run(FFMPEG, "-y", "-loglevel", "error", *args, *_ENC, str(dst))


async def last_frame(src: Path, dst: Path) -> bool:
    return await _run(FFMPEG, "-y", "-loglevel", "error", "-sseof", "-0.1", "-i", str(src), "-frames:v", "1", "-q:v", "2", str(dst))


async def stitch(shots: List[Dict[str, Any]], work: Path, out_path: Path, score_path: Optional[Path]) -> bool:
    """shots: [{"file": normalized Path, "scene": n}] in order. Shots of a scene are joined frame-exact; scenes
    dissolve into each other; the score goes under everything."""
    scenes: List[List[Path]] = []
    last_scene = None
    for s in shots:
        if s["scene"] != last_scene:
            scenes.append([])
            last_scene = s["scene"]
        scenes[-1].append(s["file"])

    scene_files: List[Path] = []
    for i, files in enumerate(scenes):
        dst = work / f"scene_{i:02d}.mp4"
        if len(files) == 1:
            shutil.copyfile(files[0], dst)
        else:
            inputs = [a for f in files for a in ("-i", str(f))]
            chain = "".join(f"[{k}:v][{k}:a]" for k in range(len(files))) + f"concat=n={len(files)}:v=1:a=1[v][a]"
            if not await _run(FFMPEG, "-y", "-loglevel", "error", *inputs, "-filter_complex", chain,
                              "-map", "[v]", "-map", "[a]", *_ENC, str(dst)):
                return False
        scene_files.append(dst)

    joined = work / "joined.mp4"
    if len(scene_files) == 1:
        shutil.copyfile(scene_files[0], joined)
    else:
        durations = [(await _probe(f))["duration"] for f in scene_files]
        d = SCENE_DISSOLVE_SEC
        inputs = [a for f in scene_files for a in ("-i", str(f))]
        parts, v_prev, a_prev, offset = [], "[0:v]", "[0:a]", 0.0
        for k in range(1, len(scene_files)):
            offset += durations[k - 1] - d
            v_out, a_out = f"[v{k}]", f"[a{k}]"
            parts.append(f"{v_prev}[{k}:v]xfade=transition=fade:duration={d}:offset={offset:.3f}{v_out}")
            parts.append(f"{a_prev}[{k}:a]acrossfade=d={d}:c1=tri:c2=tri{a_out}")
            v_prev, a_prev = v_out, a_out
        if not await _run(FFMPEG, "-y", "-loglevel", "error", *inputs, "-filter_complex", ";".join(parts),
                          "-map", v_prev, "-map", a_prev, *_ENC, str(joined), timeout=3600):
            return False

    total = (await _probe(joined))["duration"]
    if score_path and score_path.exists():
        fade_at = max(0.0, total - 4)
        mix = (f"[1:a]volume={SCORE_VOLUME},afade=t=in:d=2,afade=t=out:st={fade_at:.2f}:d=4,apad[s];"
               f"[0:a][s]amix=inputs=2:duration=first:normalize=0[a]")
        ok = await _run(FFMPEG, "-y", "-loglevel", "error", "-i", str(joined), "-i", str(score_path), "-filter_complex", mix,
                        "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
                        str(out_path))
        if ok:
            return True
    return await _run(FFMPEG, "-y", "-loglevel", "error", "-i", str(joined), "-c", "copy", "-movflags", "+faststart", str(out_path))


def movie_units(plan_or_seconds: Any, resolution: str, fps: int) -> float:
    """Job size in video units (see jobs.video_units), a little extra for stitching and the score."""
    from .jobs import video_units

    if isinstance(plan_or_seconds, dict):
        lengths = [s["duration_sec"] for s in flat_shots(plan_or_seconds)]
    else:
        n = max(1, round(plan_or_seconds / 7))
        lengths = [plan_or_seconds / n] * n
    return sum(video_units(d, resolution, fps) for d in lengths) * 1.06


def fmt_duration(sec: float) -> str:
    sec = int(round(sec))
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    if h:
        return f"{h} h {m} min"
    if m:
        return f"{m} min {s} s" if s else f"{m} min"
    return f"{s} s"


# ------------------------------------------------------------------ the whole job
async def run_movie(orch: Any, req: Dict[str, Any]) -> Dict[str, Any]:
    """Plans, renders and stitches a movie as one background job. `req` carries the chat context from
    Orchestrator.process_prompt (see the call there)."""
    from .database import add_message, register_video
    from .jobs import job_tracker
    from .orchestrator import HEAVY_JOB_ACCEPTED, MAX_PENDING_HEAVY_PER_PERSON, _ordinal, _rough_minutes
    from . import legion
    from .runtime_manager import runtime_manager

    models_cfg, mem_cfg = req["models_cfg"], req["mem_cfg"]
    main_cfg, spec_cfg = models_cfg["main"], models_cfg["video"]
    chat_id, profile_id, honorific = req["chat_id"], req["profile_id"], req["honorific"]
    record_step = req["record_step"]
    total_sec = req["length_sec"]
    resolution = spec_cfg.get("movie_resolution") or spec_cfg.get("resolution", "704x448")
    fps = int(spec_cfg.get("frame_rate", 24))
    base_meta = {"handled_by": "movie", "target_slot": "video", "model_id": spec_cfg.get("model_id", ""),
                 "profile_id": profile_id, "profile_name": req["profile_name"], "honorific": honorific,
                 "swap_timeline": req["swap_timeline"]}

    if not req["viewer_is_host"] and job_tracker.active_for_profile(profile_id) >= MAX_PENDING_HEAVY_PER_PERSON:
        return add_message("assistant", f"{honorific}, you already have {MAX_PENDING_HEAVY_PER_PERSON} big tasks waiting or in "
                           "progress. Ask again once one of them has finished.",
                           {**base_meta, "handled_by": "queue_limit"}, chat_id=chat_id)

    lock = runtime_manager.heavy_lock
    queued = lock.locked()
    job_id = job_tracker.start("movie", chat_id, profile_id, req["profile_name"], queued=queued)
    job_tracker.update(job_id, units=movie_units(total_sec, resolution, fps))
    accepted_cb = HEAVY_JOB_ACCEPTED.get()
    if accepted_cb:
        info = job_tracker.queue_ahead(job_id) if queued else {}
        ahead = max(0, (info.get("position") or 1) - 1)
        notice = (f"A task is already in progress, so your movie is {_ordinal(ahead + 1)} in line. It starts in "
                  f"{_rough_minutes(info.get('starts_in_sec'))}." if queued else "")
        try:
            accepted_cb({"job_id": job_id, "kind": "movie", "queued": queued, "queue_position": info.get("position"),
                         "starts_in_sec": info.get("starts_in_sec"), "notice": notice})
        except Exception:
            pass

    work = WORK_DIR / job_id
    work.mkdir(parents=True, exist_ok=True)
    started = time.time()
    done: List[Dict[str, Any]] = []  # {"file": the shot's footage in the film's format, "scene": n}
    plan: Dict[str, Any] = {}
    error = ""
    heavy = False
    main_out = False  # the main model is out of memory and must come back at the end
    score_task: Optional[asyncio.Task] = None  # the score, composed on the Legion while the Mac renders the shots
    ok = False
    try:
        # 1. Plan with the main model
        await lock.acquire()
        try:
            job_tracker.update(job_id, working=True, stage="Writing the screenplay")
            history = "\n".join(f"{m.get('role', 'user').upper()}: {(m.get('content') or '')[:200]}" for m in req["prior_messages"][-4:])
            plan = await plan_movie(req["prompt"], total_sec, main_cfg, history, wants_score(req["prompt"]))
            shots = flat_shots(plan)
            job_tracker.update(job_id, title=plan["title"], units=movie_units(plan, resolution, fps), main_phase=True)
            await record_step("MOVIE_PLANNED", f"{plan['title']}: {len(plan['scenes'])} scenes, {len(shots)} shots, {total_sec}s")
            # 2. Render: the main model leaves memory for the whole film (chat goes to the standby model meanwhile)
            runtime_manager.begin_heavy("a movie")
            heavy = True
            main_out = bool(mem_cfg.get("unload_main_on_handoff", True))
        finally:
            lock.release()

        if plan.get("score") and "music" in models_cfg and await legion.ready_for("music", private=req["is_ephemeral"]):
            score_task = asyncio.create_task(runtime_manager.generate_music(
                models_cfg["music"], caption=plan["score"] + ", instrumental, film score", lyrics="[Instrumental]",
                duration_sec=int(min(300, total_sec + 2)), remote=True))
            await record_step("MOVIE_SCORE", f"The {legion.device_name()} is composing the score while the shots render")

        # Each shot holds the Mac only while it renders. Preparing it for stitching (ffmpeg on the brain's CPU) runs
        # after the Mac is released, alongside the next shot's render; a shot that continues the previous one waits
        # for that one to be prepared, since it's rendered from it.
        prepping: List[asyncio.Task] = []

        async def _prep(raw: Path, norm: Path, start_frame: int, film_look: bool) -> bool:
            good = await normalize(raw, norm, fps, resolution, start_frame=start_frame, film_look=film_look)
            raw.unlink(missing_ok=True)
            return good

        async def _ready(entry: Dict[str, Any]) -> bool:
            task = entry.pop("task", None)
            if task is not None:
                entry["ok"] = await task
            return entry.get("ok", True)

        for i, shot in enumerate(shots):
            if stop_requested(job_id):
                break
            prev = done[-1] if done and shot["continues"] and done[-1]["scene"] == shot["scene"] else None
            if prev and not await _ready(prev):
                error = "a shot couldn't be prepared for stitching"
                break
            await lock.acquire()  # waits behind anyone who queued an image or song meanwhile
            try:
                if stop_requested(job_id):
                    break
                if main_out:
                    # Unloading is a no-op when it's already out; it matters when a job that ran between two shots
                    # brought it back
                    await runtime_manager.unload_model("main", main_cfg)
                label = f"Shot {i + 1} of {len(shots)}"
                job_tracker.update(job_id, stage=label)

                def on_preview(url: str, info: Dict[str, Any], label: str = label) -> None:
                    step = f" · step {info['overall']} of {info['total']}" if info.get("total") else ""
                    job_tracker.update(job_id, preview_url=url, stage=label + step)

                raw = work / f"shot_{i:03d}_raw.mp4"
                res: Dict[str, Any] = {}
                for attempt in range(2):
                    _rendering.add(job_id)
                    try:
                        res = await runtime_manager.generate_video(
                            slot_cfg={**spec_cfg, "resolution": resolution}, prompt=shot_prompt(plan, shot),
                            duration_sec=shot["duration_sec"],
                            on_preview=on_preview, output_path=raw, make_poster=False,
                            source_video=prev["file"] if prev and attempt == 0 else None,
                        )
                    finally:
                        _rendering.discard(job_id)
                    if res.get("ok") or stop_requested(job_id):
                        break
                    prev = None  # an extend that failed is retried as a fresh shot
            finally:
                lock.release()
            if stop_requested(job_id):
                break
            if not res.get("ok"):
                error = res.get("error") or "a shot failed to render"
                break
            start = 0
            if prev:  # the extend output repeats the previous shot: keep only the new footage
                start = (await _probe(prev["file"]))["frames"]
            norm = work / f"shot_{i:03d}.mp4"
            task = asyncio.create_task(_prep(raw, norm, start, realism(shot_prompt(plan, shot))))
            prepping.append(task)
            done.append({"file": norm, "scene": shot["scene"], "task": task})

        # Every rendered shot finished preparing (a shot whose preparation failed ends the film there)
        for n, entry in enumerate(done):
            if not await _ready(entry):
                error = error or "a shot couldn't be prepared for stitching"
                del done[n:]
                break
        for t in prepping:
            if not t.done():
                t.cancel()

        stopped = stop_requested(job_id)
        if not done:
            msg = ("Stopped before the first shot was finished, so there's nothing to show yet." if stopped
                   else f"I couldn't render the first shot: {error}")
            return add_message("assistant", f"{honorific}, {msg}", {**base_meta, "error": error or "stopped"}, chat_id=chat_id)

        # 3. Score (only for a film that ran to the end). The Mac is needed again only if it has to compose the score
        # itself; then it gets its main model back and is free while the brain stitches the film.
        score_path = None
        film_sec = sum([(await _probe(d["file"]))["duration"] for d in done])
        sres: Dict[str, Any] = {}
        want_score = bool(plan.get("score") and not stopped and not error and "music" in models_cfg)
        if want_score and score_task is not None:
            job_tracker.update(job_id, stage=f"Waiting for the score from the {legion.device_name()}")
            try:
                sres = await score_task
            except Exception as exc:
                sres = {"ok": False, "error": str(exc)}
            score_task = None
        await lock.acquire()
        try:
            if want_score and not sres.get("ok"):  # no Legion, or it couldn't: compose it on the Mac now
                job_tracker.update(job_id, stage="Composing the score")
                sres = await runtime_manager.generate_music(models_cfg["music"], caption=plan["score"] + ", instrumental, film score",
                                                            lyrics="[Instrumental]", duration_sec=int(min(300, film_sec + 2)))
            if main_out and mem_cfg.get("reload_main_after_handoff", True):
                job_tracker.update(job_id, stage="Stitching the film")
                if heavy:
                    runtime_manager.end_heavy()
                    heavy = False
                await runtime_manager.preload_model("main", main_cfg)
                main_out = False
        finally:
            lock.release()
        if heavy:
            runtime_manager.end_heavy()
            heavy = False
        if sres.get("ok") and sres.get("filename"):
            src = GENERATED_VIDEO_DIR.parent / "generated_audio" / sres["filename"]
            if src.exists():
                score_path = work / ("score" + src.suffix)
                shutil.move(str(src), score_path)

        # 4. Stitch on the brain (the Mac is already free for the next job)
        job_tracker.update(job_id, stage="Stitching the film")
        stem = f"pixelbro_vid_{int(time.time() * 1000)}_{job_id}"
        out_path = GENERATED_VIDEO_DIR / f"{stem}.mp4"
        if not await stitch(done, work, out_path, score_path):
            error = error or "stitching the shots together failed"
            return add_message("assistant", f"{honorific}, every shot rendered but {error}.", {**base_meta, "error": error}, chat_id=chat_id)
        out_path.chmod(0o644)
        final_sec = (await _probe(out_path))["duration"]
        poster = GENERATED_VIDEO_DIR / f"{stem}.jpg"
        await _run(FFMPEG, "-y", "-loglevel", "error", "-ss", f"{min(final_sec / 3, 20):.2f}", "-i", str(out_path),
                   "-frames:v", "1", "-q:v", "4", str(poster), timeout=120)

        register_video(out_path.name, chat_id=chat_id, profile_id=profile_id, title=plan["title"],
                       prompt=plan.get("logline") or req["prompt"], duration_sec=round(final_sec, 1),
                       model_id=spec_cfg.get("model_id", ""), is_ephemeral=req["is_ephemeral"])
        n_total = len(flat_shots(plan))
        took = fmt_duration(time.time() - started)
        if stopped:
            lead = f"{honorific}, I stopped as asked and stitched the {len(done)} of {n_total} shots that were done"
        elif error:
            lead = f"{honorific}, shot {len(done) + 1} failed ({error}), so here are the first {len(done)} of {n_total} shots"
        else:
            lead = f"{honorific}, here's **{plan['title']}**"
        content = (f"{lead}: a {fmt_duration(final_sec)} film in {len(plan['scenes'])} scenes and {len(done)} shots"
                   f"{', with an original score' if score_path else ''}, rendered on your M1 Pro in {took}."
                   + (f"\n\n_{plan['logline']}_" if plan.get("logline") and not stopped else ""))
        ok = not error and not stopped
        await record_step("MOVIE_COMPLETE", f"{plan['title']}: {len(done)} shots, {fmt_duration(final_sec)} in {took}")
        if not req["is_ephemeral"] and mem_cfg.get("reload_main_after_handoff", True):
            orch._schedule_warmup(chat_id, delay=1.0)
        return add_message("assistant", content, {
            **base_meta, "elapsed_sec": round(time.time() - started, 1),
            "video_url": f"/static/generated_video/{out_path.name}",
            "poster_url": f"/static/generated_video/{poster.name}" if poster.exists() else "",
            "video_title": plan["title"], "video_prompt": plan.get("logline") or req["prompt"],
            "video_duration": round(final_sec, 1), "movie_shots": len(done), "movie_stopped": stopped,
        }, chat_id=chat_id)
    except Exception as exc:  # never leave the GPU marked busy or the job spinning
        error = str(exc)[:300]
        await record_step("MOVIE_FAILED", error, status="error")
        return add_message("assistant", f"{honorific}, the movie hit a problem and stopped: {error}", {**base_meta, "error": error},
                           chat_id=chat_id)
    finally:
        if score_task is not None:  # stopped or failed: the Legion's score isn't needed
            if not score_task.done():
                score_task.cancel()
            elif not score_task.cancelled() and not score_task.exception():
                leftover = (score_task.result() or {}).get("filename")
                if leftover:
                    (GENERATED_VIDEO_DIR.parent / "generated_audio" / leftover).unlink(missing_ok=True)
        if heavy:
            runtime_manager.end_heavy()
        if main_out and mem_cfg.get("reload_main_after_handoff", True):
            try:
                async with lock:
                    await runtime_manager.preload_model("main", main_cfg)
            except Exception:
                pass
        _stop_requests.discard(job_id)
        _rendering.discard(job_id)
        job_tracker.finish(job_id, ok=ok)
        shutil.rmtree(work, ignore_errors=True)
