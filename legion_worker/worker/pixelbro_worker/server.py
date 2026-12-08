"""The worker's HTTPS API (all of it except /pair needs the pairing code):

  POST /pair                 pairing handshake (see security.py)
  POST /v1/client-cert       the paired Mac registers its own certificate; from then on TLS admits only it
  GET  /v1/health            what this PC can do right now
  POST /v1/image             draw an image (or edit the one sent as init_image) -> NDJSON events (queued, started, draft, done | error)
  POST /v1/music             compose a song     -> NDJSON events (queued, started, stage, done | error)
  GET  /v1/results/{id}      fetch a finished image / song once (then it's deleted)
  POST /v1/pause | /resume   stop / start taking jobs (gaming!)
  POST /v1/update            install a signed update from the Mac, then restart (see update.py)
  POST /v1/host              the server's and the Mac's CPU / memory load, for this PC's dashboard
  GET  /v1/logs              the end of the worker's own logs, for diagnosing problems from the Mac
  *    /ollama/api/...       Ollama, for coding, reasoning and chat
"""

import asyncio
import base64
import io
import json
import logging
import re
import secrets
import ssl
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, Tuple

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import __version__, config, history, ollama, tiers, update
from .gpu import gpu, gpu_info, system_info
from .image import controlnet_files, downloaded_models, image_engine
from .music import kill_orphan, music_engine
from .security import AuthGuard, cert_der, pair_proof

log = logging.getLogger("pixelbro_worker")
guard = AuthGuard()
RESULT_TTL_SEC = 15 * 60
MUSIC_KEEP_WARM_SEC = 20 * 60
_results: Dict[str, Tuple[bytes, str, float]] = {}
_pair_hits: Dict[str, list] = {}
MAX_JOB_BODY = 64 * 1024
MAX_EDIT_BODY = 16 * 1024 * 1024  # an image job that carries the picture to edit (base64)
MAX_EDIT_PIXELS = 40_000_000
MAX_UPDATE_BODY = 24 * 1024 * 1024
MAX_PROXY_BODY = 32 * 1024 * 1024
PING_SEC = 10
tls: Dict[str, Any] = {"ctx": None}  # the live listener's SSLContext (set by `serve`)
# Ollama's own library ("llama3.1:8b"); never a model from a user namespace or another registry ("someone/x", "host/x/y")
_LIBRARY_MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}(:[A-Za-z0-9._-]{1,64})?$")


