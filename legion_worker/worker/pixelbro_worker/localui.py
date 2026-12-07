"""The Legion Vision Module & GPU Helper dashboard: http://127.0.0.1:6970.

Serves the Jarvis-inspired Vision HUD (live camera feed, screen view, hands-free voice core,
and transcript log) alongside the GPU Helper monitor (GPU/CPU/VRAM rings, cluster load,
engines, and job history). Listens on 127.0.0.1 only (never reachable from the network);
requests must address localhost/127.0.0.1 and mutating actions require `X-PixelBro-UI: 1`.
"""

import time
from pathlib import Path
from typing import Any, Dict

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse

from . import config, history
from .vision import vision_manager

ui_app = FastAPI(title="Legion Vision Module", docs_url=None, redoc_url=None, openapi_url=None)
PAGE = Path(__file__).with_name("dashboard.html")


def _check(request: Request, action: bool = False) -> None:
    port = config.load().get("ui_port", 6970)
    host = (request.headers.get("host") or "").lower()
    allowed_hosts = (f"127.0.0.1:{port}", f"localhost:{port}")
    if host not in allowed_hosts:
        raise HTTPException(status_code=403, detail="Open the dashboard at http://127.0.0.1:%s" % port)
    origin = (request.headers.get("origin") or "").strip().lower()
    if origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
        raise HTTPException(status_code=403, detail="Cross-origin request blocked.")
    if action and request.headers.get("x-pixelbro-ui") != "1":
        raise HTTPException(status_code=403, detail="Use the dashboard's buttons.")


async def _json_body(request: Request) -> Dict[str, Any]:
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body.")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Expected a JSON object.")
    return data


@ui_app.get("/", response_class=HTMLResponse)
async def page(request: Request) -> HTMLResponse:
    _check(request)
    return HTMLResponse(PAGE.read_text(encoding="utf-8"), headers={
        "Cache-Control": "no-store",
        "Content-Security-Policy": (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' blob: mediastream:; connect-src 'self'; "
            "frame-ancestors 'none'"
        ),
        "X-Frame-Options": "DENY",
    })


@ui_app.get("/api/state")
async def state(request: Request) -> Dict[str, Any]:
    _check(request)
    from .server import collect_health, host_stats, last_contact

    cfg = config.load()
    now = time.time()
    contacts = sorted(((ip, now - t) for ip, t in last_contact.items() if ip not in ("127.0.0.1", "::1")), key=lambda x: x[1])
    return {
        "health": await collect_health(),
        "port": cfg["port"],
        "history": history.recent(80),
        "totals": history.totals(),
        "contact": {"address": contacts[0][0], "ago_sec": round(contacts[0][1])} if contacts else None,
        "machines": [{**m, "age_sec": round(now - host_stats["at"])} for m in (host_stats["data"] or {}).get("machines", [])],
        "now": now,
    }


@ui_app.get("/api/status")
async def status_alias(request: Request) -> Dict[str, Any]:
    """Lightweight status endpoint (also used by PixelBroVoice GPU guard)."""
    _check(request)
    from .server import collect_health

    h = await collect_health()
    return {"paused": bool(h.get("paused")), "busy": bool(h.get("busy")), "active_job": h.get("busy")}


# ------------------------------------------------------------------ Legion Vision Module API
@ui_app.get("/api/vision/status")
async def vision_status(request: Request) -> Dict[str, Any]:
    _check(request)
    return vision_manager.status()


