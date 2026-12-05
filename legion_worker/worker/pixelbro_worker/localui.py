"""The worker's own dashboard, for the person at this PC: http://127.0.0.1:6970 (Start menu > PixelBro Worker).

Live GPU / CPU / memory stats, what it's doing, a history of jobs, and Pause / Resume / Stop. It listens on this PC
only (127.0.0.1, plain HTTP, never reachable from the network). Requests must name this address as their Host
(so a web page can't reach it through a rebound domain name) and the buttons need a header only this page sends
(so another site open in the browser can't press them).
"""

import time
from pathlib import Path
from typing import Any, Dict

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse

from . import config, history

ui_app = FastAPI(title="PixelBro Worker dashboard", docs_url=None, redoc_url=None, openapi_url=None)
PAGE = Path(__file__).with_name("dashboard.html")


def _check(request: Request, action: bool = False) -> None:
    port = config.load().get("ui_port", 6970)
    host = (request.headers.get("host") or "").lower()
    if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
        raise HTTPException(status_code=403, detail="Open the dashboard at http://127.0.0.1:%s" % port)
    if action and request.headers.get("x-pixelbro-ui") != "1":
        raise HTTPException(status_code=403, detail="Use the dashboard's buttons.")


@ui_app.get("/", response_class=HTMLResponse)
async def page(request: Request) -> HTMLResponse:
    _check(request)
    return HTMLResponse(PAGE.read_text(encoding="utf-8"), headers={
        "Cache-Control": "no-store",
        "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                                   "img-src 'self' data:; frame-ancestors 'none'",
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


@ui_app.post("/api/pause")
async def pause(request: Request) -> Dict[str, Any]:
    _check(request, action=True)
    from .server import apply_pause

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
    """A clean shutdown: the running job is abandoned, the music engine stopped, and nothing restarts the worker
    until it's started again (Start menu > Start PixelBro Worker, or `pixelbro-worker start`)."""
    _check(request, action=True)
    config.STOP_FLAG.write_text("stopped from the dashboard", encoding="utf-8")
    return {"ok": True}