class _GuardedStream(StreamingResponse):
    """A streamed response whose cleanup always runs, even if the client is gone before the first byte (a plain
    generator's `finally` never runs when the generator was never started)."""

    def __init__(self, *args: Any, cleanup: Callable[[], Awaitable[None]], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._cleanup = cleanup

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._cleanup()


def _once(fn: Callable[[], Awaitable[None]]) -> Callable[[], Awaitable[None]]:
    done = {"v": False}

    async def wrapper() -> None:
        if not done["v"]:
            done["v"] = True
            await fn()

    return wrapper


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


last_contact: Dict[str, float] = {}  # address -> last accepted request (the dashboard shows when the Mac last called)


def require_auth(request: Request) -> None:
    ok, why = guard.check(_ip(request), request.headers.get("authorization", ""), config.load().get("token", ""))
    if not ok:
        log.warning("refused a request from %s: %s", _ip(request), why)
        raise HTTPException(status_code=401, detail=why)
    last_contact[_ip(request)] = time.time()


def require_active() -> None:
    if config.load().get("paused"):
        raise HTTPException(status_code=503, detail="The PC is paused and isn't taking jobs right now.")


def _store(data: bytes, media_type: str) -> str:
    _prune()
    rid = secrets.token_urlsafe(18)
    _results[rid] = (data, media_type, time.time())
    return rid


def _prune() -> None:
    now = time.time()
    for rid in [r for r, (_, _, t) in _results.items() if now - t > RESULT_TTL_SEC]:
        _results.pop(rid, None)


async def _reaper() -> None:
    """Lets go of idle engines (the GPU is free for games and other apps) and of results nobody fetched."""
    while True:
        await asyncio.sleep(30)
        try:
            _prune()
            idle = max(1, int(config.load().get("idle_unload_min") or 5)) * 60
            if gpu.locked():
                continue
            now = time.time()
            if image_engine.loaded and now - image_engine.last_used > idle:
                await image_engine.unload()
            # The music engine takes minutes to start on this card, so it stays loaded longer (anything else that
            # needs the GPU still unloads it at once)
            if music_engine.running and now - music_engine.last_used > max(idle, MUSIC_KEEP_WARM_SEC):
                await music_engine.stop()
        except Exception as exc:
            log.warning("idle check failed: %s", exc)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    gpu.register("image", image_engine.unload)
    gpu.register("music", music_engine.stop)
    gpu.register("ollama", ollama.unload_all)

    async def _evict_vision_gpu() -> None:
        from .vision import vision_manager
        if vision_manager.set_gpu_busy(True):
            await asyncio.sleep(0.25)  # brief settle so Whisper releases CUDA VRAM before SDXL/ACE-Step allocates

    def _release_vision_gpu_flag() -> None:
        from .vision import vision_manager
        if not config.load().get("paused"):
            vision_manager.set_gpu_busy(False)

    gpu.register("vision_stt", _evict_vision_gpu)
    gpu.on_release(_release_vision_gpu_flag)
    kill_orphan()
    update.ensure_models_in_background()  # anything models.json lists that isn't here yet
    task = asyncio.create_task(_reaper())
    log.info("PixelBro worker %s ready", __version__)
    try:
        yield
    finally:
        task.cancel()
        await music_engine.stop()


app = FastAPI(title="PixelBro Worker", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.post("/pair")
async def pair(request: Request) -> Dict[str, Any]:
    ip = _ip(request)
    now = time.time()
    hits = [t for t in _pair_hits.get(ip, []) if now - t < 60] + [now]
    _pair_hits[ip] = hits
    if len(hits) > 20 or guard.locked(ip):
        raise HTTPException(status_code=429, detail="Too many pairing attempts. Wait a minute.")
    try:
        body = await request.json()
        nonce = str(body.get("nonce") or "")
        if len(nonce) != 64:
            raise ValueError
        bytes.fromhex(nonce)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=400, detail="Bad pairing request.")
    cfg = config.load()
    if not cfg.get("token"):
        raise HTTPException(status_code=503, detail="This PC has no pairing code yet: run setup.ps1 on it.")
    log.info("pairing handshake from %s", ip)
    return {"name": cfg["name"], "version": __version__, "proof": pair_proof(cfg["token"], nonce, cert_der())}


def _one_certificate(pem: str) -> str:
    """The single PEM certificate in `pem`, normalized, or ValueError."""
    blocks = re.findall(r"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----", pem)
    if len(blocks) != 1 or len(pem) > 8192:
        raise ValueError
    der = ssl.PEM_cert_to_DER_cert(blocks[0])
    probe = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    probe.load_verify_locations(cadata=der)  # parses as an X.509 certificate
    return ssl.DER_cert_to_PEM_cert(der)


@app.post("/v1/client-cert")
async def client_cert(request: Request) -> Dict[str, Any]:
    """Locks this PC to the Mac that's paired now. Only the PC's owner can undo it (a new pairing code in setup),
    so a stolen pairing code alone can't register some other device."""
    require_auth(request)
    try:
        pem = _one_certificate(str((await _job_body(request)).get("cert_pem") or ""))
    except (ValueError, ssl.SSLError):
        raise HTTPException(status_code=400, detail="That isn't a certificate.")
    path = config.CLIENT_CERT_PATH
    if path.exists():
        if path.read_text(encoding="ascii").strip() == pem.strip():
            return {"ok": True, "locked": True}
        raise HTTPException(status_code=409, detail="This PC is already locked to another Mac. Make a new pairing "
                                                    "code on the PC to pair again.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(pem, encoding="ascii")
    ctx = tls["ctx"]
    if ctx is not None:
        ctx.load_verify_locations(cadata=pem)
        ctx.verify_mode = ssl.CERT_REQUIRED
    log.info("locked to the paired Mac's certificate (from %s)", _ip(request))
    return {"ok": True, "locked": True}


STARTED_AT = time.time()


_TIER: Dict[str, Any] = {}


def hardware_tier() -> Dict[str, Any]:
    """This PC's hardware profile and tier (measured once per start; free disk refreshed every call is not needed)."""
    if not _TIER:
        _TIER.update(tiers.describe(tiers.profile(str(config.home()))))
    return dict(_TIER)


@app.get("/v1/health")
async def health(request: Request) -> Dict[str, Any]:
    require_auth(request)
    return await collect_health()


async def collect_health() -> Dict[str, Any]:
    """Everything about this PC right now (the Mac's /v1/health and the local dashboard)."""
    cfg = config.load()
    image_models = await asyncio.to_thread(downloaded_models)
    music_models = await asyncio.to_thread(music_engine.downloaded_models)
    hw = await asyncio.to_thread(hardware_tier)
    ollama_up = await ollama.running()
    loaded = await ollama.loaded() if ollama_up else []
    try:
        import psutil

        vm = psutil.virtual_memory()
        ram = {"total_gb": round(vm.total / 1024**3, 1), "available_gb": round(vm.available / 1024**3, 1)}
    except Exception:
        ram = {}
    return {
        "name": cfg["name"],
        "version": __version__,
        "client_cert": config.CLIENT_CERT_PATH.exists(),
        "update": update.status(),
        "uptime_sec": round(time.time() - STARTED_AT),
        "paused": bool(cfg.get("paused")),
        "gpu": await asyncio.to_thread(gpu_info),
        "system": await asyncio.to_thread(system_info),
        "ram": ram,
        "busy": gpu.busy,
        "waiting": gpu.waiting,
        "image": {"ready": bool(image_models), "models": image_models, "edit": True,
                  "controlnet": await asyncio.to_thread(lambda: controlnet_files() is not None), **image_engine.status()},
        "music": {"ready": music_engine.installed() and bool(music_models), "running": music_engine.running,
                  "lm": cfg.get("ace_lm_model"), "models": music_models},
        # Hardware tier and what it allows (tiers.py): the server sends only jobs this PC's hardware can run
        **hw,
        "caps": tiers.caps(hw["profile"], {"music": music_models, "image": image_models}),
        "ollama": {"ready": ollama_up, "models": await ollama.tags() if ollama_up else [],
                   "loaded": [m.get("name") for m in loaded]},
    }


async def apply_pause(paused: bool) -> None:
    """Paused: no new jobs (the Mac does them), and the GPU is emptied at once so a game gets all of it."""
    config.update(paused=paused)
    from .vision import vision_manager
    vision_manager.set_gpu_busy(bool(paused))
    if paused and not gpu.locked():
        await image_engine.unload()
        await music_engine.stop()
        await ollama.unload_all()
    log.info("paused" if paused else "resumed")


@app.post("/v1/pause")
async def pause(request: Request) -> Dict[str, Any]:
    require_auth(request)
    await apply_pause(True)
    return {"ok": True, "paused": True}


@app.post("/v1/resume")
async def resume(request: Request) -> Dict[str, Any]:
    require_auth(request)
    await apply_pause(False)
    return {"ok": True, "paused": False}


@app.post("/v1/update")
async def install_update(request: Request) -> Dict[str, Any]:
    """A signed update from the Mac. Checked against the key pinned on this PC; installed, then the worker
    restarts. Never while a job is running."""
    require_auth(request)
    if gpu.locked():
        raise HTTPException(status_code=409, detail="The PC is in the middle of a job. Try again when it's idle.")
    body = await _job_body(request, MAX_UPDATE_BODY)
    try:
        manifest = base64.b64decode(str(body.get("manifest") or ""), validate=True)
        signature = base64.b64decode(str(body.get("signature") or ""), validate=True)
        package = base64.b64decode(str(body.get("package") or ""), validate=True)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="The update isn't valid base64.")
    try:
        res = await asyncio.to_thread(update.apply, manifest, signature, package)
    except update.UpdateError as exc:
        log.warning("refused an update from %s: %s", _ip(request), exc)
        raise HTTPException(status_code=400, detail=str(exc))
    asyncio.get_running_loop().call_later(1.5, update.request_restart)  # after this answer has gone out
    return res


host_stats: Dict[str, Any] = {"data": None, "at": 0.0}


def _clean_machine(raw: Any, role: str = "") -> Dict[str, Any]:
    """One machine's numbers, kept small and typed: they're only shown on the local dashboard."""
    raw = raw if isinstance(raw, dict) else {}

    def num(k: str, lo: float, hi: float) -> Any:
        try:
            v = float(raw.get(k))
        except (TypeError, ValueError):
            return None
        return max(lo, min(hi, v)) if v == v else None

    role = role or (raw.get("role") if raw.get("role") in ("server", "mac") else "mac")
    return {
        "role": role, "online": raw.get("online") is not False,
        "name": str(raw.get("name") or ("Server" if role == "server" else "Mac"))[:40], "chip": str(raw.get("chip") or "")[:40],
        "os": str(raw.get("os") or "")[:40],
        "cores": int(num("cores", 0, 512) or 0), "cpu_percent": num("cpu_percent", 0, 100), "load1": num("load1", 0, 1000),
        "ram_total_gb": num("ram_total_gb", 0, 4096), "ram_used_gb": num("ram_used_gb", 0, 4096),
        "models_gb": num("models_gb", 0, 4096),
        "activity": str(raw.get("activity") or "")[:80],
        "slots": [str(x)[:20] for x in (raw.get("slots") or [])[:6] if isinstance(x, (str, int))],
    }


def _clean_host(raw: Any) -> Dict[str, Any]:
    """The other machines PixelBro runs on: the server and the Mac (since 1.9.3, a "machines" list with a role
    each), or a single Mac from an older host that sends flat fields."""
    raw = raw if isinstance(raw, dict) else {}
    listed = raw.get("machines")
    if isinstance(listed, list) and listed:
        machines = [_clean_machine(m) for m in listed[:3] if isinstance(m, dict)]
    else:
        machines = [_clean_machine(raw, "mac")]
    return {"machines": machines}


@app.post("/v1/host")
async def host(request: Request) -> Dict[str, Any]:
    require_auth(request)
    host_stats.update(data=_clean_host(await _job_body(request)), at=time.time())
    return {"ok": True}


def _tail(path: Any, lines: int, max_bytes: int = 96 * 1024) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])