@ui_app.get("/api/vision/events")
async def vision_events(request: Request) -> StreamingResponse:
    _check(request)
    return StreamingResponse(
        vision_manager.subscribe(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@ui_app.post("/api/vision/frame")
async def vision_frame(request: Request) -> Dict[str, Any]:
    _check(request, action=True)
    body = await _json_body(request)
    kind = str(body.get("kind") or "camera")
    active = bool(body.get("active", True))
    data = str(body.get("data") or "")
    if len(data) > 3_000_000:
        raise HTTPException(status_code=413, detail="Snapshot too large.")
    return vision_manager.update_frame(kind, data, active)


@ui_app.post("/api/vision/handsfree")
async def vision_handsfree(request: Request) -> Dict[str, Any]:
    _check(request, action=True)
    body = await _json_body(request)
    enabled = bool(body.get("enabled"))
    ok = vision_manager.send({"cmd": "start_handsfree" if enabled else "stop_handsfree"})
    if not ok:
        raise HTTPException(status_code=503, detail=vision_manager.status().get("error") or "Voice runtime unavailable.")
    return {"ok": True, "handsfree": enabled}


@ui_app.post("/api/vision/wake")
async def vision_wake(request: Request) -> Dict[str, Any]:
    _check(request, action=True)
    body = await _json_body(request)
    enabled = bool(body.get("enabled", True))
    ok = vision_manager.send({"cmd": "set_wake", "enabled": enabled})
    if not ok:
        raise HTTPException(status_code=503, detail=vision_manager.status().get("error") or "Voice runtime unavailable.")
    return {"ok": True, "wake_armed": enabled}


@ui_app.post("/api/vision/barge-in")
async def vision_barge_in(request: Request) -> Dict[str, Any]:
    _check(request, action=True)
    body = await _json_body(request)
    enabled = bool(body.get("enabled", False))
    ok = vision_manager.send({"cmd": "set_barge_in", "enabled": enabled})
    if not ok:
        raise HTTPException(status_code=503, detail=vision_manager.status().get("error") or "Voice runtime unavailable.")
    return {"ok": True, "barge_in": enabled}


@ui_app.post("/api/vision/restart")
async def vision_restart(request: Request) -> Dict[str, Any]:
    _check(request, action=True)
    ok = vision_manager.restart()
    if not ok:
        raise HTTPException(status_code=503, detail=vision_manager.status().get("error") or "Voice runtime unavailable.")
    return {"ok": True}


@ui_app.post("/api/vision/listen")
async def vision_listen(request: Request) -> Dict[str, Any]:
    _check(request, action=True)
    ok = vision_manager.send({"cmd": "listen_once"})
    if not ok:
        raise HTTPException(status_code=503, detail=vision_manager.status().get("error") or "Voice runtime unavailable.")
    return {"ok": True}


@ui_app.post("/api/vision/stop-speaking")
async def vision_stop_speaking(request: Request) -> Dict[str, Any]:
    _check(request, action=True)
    vision_manager.send({"cmd": "stop_speaking"})
    return {"ok": True}


@ui_app.post("/api/vision/turn")
async def vision_turn(request: Request) -> Dict[str, Any]:
    _check(request, action=True)
    body = await _json_body(request)
    text = str(body.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Text cannot be empty.")
    ok = vision_manager.send({
        "cmd": "text_turn",
        "text": text,
        "speak": bool(body.get("speak", True)),
        "attach": body.get("attach"),
    })
    if not ok:
        raise HTTPException(status_code=503, detail=vision_manager.status().get("error") or "Voice runtime unavailable.")
    return {"ok": True}


@ui_app.post("/api/vision/settings")
async def vision_settings(request: Request) -> Dict[str, Any]:
    _check(request, action=True)
    body = await _json_body(request)
    ok = vision_manager.send({
        "cmd": "settings",
        "voice": body.get("voice"),
        "speed": body.get("speed"),
        "vision_mode": body.get("vision_mode"),
        "context_ref": body.get("context_ref"),
    })
    if not ok:
        raise HTTPException(status_code=503, detail=vision_manager.status().get("error") or "Voice runtime unavailable.")
    return {"ok": True}


@ui_app.post("/api/vision/pair")
async def vision_pair(request: Request) -> Dict[str, Any]:
    _check(request, action=True)
    body = await _json_body(request)
    code = str(body.get("code") or "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="Verification code required.")
    ok = vision_manager.send({"cmd": "pair", "code": code, "server_url": body.get("server_url")})
    if not ok:
        raise HTTPException(status_code=503, detail=vision_manager.status().get("error") or "Voice runtime unavailable.")
    return {"ok": True}


@ui_app.post("/api/vision/log/clear")
async def vision_log_clear(request: Request) -> Dict[str, Any]:
    _check(request, action=True)
    vision_manager.clear_log()
    return {"ok": True}


@ui_app.post("/api/pause")
async def pause(request: Request) -> Dict[str, Any]:
    _check(request, action=True)
    from .server import apply_pause

    vision_manager.release_gpu()  # free Faster-Whisper VRAM immediately for gaming
    await apply_pause(True)
    return {"ok": True}


@ui_app.post("/api/resume")
async def resume(request: Request) -> Dict[str, Any]:
    _check(request, action=True)
    from .server import apply_pause

    await apply_pause(False)
    return {"ok": True}


@ui_app.post("/api/history/clear")
async def clear_history(request: Request) -> Dict[str, Any]:
    _check(request, action=True)
    history.clear()
    return {"ok": True}


@ui_app.post("/api/stop")
async def stop(request: Request) -> Dict[str, Any]:
    """A clean shutdown: the running job is abandoned, the music engine and vision agent stopped,
    and nothing restarts the worker until it's started again."""
    _check(request, action=True)
    vision_manager.shutdown()
    config.STOP_FLAG.write_text("stopped from the dashboard", encoding="utf-8")
    return {"ok": True}
