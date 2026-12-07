"""Model checks, per device. Each device that runs models (a Mac node, a GPU helper, an iPhone with the app open) is
checked on the jobs it's set up to do, for real: a chat model answers one line, the picture model draws a small
picture, the song model makes a 10-second song, the video model renders a one-second clip. Results go to the
sanity log with the device's id, and the outputs are deleted.

Checks run one at a time in the background (a video check takes minutes), so a request just queues them; the state
is pushed to admins as `verify_update` events.
"""

import asyncio
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

import httpx

from .database import GENERATED_AUDIO_DIR, add_sanity_log, get_settings, list_sanity_logs

CHAT_SLOTS = ("main", "coding", "reasoning", "standby")
LABELS = {"main": "Chat", "coding": "Coding", "reasoning": "Deep reasoning", "standby": "Backup chat",
          "diffusion": "Pictures", "music": "Songs", "video": "Video"}
IMAGE_PROMPT = "a red apple on a wooden kitchen table, soft window light, photo"
SONG_CAPTION = "warm acoustic guitar instrumental, gentle, 90 bpm"
VIDEO_PROMPT = "Waves roll onto a sandy beach at sunset, static wide shot, natural light, realistic footage."

_queue: List[Dict[str, str]] = []
_running: Optional[Dict[str, Any]] = None
_worker: Optional[asyncio.Task] = None
on_change: Optional[Callable[[], Awaitable[None]]] = None  # set by main: pushes the new state to admins


# ------------------------------------------------------------------ which devices, which checks
def _models() -> Dict[str, Any]:
    return get_settings().get("models") or {}


def _mac_checks(models: Dict[str, Any]) -> List[Dict[str, str]]:
    out = [{"slot": s, "model_id": models[s].get("model_id", "")} for s in CHAT_SLOTS
           if s in models and (models[s].get("provider") or "ollama") == "ollama" and models[s].get("model_id")]
    for s in ("diffusion", "music", "video"):
        if (models.get(s) or {}).get("model_id"):
            out.append({"slot": s, "model_id": models[s]["model_id"]})
    return out


def _worker_checks(cfg: Dict[str, Any], models: Dict[str, Any]) -> List[Dict[str, str]]:
    from . import legion

    roles = cfg.get("roles") or {}
    out = [{"slot": r, "model_id": (cfg.get("models") or {}).get(r, "")} for r in legion.LLM_ROLES if roles.get(r)]
    for s in ("diffusion", "music"):
        if roles.get(s) and (models.get(s) or {}).get("model_id"):
            out.append({"slot": s, "model_id": models[s]["model_id"]})
    return out


def _phone_checks(w: Dict[str, Any]) -> List[Dict[str, str]]:
    out = []
    if "chat" in w["caps"]:
        out.append({"slot": "main", "model_id": w.get("model") or "Apple on-device model"})
    if "image" in w["caps"]:
        out.append({"slot": "diffusion", "model_id": w.get("image_model") or "picture model"})
    return out


async def devices() -> List[Dict[str, Any]]:
    """Every device that runs models, with what it's checked on: [{id, name, kind, online, busy, checks}]."""
    from . import cluster, network, phone

    models = _models()
    out: List[Dict[str, Any]] = []
    if cluster.is_brain():
        for m in network.macs():
            h = await network.health(m)
            out.append({"id": m["id"], "name": m.get("name") or "Mac", "kind": "mac", "online": bool(h),
                        "busy": (h or {}).get("busy") or "", "checks": _mac_checks(models)})
    else:
        from .runtime_manager import runtime_manager

        out.append({"id": "local", "name": "This Mac", "kind": "mac", "online": True,
                    "busy": runtime_manager.heavy_label or "", "checks": _mac_checks(models)})
    for w in network.workers():
        h = await network.health(w)
        out.append({"id": w["id"], "name": w.get("name") or "PC", "kind": "worker", "online": bool(h),
                    "busy": (h or {}).get("busy") or "", "checks": _worker_checks(w, models)})
    for p in phone.status():
        out.append({"id": "phone:" + p["device_id"], "name": p["name"], "kind": "phone", "online": True,
                    "busy": "", "checks": _phone_checks(p)})
    return out