@app.get("/v1/logs")
async def logs(request: Request) -> Dict[str, Any]:
    """The worker's own logs (they never contain prompts), so problems can be looked into from the Mac."""
    require_auth(request)
    d = config.LOG_DIR
    # The music engine's own log (step timings, memory and offload messages), without anything that could quote a
    # prompt or lyrics
    keep = re.compile(r"\[API Server\]|time_cost|initiali[sz]ed|loaded|Loading|seconds|offload|VRAM|GPU|tier|"
                      r"Error|Traceback|WARNING|CUDA|dtype|flash|compile|=====", re.IGNORECASE)
    drop = re.compile(r"prompt|lyric|caption|tags?:|text_input|formatted|instruction|- duration|description", re.IGNORECASE)
    music = "\n".join(l for l in _tail(d / "ace_step.log", 600).splitlines() if keep.search(l) and not drop.search(l))
    return {"worker": _tail(d / "worker.log", 300), "crash": _tail(d / "crash.log", 150),
            "install": _tail(d / "update-install.log", 60), "music": music[-24000:]}


@app.get("/v1/results/{rid}")
async def result(rid: str, request: Request) -> Response:
    require_auth(request)
    item = _results.pop(rid, None)
    if not item:
        raise HTTPException(status_code=404, detail="That result has expired.")
    return Response(content=item[0], media_type=item[1], headers={"Cache-Control": "no-store"})


