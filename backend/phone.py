"""iPhones running the PixelBro app as helpers for the Mac.

While the app is open (iOS stops it in the background), it tells the server over its WebSocket that it can take
jobs: {"action": "phone_worker", "enabled": true, "caps": ["chat", "ocr"], "model": "..."}. The Mac then pushes
`phone_job` events to it; the phone fetches any input (a picture) from /api/v1/phone/jobs/{id}/input and posts the
result to /api/v1/phone/jobs/{id}/result. Both are tied to the device the job was given to.

Only key-bound devices (the native app always is) can be helpers, and a phone only ever gets work belonging to the
profile it's signed in as: its owner's own pictures and chats, never anyone else's.
"""

import asyncio
import secrets
import time
from typing import Any, Dict, List, Optional

CAPS = ("chat", "ocr", "image")
MAX_IMAGE_B64 = 16 * 1024 * 1024
JOB_TTL_SEC = 300
MAX_INPUT_BYTES = 25 * 1024 * 1024


class PhoneError(Exception):
    pass


_workers: Dict[int, Dict[str, Any]] = {}  # id(websocket) -> {ws, device_id, profile_id, name, caps, model, since, busy}
_jobs: Dict[str, Dict[str, Any]] = {}


def register(ws: Any, ctx: Dict[str, Any], msg: Dict[str, Any]) -> bool:
    """The `phone_worker` WebSocket action. Returns whether this socket is now a helper."""
    if not msg.get("enabled"):
        _workers.pop(id(ws), None)
        return False
    if not (ctx.get("authenticated") and ctx.get("device_id") and ctx.get("key_bound")):
        return False
    caps = [c for c in (msg.get("caps") or []) if c in CAPS]
    if not caps:
        return False
    _workers[id(ws)] = {
        "ws": ws, "device_id": ctx["device_id"], "profile_id": ctx.get("profile_id") or "",
        "name": str(ctx.get("device_name") or "iPhone")[:60], "caps": caps,
        "model": str(msg.get("model") or "")[:60], "since": time.time(), "busy": 0,
        # The picture model downloaded on the phone (if any), e.g. "sd21-base"
        "image_model": str(msg.get("image_model") or "")[:60],
    }
    return True


def unregister(ws: Any) -> None:
    _workers.pop(id(ws), None)


def status() -> List[Dict[str, Any]]:
    return [{k: w.get(k) for k in ("device_id", "name", "caps", "model", "image_model", "since", "busy")} for w in _workers.values()]


def idle(cap: str, profile_id: Optional[str] = None) -> bool:
    """Is a phone that can do `cap` free right now (and, with `profile_id`, signed in as that person)?"""
    return any(cap in w["caps"] and not w["busy"] and (profile_id is None or w["profile_id"] == profile_id)
               for w in _workers.values())


def available(cap: str, profile_id: str) -> bool:
    return any(cap in w["caps"] and w["profile_id"] == profile_id for w in _workers.values())


async def run(cap: str, profile_id: str, payload: Dict[str, Any], input_bytes: bytes = b"",
              input_type: str = "", timeout: float = 90.0) -> Dict[str, Any]:
    """Gives a job to one of this profile's phones and waits for the answer: {"ok": bool, "text"|"error"}."""
    candidates = [w for w in _workers.values() if cap in w["caps"] and w["profile_id"] == profile_id]
    if not candidates:
        raise PhoneError("No phone is helping right now.")
    return await _send(min(candidates, key=lambda x: x["busy"]), cap, payload, input_bytes, input_type, timeout)


async def run_on(device_id: str, cap: str, payload: Dict[str, Any], timeout: float = 90.0) -> Dict[str, Any]:
    """The same, on one particular phone (model checks)."""
    w = next((w for w in _workers.values() if w["device_id"] == device_id and cap in w["caps"]), None)
    if not w:
        raise PhoneError("That phone isn't open and helping right now.")
    return await _send(w, cap, payload, b"", "", timeout)