async def state() -> Dict[str, Any]:
    """The checks screen: every device, each check with its latest result, and what's running or queued."""
    devs = await devices()
    logs = list_sanity_logs(limit=400)
    for d in devs:
        for c in d["checks"]:
            c["label"] = LABELS.get(c["slot"], c["slot"])
            last = next((l for l in logs if l.get("device") == d["id"] and l["slot"] == c["slot"]), None)
            c["last"] = ({"status": last["status"], "error": last.get("raw_error") or "", "at": last["created_at"],
                          "model_id": last["model_id"], "note": last.get("ai_explanation") or ""} if last else None)
            c["state"] = ("running" if _running and _running["device"] == d["id"] and _running["slot"] == c["slot"]
                          else "queued" if any(q["device"] == d["id"] and q["slot"] == c["slot"] for q in _queue) else "")
    return {"devices": devs, "running": dict(_running) if _running else None, "queued": len(_queue)}


# ------------------------------------------------------------------ queueing
async def enqueue(device: str = "all", slots: Optional[List[str]] = None) -> Dict[str, Any]:
    """Queues checks: every check on `device` ("all" = every device), or only `slots` there."""
    global _worker
    added = 0
    for d in await devices():
        if device not in ("all", d["id"]):
            continue
        for c in d["checks"]:
            if slots and c["slot"] not in slots:
                continue
            item = {"device": d["id"], "slot": c["slot"]}
            if item not in _queue and not (_running and _running["device"] == d["id"] and _running["slot"] == c["slot"]):
                _queue.append(item)
                added += 1
    if added and (_worker is None or _worker.done()):
        _worker = asyncio.get_running_loop().create_task(_work())
    await _changed()
    return {"ok": True, "queued": added}


def cancel() -> int:
    n = len(_queue)
    _queue.clear()
    return n


async def _changed() -> None:
    if on_change:
        try:
            await on_change()
        except Exception:
            pass


async def _work() -> None:
    global _running
    while _queue:
        item = _queue.pop(0)
        dev = next((d for d in await devices() if d["id"] == item["device"]), None)
        check = next((c for c in (dev or {}).get("checks", []) if c["slot"] == item["slot"]), None)
        if not dev or not check:
            continue
        _running = {**item, "started": time.time(), "name": dev["name"], "label": LABELS.get(item["slot"], item["slot"])}
        await _changed()
        t0 = time.time()
        if not dev["online"]:
            status, error = "SKIP", f"The {dev['name']} is offline."
        elif dev["busy"]:
            status, error = "SKIP", f"The {dev['name']} was busy ({dev['busy']}). Test again when it's free."
        else:
            try:
                error = await _run(dev, check)
            except Exception as exc:  # a check must never take the queue down
                error = f"{type(exc).__name__}: {exc}"
            status = "FAIL" if error else "PASS"
        secs = round(time.time() - t0, 1)
        note = (f"Passed in {secs}s." if status == "PASS" else error)
        add_sanity_log(slot=check["slot"], model_id=check["model_id"], status=status, raw_error="" if status == "PASS" else error,
                       ai_explanation=note, device=dev["id"])
        print(f"[verify] {dev['name']} {check['slot']} ({check['model_id']}): {status} {secs}s {error[:160]}", flush=True)
        _running = None
        await _changed()


# ------------------------------------------------------------------ the checks themselves
def _cfg(dev_id: str) -> Dict[str, Any]:
    from . import network

    cfg = network.get(dev_id)
    if not cfg:
        raise RuntimeError("That device isn't paired any more.")
    return cfg


def _rm(path: Any) -> None:
    try:
        if path:
            Path(path).unlink(missing_ok=True)
    except OSError:
        pass