async def _job_body(request: Request, limit: int = MAX_JOB_BODY) -> Dict[str, Any]:
    raw = await request.body()
    if len(raw) > limit:
        raise HTTPException(status_code=413, detail="Request too large.")
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        raise HTTPException(status_code=400, detail="Bad JSON.")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Bad request.")
    return data


def _event_stream(engine: str, label: str,
                  runner: Callable[[Callable[[Dict[str, Any]], Awaitable[None]], asyncio.Event], Awaitable[Dict[str, Any]]],
                  kind: str = "", detail: str = "", source: str = "") -> StreamingResponse:
    """Runs one GPU job and streams its progress as NDJSON. If the Mac goes away, the job is cancelled."""
    q: asyncio.Queue = asyncio.Queue()
    cancel = asyncio.Event()
    hid = history.add(kind or engine, detail, source)

    async def emit(ev: Dict[str, Any]) -> None:
        if "jpeg" in ev:
            ev = {**ev, "jpeg": base64.b64encode(ev["jpeg"]).decode()}
        await q.put(ev)

    async def run() -> None:
        try:
            if gpu.locked():
                await emit({"event": "queued", "position": gpu.waiting + 1})
            async with gpu.use(engine, label):
                if cancel.is_set():
                    return
                history.start(hid)
                await emit({"event": "started"})
                res = await runner(emit, cancel)
            if cancel.is_set():
                history.finish(hid, "cancelled")
            elif res.get("ok"):
                history.finish(hid, "done")
            else:
                history.finish(hid, "failed", res.get("error") or "")
            if res.get("ok"):
                done = {k: v for k, v in res.items() if k not in ("ok", "png", "audio")}
                if "png" in res:
                    done["result"] = _store(res["png"], "image/png")
                elif "audio" in res:
                    done["result"] = _store(res["audio"], "audio/wav")
                await emit({"event": "done", **done})
            else:
                await emit({"event": "error", "error": res.get("error") or "failed"})
        except Exception as exc:
            log.exception("%s job failed", engine)
            history.finish(hid, "failed", str(exc))
            await emit({"event": "error", "error": str(exc)[:400]})
        finally:
            history.finish(hid, "cancelled" if cancel.is_set() else "failed")  # no-op when already recorded
            await q.put(None)

    task = asyncio.create_task(run())

    async def gen() -> AsyncIterator[bytes]:
        while True:
            try:
                ev = await asyncio.wait_for(q.get(), timeout=PING_SEC)
            except asyncio.TimeoutError:
                yield b'{"event":"ping"}\n'
                continue
            if ev is None:
                break
            yield (json.dumps(ev) + "\n").encode()

    async def cleanup() -> None:
        if not task.done():
            cancel.set()
            log.info("%s job cancelled: the Mac disconnected", engine)

    return _GuardedStream(gen(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"},
                          cleanup=cleanup)


def _edit_source(b64: Any) -> bytes:
    """The picture to edit: a PNG, JPEG or WebP the Mac sent, checked before anything else reads it."""
    try:
        data = base64.b64decode(str(b64), validate=True)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="The picture to edit isn't valid base64.")
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            if im.format not in ("PNG", "JPEG", "WEBP") or im.width * im.height > MAX_EDIT_PIXELS:
                raise ValueError
            im.verify()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="The picture to edit isn't a usable PNG, JPEG or WebP.")
    return data