async def _send(w: Dict[str, Any], cap: str, payload: Dict[str, Any], input_bytes: bytes, input_type: str,
                timeout: float) -> Dict[str, Any]:
    job_id = secrets.token_urlsafe(16)
    fut: asyncio.Future = asyncio.get_running_loop().create_future()
    _jobs[job_id] = {"device_id": w["device_id"], "future": fut, "input": input_bytes[:MAX_INPUT_BYTES],
                     "input_type": input_type or "application/octet-stream", "expires": time.time() + JOB_TTL_SEC}
    w["busy"] += 1
    try:
        import json

        await w["ws"].send_text(json.dumps({"type": "phone_job", "data": {
            "job_id": job_id, "kind": cap, "has_input": bool(input_bytes), **payload}}))
        return await asyncio.wait_for(fut, timeout=timeout)
    except asyncio.TimeoutError:
        raise PhoneError("The phone didn't answer in time.")
    except Exception as exc:
        if isinstance(exc, PhoneError):
            raise
        raise PhoneError(f"Couldn't reach the phone: {exc}")
    finally:
        w["busy"] = max(0, w["busy"] - 1)
        _jobs.pop(job_id, None)


def job_input(job_id: str, device_id: str) -> Optional[Dict[str, Any]]:
    job = _jobs.get(job_id)
    if not job or job["device_id"] != device_id or job["expires"] < time.time():
        return None
    return {"data": job["input"], "type": job["input_type"]}


def deliver(job_id: str, device_id: str, result: Dict[str, Any]) -> bool:
    job = _jobs.get(job_id)
    if not job or job["device_id"] != device_id or job["future"].done():
        return False
    ok = bool(result.get("ok"))
    out = {"ok": ok, "text": str(result.get("text") or "")[:20000] if ok else "",
           "error": "" if ok else str(result.get("error") or "failed")[:300]}
    if ok and result.get("image"):
        out["image"] = str(result["image"])[:MAX_IMAGE_B64]  # base64 PNG from an image job
    for k in ("model", "elapsed_sec"):
        if result.get(k) is not None:
            out[k] = result[k]
    job["future"].set_result(out)
    return True


async def draw(profile_id: str, prompt: str, negative_prompt: str = "", width: int = 512, height: int = 512,
               steps: int = 20, timeout: float = 600.0) -> Dict[str, Any]:
    """A picture drawn on one of this person's phones (its own Core ML picture model). Same result shape as the
    other image engines: the PNG lands in static/generated/."""
    import base64
    import os

    from .database import GENERATED_DIR

    w = min((w for w in _workers.values() if "image" in w["caps"] and w["profile_id"] == profile_id),
            key=lambda x: x["busy"], default=None)
    if not w:
        return {"ok": False, "error": "No phone with a picture model is helping right now."}
    t0 = time.time()
    try:
        from . import content_guard

        # Adult prompts prefer the phone's Realistic Vision build (the base SD models were trained to avoid nudity)
        prefer = "rv51" if content_guard.is_sexual(prompt) else ""
        res = await _send(w, "image", {"prompt": prompt[:1500], "negative_prompt": negative_prompt[:600],
                                       "width": int(width), "height": int(height), "steps": int(steps),
                                       "prefer_model": prefer}, b"", "", timeout)
    except PhoneError as exc:
        return {"ok": False, "error": str(exc)}
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error") or "The phone couldn't draw it."}
    try:
        data = base64.b64decode(res.get("image") or "", validate=True)
    except ValueError:
        data = b""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return {"ok": False, "error": "The phone sent back something that isn't a PNG image."}
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    name = f"pixelbro_gen_{int(time.time() * 1000)}_{secrets.token_urlsafe(9).replace('-', 'x').replace('_', 'y')}.png"
    out = GENERATED_DIR / name
    out.write_bytes(data)
    os.chmod(out, 0o644)
    return {"ok": True, "engine": "phone", "device": w["name"], "image_url": f"/static/generated/{name}",
            "model_id": res.get("model") or w.get("image_model") or "", "elapsed_sec": round(time.time() - t0, 1),
            "output_path": str(out)}


def name_for(cap: str, profile_id: str) -> str:
    w = next((w for w in _workers.values() if cap in w["caps"] and w["profile_id"] == profile_id), None)
    return w["name"] if w else "iPhone"