async def _run(dev: Dict[str, Any], check: Dict[str, str]) -> str:
    """Runs one check; returns "" when it passed, else what went wrong."""
    slot, model_id = check["slot"], check["model_id"]
    models = _models()
    if dev["kind"] == "phone":
        return await _run_phone(dev["id"].split(":", 1)[1], slot)
    if dev["id"] == "local":
        return await _run_local(slot, models)
    cfg = _cfg(dev["id"])
    if slot in CHAT_SLOTS:
        return await _chat(cfg, model_id, keep="30m" if slot == "main" else 0)
    from . import cluster, legion

    if slot == "diffusion":
        sc = {**models["diffusion"], "width": 512, "height": 512, "refine_size": 0, "draft_preview": False}
        res = await legion.generate_image(sc, IMAGE_PROMPT, cfg=cfg)
        _rm(res.get("output_path"))
        return "" if res.get("ok") else str(res.get("error") or "No picture came back.")
    if slot == "music":
        sc = {**models["music"], "thinking": False}
        res = await legion.generate_music(sc, SONG_CAPTION, "[Instrumental]", 10, cfg=cfg)
        if res.get("filename"):
            _rm(GENERATED_AUDIO_DIR / res["filename"])
        return "" if res.get("ok") else str(res.get("error") or "No song came back.")
    if slot == "video":
        sc = {**models["video"], "resolution": "512x320", "audio": False, "draft_preview": False}
        res = await cluster.generate_video(sc, VIDEO_PROMPT, 1, make_poster=False, cfg=cfg)
        _rm(res.get("output_path"))
        return "" if res.get("ok") else str(res.get("error") or "No clip came back.")
    return f"Don't know how to check {slot}."


async def _chat(cfg: Dict[str, Any], model_id: str, keep: Any) -> str:
    from . import legion

    if not model_id:
        return "No model is set for this job on this device."
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=6.0), **legion.client_kwargs(cfg)) as c:
            r = await c.post(cfg["url"] + "/ollama/api/chat", json={
                "model": model_id, "stream": False, "keep_alive": keep,
                "messages": [{"role": "user", "content": "Reply with the single word OK."}],
                "options": {"num_predict": 16, "temperature": 0}})
    except httpx.HTTPError as exc:
        return f"Couldn't reach the device: {legion._friendly(exc)}"
    if r.status_code == 404:
        return f"{model_id} isn't downloaded on this device."
    if r.status_code != 200:
        return f"The model failed to load ({r.status_code}): {r.text[:200]}"
    data = r.json()
    if not ((data.get("message") or {}).get("content") or "").strip() and not data.get("done"):
        return "The model loaded but gave no answer."
    return ""


async def _run_phone(device_id: str, slot: str) -> str:
    from . import phone

    try:
        if slot == "diffusion":
            res = await phone.run_on(device_id, "image", {"prompt": IMAGE_PROMPT, "width": 512, "height": 512, "steps": 12},
                                     timeout=600)
            ok = res.get("ok") and res.get("image")
        else:
            res = await phone.run_on(device_id, "chat", {"system": "Answer in one word.",
                                                         "messages": [{"role": "user", "content": "Reply with OK."}]}, timeout=90)
            ok = res.get("ok") and res.get("text")
    except phone.PhoneError as exc:
        return str(exc)
    return "" if ok else (res.get("error") or "The phone gave no result.")


async def _run_local(slot: str, models: Dict[str, Any]) -> str:
    """Full mode (one Mac, no brain): the same checks against this Mac's own engines."""
    from .runtime_manager import runtime_manager

    if slot in CHAT_SLOTS:
        probe = await runtime_manager.probe_model_slot(slot, models[slot])
        return "" if probe.get("ok") else probe.get("raw_error") or "Failed."
    if slot == "diffusion":
        sc = {**models["diffusion"], "width": 512, "height": 512, "refine_size": 0, "draft_preview": False}
        res = await runtime_manager.generate_image(sc, IMAGE_PROMPT)
        _rm(res.get("output_path"))
        return "" if res.get("ok") else str(res.get("error") or "No picture came back.")
    if slot == "music":
        res = await runtime_manager.generate_music({**models["music"], "thinking": False}, SONG_CAPTION, "[Instrumental]", 10)
        if res.get("filename"):
            _rm(GENERATED_AUDIO_DIR / res["filename"])
        return "" if res.get("ok") else str(res.get("error") or "No song came back.")
    if slot == "video":
        sc = {**models["video"], "resolution": "512x320", "audio": False, "draft_preview": False}
        res = await runtime_manager.generate_video(sc, VIDEO_PROMPT, 1, make_poster=False)
        _rm(res.get("output_path"))
        return "" if res.get("ok") else str(res.get("error") or "No clip came back.")
    return f"Don't know how to check {slot}."