@app.post("/v1/image")
async def image(request: Request) -> StreamingResponse:
    require_auth(request)
    require_active()
    p = await _job_body(request, MAX_EDIT_BODY)
    if not str(p.get("prompt") or "").strip():
        raise HTTPException(status_code=400, detail="No prompt.")
    if p.get("init_image"):
        p["init_image"] = _edit_source(p["init_image"])
        try:
            p["strength"] = max(0.15, min(0.95, float(p.get("strength") or 0.5)))
        except (TypeError, ValueError):
            p["strength"] = 0.5
        p["edit_mode"] = p.get("edit_mode") if p.get("edit_mode") in ("colorize", "add") else "edit"
        p["keep_layout"] = p.get("keep_layout") is not False
        try:
            region = [max(0.0, min(1.0, float(v))) for v in (p.get("region") or [])][:4]
        except (TypeError, ValueError):
            region = []
        p["region"] = region if len(region) == 4 and region[2] > region[0] and region[3] > region[1] else None
    else:
        p.pop("init_image", None)
    p["prompt"] = str(p["prompt"])[:4000]
    p["negative_prompt"] = str(p.get("negative_prompt") or "")[:1000]
    for k, lo, hi, default in (("steps", 1, 100, 4), ("width", 64, 1536, 512), ("height", 64, 1536, 512),
                               ("seed", -1, 2**32 - 1, -1), ("refine_size", 0, 1536, 0)):
        try:
            p[k] = max(lo, min(hi, int(p.get(k, default))))
        except (TypeError, ValueError):
            p[k] = default
    try:
        p["guidance_scale"] = max(0.0, min(20.0, float(p.get("guidance_scale") or 0.0)))
    except (TypeError, ValueError):
        p["guidance_scale"] = 0.0
    p["model_id"] = str(p.get("model_id") or "stabilityai/sdxl-turbo")[:200]
    p["draft"] = bool(p.get("draft", True))
    log.info("%s job (%s, %dx%d)", "image edit" if p.get("init_image") else "image", p.get("model_id"), p["width"], p["height"])
    detail = (f"{str(p.get('model_id') or '').split('/')[-1]} · edit ({p['edit_mode']}, strength {p['strength']:.2f})"
              if p.get("init_image") else f"{str(p.get('model_id') or '').split('/')[-1]} · {p['width']}×{p['height']} · {p['steps']} steps")
    return _event_stream("image", "Drawing an image", lambda emit, cancel: image_engine.generate(p, emit, cancel),
                         kind="image", detail=detail, source=_ip(request))


@app.post("/v1/music")
async def music(request: Request) -> StreamingResponse:
    require_auth(request)
    require_active()
    p = await _job_body(request)
    log.info("music job (%s, %ss)", p.get("model_id"), p.get("duration_sec"))
    detail = f"{p.get('model_id') or 'acestep'} · {p.get('duration_sec')} s"
    return _event_stream("music", "Composing a song", lambda emit, cancel: music_engine.generate(p, emit, cancel),
                         kind="song", detail=detail, source=_ip(request))


_warming: Dict[str, Any] = {"task": None}


@app.post("/v1/music/warm")
async def music_warm(request: Request) -> Dict[str, Any]:
    """Starts the music engine ahead of a song (the Mac calls this while it writes the lyrics), so the song itself
    doesn't wait minutes for the engine to load. Does nothing if the GPU is busy or the engine is already up."""
    require_auth(request)
    require_active()
    model = str((await _job_body(request)).get("model_id") or "acestep-v15-turbo")
    if music_engine.running and music_engine.current_model == model:
        music_engine.last_used = time.time()
        return {"ok": True, "state": "warm"}
    task = _warming["task"]
    if gpu.locked() or (task is not None and not task.done()):
        return {"ok": True, "state": "busy"}

    async def warm() -> None:
        async def quiet(_ev: Dict[str, Any]) -> None:
            return None
        try:
            async with gpu.use("music", "Warming up the music engine"):
                err = await music_engine._ensure_running(quiet, model)
                if err:
                    log.warning("music warm-up failed: %s", err)
                else:
                    music_engine.last_used = time.time()
                    log.info("music engine warmed up (%s)", model)
        except Exception as exc:
            log.warning("music warm-up failed: %s", exc)

    _warming["task"] = asyncio.create_task(warm())
    return {"ok": True, "state": "starting"}


@app.api_route("/ollama/{path:path}", methods=["GET", "POST"])
async def ollama_proxy(path: str, request: Request) -> Response:
    require_auth(request)
    if path not in ollama.ALLOWED_PATHS:
        raise HTTPException(status_code=404, detail="Not available through the worker.")
    body = await request.body()
    if len(body) > MAX_PROXY_BODY:
        raise HTTPException(status_code=413, detail="Request too large.")
    if path == "api/pull":
        # Downloads only from Ollama's own library: a model file is parsed by llama.cpp, so a crafted one from an
        # arbitrary namespace or registry must not be fetchable just because the Mac asked
        try:
            req = json.loads(body or b"{}")
            name = str(req.get("model") or req.get("name") or "")
        except (ValueError, AttributeError):
            name = ""
        if not _LIBRARY_MODEL_RE.fullmatch(name):
            return JSONResponse(status_code=403, content={"error": "Only models from Ollama's own library can be "
                                                                   "downloaded through the worker."})
        body = json.dumps({"model": name, "stream": bool(req.get("stream", True))}).encode()
    needs_gpu = path in ollama.GPU_PATHS and not ollama.is_unload(path, body)
    if needs_gpu and config.load().get("paused"):
        return JSONResponse(status_code=503, content={"error": "The PC is paused and isn't taking jobs right now."})
    url = f"{ollama.base()}/{path}"
    headers = {"content-type": request.headers.get("content-type", "application/json")}
    timeout = httpx.Timeout(600.0, connect=10.0)

    if not needs_gpu and path != "api/pull":
        try:
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await c.request(request.method, url, content=body, headers=headers)
            return Response(content=r.content, status_code=r.status_code,
                            media_type=r.headers.get("content-type", "application/json"))
        except httpx.HTTPError as exc:
            log.warning("Ollama proxy error (%s): %s", path, exc)
            return JSONResponse(status_code=502, content={"error": "Ollama isn't answering on this PC."})

    # Streamed: a model download (minutes of progress), or a call that runs a model, which holds the GPU until the
    # answer is finished
    hid = 0
    if needs_gpu:
        try:
            req = json.loads(body or b"{}")
        except ValueError:
            req = {}
        # A real answer is a job; a bare load (generate with no prompt) isn't worth listing
        if path != "api/generate" or req.get("prompt"):
            hid = history.add("text", f"{req.get('model', '?')} · {'chat' if path == 'api/chat' else path.split('/')[-1]}", _ip(request))
    ctx = gpu.use("ollama", "Answering with Ollama") if needs_gpu else None
    if ctx is not None:
        await ctx.__aenter__()
        if hid:
            history.start(hid)
    client = httpx.AsyncClient(timeout=None if path == "api/pull" else timeout)
    up = None

    async def close() -> None:
        if up is not None:
            await up.aclose()
        await client.aclose()
        if ctx is not None:
            await ctx.__aexit__(None, None, None)
        if hid:
            ok = up is not None and up.status_code == 200
            history.finish(hid, "done" if ok else "failed", "" if ok else f"Ollama HTTP {getattr(up, 'status_code', '?')}")

    cleanup = _once(close)
    try:
        up = await client.send(client.build_request(request.method, url, content=body, headers=headers), stream=True)
    except Exception as exc:
        log.warning("Ollama streaming proxy error (%s): %s", path, exc)
        await cleanup()
        return JSONResponse(status_code=502, content={"error": "Ollama isn't answering on this PC."})

    async def relay() -> AsyncIterator[bytes]:
        try:
            async for chunk in up.aiter_raw():
                yield chunk
        finally:
            await cleanup()

    return _GuardedStream(relay(), status_code=up.status_code, cleanup=cleanup,
                          media_type=up.headers.get("content-type", "application/x-ndjson"))
