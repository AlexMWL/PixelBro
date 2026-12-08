"""
The Mac node: this Mac's models, offered to the PixelBro *brain* when the brain runs on a server (backend/cluster.py).

    .venv/bin/python -m backend.node_server init [--new-code]   create the node's certificate and pairing code
    .venv/bin/python -m backend.node_server run                  serve (launchd: deploy/mac/com.pixelbro.node.plist)
    .venv/bin/python -m backend.node_server status               the code, fingerprint and link state

Two listeners:
  <Tailscale IP>:6972  HTTPS job API for the brain, the same protocol as the Legion worker (legion_worker/):
                       POST /pair, /v1/client-cert, /v1/host-link; GET /v1/health; POST /v1/image, /v1/music,
                       /v1/video (NDJSON progress); GET /v1/results/{id}; /ollama/api/... (this Mac's Ollama).
                       Self-signed certificate pinned by the brain at pairing, the pairing code on every request,
                       and once paired TLS accepts only the brain's client certificate.
  127.0.0.1:6969       the Host proxy: the Mac's own browser keeps using http://127.0.0.1:6969, and each request is
                       forwarded to the brain over the tailnet, signed with the host-link secret. Only requests that
                       are local to this Mac by the same rules the server has always used (loopback peer, no proxy
                       headers, desktop browser, local Host header, same origin for WebSockets) are signed.

The node does the work with PixelBro's own engines (backend/runtime_manager.py: Ollama, the diffusion worker,
ACE-Step, LTX video), one heavy job at a time, and hands back files; it keeps nothing it made.
State lives in certs/node/ (0700; key and secrets 0600), or PIXELBRO_NODE_DIR.
"""

import argparse
import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional, Tuple

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask
from starlette.responses import FileResponse
from starlette.websockets import WebSocket, WebSocketDisconnect

from . import clock

PROJECT = Path(__file__).resolve().parent.parent


def _default_node_dir() -> Path:
    env = (os.environ.get("PIXELBRO_NODE_DIR") or "").strip()
    if env:
        return Path(env).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "PixelBro" / "node"
    return Path.home() / ".config" / "pixelbro" / "node"


NODE_DIR = _default_node_dir()
CONFIG_PATH = NODE_DIR / "node.json"
CERT_PATH = NODE_DIR / "node.pem"
KEY_PATH = NODE_DIR / "node.key"
BRAIN_CERT_PATH = NODE_DIR / "brain_client.pem"
LINK_PATH = NODE_DIR / "host_link.json"
HOST_ACCESS_PATH = NODE_DIR / "host_access.json"
HOST_SESSIONS_PATH = NODE_DIR / "host_sessions.json"
HOST_UNLOCK_PATH = NODE_DIR / "host_unlock.json"
WORK_DIR = NODE_DIR / "work"
HOST_SESSION_COOKIE = "pixelbro_host_session"
HOST_AUTH_HEADER = "x-pixelbro-host-auth"
HOST_SESSION_TTL_SEC = 12 * 3600
HOST_UNLOCK_TTL_SEC = 120
VERSION = "1.1.0"
PORT = 6972
HOST_PROXY_PORT = 6969
RESULT_TTL_SEC = 20 * 60
PING_SEC = 10
MAX_JOB_BODY = 64 * 1024
MAX_EDIT_BODY = 16 * 1024 * 1024
MAX_VIDEO_BODY = 420 * 1024 * 1024  # a movie shot to continue, base64
MAX_PROXY_BODY = 32 * 1024 * 1024
OLLAMA_PATHS = {"api/chat", "api/generate", "api/embed", "api/embeddings", "api/show", "api/tags", "api/ps",
                "api/version", "api/pull"}
_LIBRARY_MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}(:[A-Za-z0-9._-]{1,64})?$")
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "trailers",
        "transfer-encoding", "upgrade", "proxy-connection"}


# ------------------------------------------------------------------ state on disk
def _write_private(path: Path, text: str) -> None:
    NODE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(NODE_DIR, 0o700)
    tmp = path.with_suffix(path.suffix + ".tmp")
    old = os.umask(0o077)
    try:
        tmp.write_text(text, encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        os.umask(old)


def load_config() -> Dict[str, Any]:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def load_link() -> Dict[str, Any]:
    try:
        data = json.loads(LINK_PATH.read_text(encoding="utf-8"))
        return data if data.get("secret") and data.get("brain_url") else {}
    except (OSError, ValueError):
        return {}


def normalize_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def _new_code() -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(32))


def pretty_code(token: str) -> str:
    return "-".join(token[i:i + 4] for i in range(0, len(token), 4))


def _local_ips() -> List[str]:
    ips = {"127.0.0.1"}
    ts = tailnet_ip()
    if ts:
        ips.add(ts)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ips)


def ensure_certificate(force: bool = False) -> None:
    """The node's own key and self-signed certificate (P-256, 10 years), made with openssl. The brain pins it."""
    if CERT_PATH.exists() and KEY_PATH.exists() and not force:
        return
    NODE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    exe = shutil.which("openssl") or "/usr/bin/openssl"
    sans = ",".join(["DNS:localhost"] + [f"IP:{ip}" for ip in _local_ips()])
    old = os.umask(0o077)
    try:
        r = subprocess.run([exe, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                            "-sha256", "-days", "3650", "-subj", f"/CN=PixelBro Mac node ({socket.gethostname()[:30]})",
                            "-addext", f"subjectAltName={sans}", "-keyout", str(KEY_PATH), "-out", str(CERT_PATH)],
                           capture_output=True, timeout=60)
        if r.returncode != 0:
            raise SystemExit("openssl couldn't create the node's certificate: " + r.stderr.decode()[-300:])
        os.chmod(KEY_PATH, 0o600)
    finally:
        os.umask(old)


def cert_der() -> bytes:
    return ssl.PEM_cert_to_DER_cert(CERT_PATH.read_text(encoding="ascii"))


def fingerprint() -> str:
    d = hashlib.sha256(cert_der()).hexdigest().upper()
    return ":".join(d[i:i + 2] for i in range(0, len(d), 2))


def init(new_code: bool = False, new_cert: bool = False) -> Dict[str, Any]:
    ensure_certificate(force=new_cert)
    cfg = load_config()
    if new_code or not cfg.get("token"):
        cfg["token"] = _new_code()
        # A new code also unlocks the node: it can then be paired with a (new) brain
        BRAIN_CERT_PATH.unlink(missing_ok=True)
        LINK_PATH.unlink(missing_ok=True)
        # Rotate local host proxy credentials alongside node re-initialization
        _rotate_host_access()
    else:
        load_host_access()
    cfg.setdefault("name", "Mac")
    _write_private(CONFIG_PATH, json.dumps(cfg, indent=1))
    return cfg


def tailnet_ip() -> str:
    from .cluster import tailnet_ip as _ts

    return _ts()


# ------------------------------------------------------------------ authentication
class _Guard:
    """Constant-time code check, with a lockout after repeated wrong codes from one address."""

    def __init__(self) -> None:
        self.fails: Dict[str, List[float]] = {}
        self.locked_until: Dict[str, float] = {}

    def locked(self, ip: str) -> bool:
        return self.locked_until.get(ip, 0) > time.time()

    def check(self, ip: str, header: str) -> Tuple[bool, str]:
        if self.locked(ip):
            return False, "Too many wrong codes from this address. Try again in a few minutes."
        token = load_config().get("token", "")
        presented = normalize_code(header[7:]) if header.lower().startswith("bearer ") else ""
        if token and presented and hmac.compare_digest(presented.encode(), token.encode()):
            self.fails.pop(ip, None)
            return True, ""
        now = time.time()
        recent = [t for t in self.fails.get(ip, []) if now - t < 600] + [now]
        self.fails[ip] = recent
        if len(recent) >= 10:
            self.locked_until[ip] = now + 600
            self.fails.pop(ip, None)
        return False, "Wrong or missing pairing code."


guard = _Guard()
_pair_hits: Dict[str, List[float]] = {}
tls: Dict[str, Optional[ssl.SSLContext]] = {"ctx": None}


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def require_auth(request: Request) -> None:
    ok, why = guard.check(_ip(request), request.headers.get("authorization", ""))
    if not ok:
        print(f"[node] refused {request.method} {request.url.path} from {_ip(request)}: {why}", flush=True)
        raise HTTPException(status_code=401, detail=why)


async def _body(request: Request, limit: int = MAX_JOB_BODY) -> Dict[str, Any]:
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


# ------------------------------------------------------------------ jobs
_heavy = asyncio.Lock()
_waiting = {"n": 0, "label": ""}
_results: Dict[str, Tuple[Path, str, float]] = {}


def _store(path: Path, media: str) -> str:
    rid = secrets.token_urlsafe(18)
    _results[rid] = (path, media, time.time())
    return rid


def _prune() -> None:
    now = time.time()
    for rid, (path, _, at) in list(_results.items()):
        if now - at > RESULT_TTL_SEC:
            _results.pop(rid, None)
            path.unlink(missing_ok=True)


class _GuardedStream(StreamingResponse):
    """A streamed response whose cleanup always runs, even if the brain is gone before the first byte."""

    def __init__(self, *args: Any, cleanup: Callable[[], Awaitable[None]], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._cleanup = cleanup

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._cleanup()


def _job_stream(label: str, runner: Callable[[Callable[[Dict[str, Any]], Awaitable[None]], asyncio.Event], Awaitable[Dict[str, Any]]],
                on_cancel: Optional[Callable[[], None]] = None) -> StreamingResponse:
    """Runs one heavy job (queued behind any other) and streams its progress as NDJSON, like the Legion worker."""
    q: asyncio.Queue = asyncio.Queue()
    cancel = asyncio.Event()

    async def emit(ev: Dict[str, Any]) -> None:
        await q.put(ev)

    async def run() -> None:
        try:
            if _heavy.locked():
                await emit({"event": "queued", "position": _waiting["n"] + 1})
            _waiting["n"] += 1
            try:
                async with _heavy:
                    _waiting["n"] -= 1
                    if cancel.is_set():
                        return
                    _waiting["label"] = label
                    await emit({"event": "started"})
                    res = await runner(emit, cancel)
            finally:
                _waiting["label"] = ""
            if cancel.is_set():
                if res.get("file"):
                    Path(res["file"]).unlink(missing_ok=True)
                return
            if res.get("ok") and res.get("file"):
                done = {k: v for k, v in res.items() if k not in ("ok", "file", "media")}
                done["result"] = _store(Path(res["file"]), res.get("media") or "application/octet-stream")
                await emit({"event": "done", **done})
            else:
                await emit({"event": "error", "error": res.get("error") or "failed"})
        except Exception as exc:
            print(f"[node] {label} failed: {exc!r}", flush=True)
            await emit({"event": "error", "error": str(exc)[:400]})
        finally:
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
            print(f"[node] {label}: the brain went away (stopped or disconnected), stopping the job", flush=True)
            if on_cancel:
                on_cancel()
            task.cancel()  # stop the work itself (kills the drawing process), so the Mac is free at once

    return _GuardedStream(gen(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"}, cleanup=cleanup)


def _clamp_int(p: Dict[str, Any], k: str, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(p.get(k, default))))
    except (TypeError, ValueError):
        return default


def _sniff_image(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return ""


def _work_file(suffix: str) -> Path:
    WORK_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    return WORK_DIR / f"{int(time.time() * 1000)}_{secrets.token_hex(6)}{suffix}"


# ------------------------------------------------------------------ the app
@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    async def reaper() -> None:
        while True:
            await asyncio.sleep(60)
            _prune()

    task = asyncio.create_task(reaper())
    print(f"[node] PixelBro Mac node {VERSION} ready", flush=True)
    try:
        yield
    finally:
        task.cancel()
        from .music import music_engine

        try:
            await music_engine.stop()
        except Exception:
            pass


app = FastAPI(title="PixelBro Mac node", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.post("/pair")
async def pair(request: Request) -> Dict[str, Any]:
    ip = _ip(request)
    now = time.time()
    hits = [t for t in _pair_hits.get(ip, []) if now - t < 60] + [now]
    _pair_hits[ip] = hits
    if len(hits) > 20 or guard.locked(ip):
        raise HTTPException(status_code=429, detail="Too many pairing attempts. Wait a minute.")
    body = await _body(request)
    nonce = str(body.get("nonce") or "")
    if len(nonce) != 64 or not re.fullmatch(r"[0-9a-fA-F]{64}", nonce):
        raise HTTPException(status_code=400, detail="Bad pairing request.")
    cfg = load_config()
    if not cfg.get("token"):
        raise HTTPException(status_code=503, detail="No pairing code yet: run `python -m backend.node_server init`.")
    proof = hmac.new(cfg["token"].encode(), bytes.fromhex(nonce) + hashlib.sha256(cert_der()).digest(), hashlib.sha256).hexdigest()
    print(f"[node] pairing handshake from {ip}", flush=True)
    return {"name": cfg.get("name") or "Mac", "version": VERSION, "proof": proof}


@app.post("/v1/client-cert")
async def client_cert(request: Request) -> Dict[str, Any]:
    """Locks the node to the brain that's pairing now (only a new code, made on this Mac, unlocks it)."""
    require_auth(request)
    pem = str((await _body(request)).get("cert_pem") or "")
    blocks = re.findall(r"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----", pem)
    if len(blocks) != 1 or len(pem) > 8192:
        raise HTTPException(status_code=400, detail="That isn't a certificate.")
    try:
        pem = ssl.DER_cert_to_PEM_cert(ssl.PEM_cert_to_DER_cert(blocks[0]))
    except (ValueError, ssl.SSLError):
        raise HTTPException(status_code=400, detail="That isn't a certificate.")
    if BRAIN_CERT_PATH.exists():
        if BRAIN_CERT_PATH.read_text(encoding="ascii").strip() == pem.strip():
            return {"ok": True, "locked": True}
        raise HTTPException(status_code=409, detail="This Mac is already linked to another server. Make a new code "
                                                    "on the Mac (node_server init --new-code) to pair again.")
    _write_private(BRAIN_CERT_PATH, pem)
    ctx = tls["ctx"]
    if ctx is not None:
        ctx.load_verify_locations(cadata=pem)
        ctx.verify_mode = ssl.CERT_REQUIRED
    print(f"[node] locked to the brain's certificate (from {_ip(request)})", flush=True)
    return {"ok": True, "locked": True}


@app.post("/v1/host-link")
async def host_link(request: Request) -> Dict[str, Any]:
    """The brain's host-link secret and its tailnet address (the Host proxy forwards there). Only after locking."""
    require_auth(request)
    if not BRAIN_CERT_PATH.exists():
        raise HTTPException(status_code=409, detail="Register the server's certificate first.")
    body = await _body(request)
    secret, url = str(body.get("secret") or ""), str(body.get("brain_url") or "").rstrip("/")
    if not re.fullmatch(r"[0-9a-f]{64}", secret):
        raise HTTPException(status_code=400, detail="Bad secret.")
    m = re.fullmatch(r"http://(\d{1,3}(?:\.\d{1,3}){3}):(\d{2,5})", url)
    from .legion import is_tailnet

    if not m or not (is_tailnet(m.group(1)) or os.environ.get("PIXELBRO_NODE_TEST") == "1"):
        raise HTTPException(status_code=400, detail="The server's address must be its Tailscale address (http://100.x.y.z:6969).")
    _write_private(LINK_PATH, json.dumps({"secret": secret, "brain_url": url, "at": int(time.time())}))
    print(f"[node] host link set: this Mac's browser now reaches the server at {url}", flush=True)
    return {"ok": True}


_TIER: Dict[str, Any] = {}


def _tier() -> Dict[str, Any]:
    """This Mac's hardware profile and tier (measured once per start)."""
    if not _TIER:
        from . import device_tiers as dt

        _TIER.update(dt.tiers().describe(dt.tiers().profile(str(PROJECT))))
    return dict(_TIER)


def _installed_models() -> Tuple[List[str], List[str]]:
    """(picture models, song models) on this Mac's disk."""
    from . import model_store
    from .catalog import RECOMMENDED_MODELS

    candidates = {e["id"] for e in RECOMMENDED_MODELS.get("diffusion", []) if "/" in str(e.get("id"))}
    candidates |= {"stabilityai/sdxl-turbo", "stabilityai/sd-turbo"}
    images = sorted(m for m in candidates if model_store._hf_downloaded(m))
    try:
        songs = sorted(p.name for p in model_store.ACE_CHECKPOINTS.iterdir() if p.is_dir() and p.name.startswith("acestep-v15-"))
    except OSError:
        songs = []
    return images, songs


@app.get("/v1/health")
async def health(request: Request) -> Dict[str, Any]:
    require_auth(request)
    from . import video as video_mod
    from .database import get_settings
    from .music import music_engine
    from .runtime_manager import runtime_manager

    settings = get_settings()
    models = settings.get("models", {})
    up = await runtime_manager.ensure_ollama_running()
    tags = await runtime_manager.list_installed_ollama_models() if up else []
    video_model = (models.get("video") or {}).get("model_id", "ltx-2.3-mlx-q4")
    try:
        telemetry = await runtime_manager.get_telemetry()
    except Exception:
        telemetry = {}
    try:
        from . import hardware

        hw = await asyncio.to_thread(hardware.snapshot)
    except Exception:
        hw = {}
    from . import device_tiers as dt

    tier = await asyncio.to_thread(_tier)
    image_models, music_models = await asyncio.to_thread(_installed_models)
    return {
        "name": load_config().get("name") or "Mac", "version": VERSION, "kind": "mac-node",
        "timezone": clock.local_zone_name(),  # the brain follows the household's zone (backend/clock.py)
        "client_cert": BRAIN_CERT_PATH.exists(), "host_link": bool(load_link()), "paused": False,
        "busy": _waiting["label"], "waiting": _waiting["n"],
        "ollama": {"ready": up, "models": [m.get("name") for m in tags],
                   "loaded": [m.get("name") for m in await runtime_manager.list_loaded_ollama_models()] if up else []},
        "image": {"ready": bool(image_models), "model": (models.get("diffusion") or {}).get("model_id", ""),
                  "models": image_models},
        "music": {"ready": music_engine.installed() and bool(music_models), "models": music_models},
        "video": {"ready": video_mod.ready(video_model), "model": video_model},
        "telemetry": telemetry, "hardware": hw,
        # Hardware tier and what it allows (legion_worker/.../tiers.py): the brain sends only jobs this Mac can run
        **tier, "caps": dt.tiers().caps(tier["profile"], {"music": music_models, "image": image_models}),
    }


@app.get("/v1/storage")
async def storage(request: Request) -> Dict[str, Any]:
    """The image, music and video models on this Mac's disk, for the brain's Models › Storage panel."""
    require_auth(request)
    from . import model_store

    return await model_store.storage_status()


@app.get("/v1/results/{rid}")
async def result(rid: str, request: Request) -> Response:
    require_auth(request)
    item = _results.pop(rid, None)
    if not item or not item[0].exists():
        raise HTTPException(status_code=404, detail="That result has expired.")
    path, media, _ = item
    return FileResponse(path, media_type=media, headers={"Cache-Control": "no-store"},
                        background=BackgroundTask(lambda: path.unlink(missing_ok=True)))


@app.post("/v1/image")
async def image(request: Request) -> StreamingResponse:
    require_auth(request)
    p = await _body(request, MAX_EDIT_BODY)
    prompt = str(p.get("prompt") or "").strip()[:4000]
    if not prompt:
        raise HTTPException(status_code=400, detail="No prompt.")
    from .database import GENERATED_DIR, get_settings

    mine = get_settings().get("models", {}).get("diffusion", {})
    slot = {
        "provider": str(p.get("provider") or mine.get("provider") or "diffusers")[:40],
        "model_id": str(p.get("model_id") or mine.get("model_id") or "")[:200],
        "steps": _clamp_int(p, "steps", 1, 100, 4), "width": _clamp_int(p, "width", 64, 1536, 768),
        "height": _clamp_int(p, "height", 64, 1536, 768), "seed": _clamp_int(p, "seed", -1, 2**32 - 1, -1),
        "refine_size": _clamp_int(p, "refine_size", 0, 1536, 0), "draft_preview": bool(p.get("draft", True)),
    }
    try:
        slot["guidance_scale"] = max(0.0, min(20.0, float(p.get("guidance_scale") or 0.0)))
    except (TypeError, ValueError):
        slot["guidance_scale"] = 0.0
    init_path: Optional[Path] = None
    if p.get("init_image"):
        try:
            data = base64.b64decode(str(p["init_image"]), validate=True)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="The picture to edit isn't valid base64.")
        ext = _sniff_image(data)
        if not ext:
            raise HTTPException(status_code=400, detail="The picture to edit isn't a PNG, JPEG or WebP.")
        init_path = _work_file(ext)
        init_path.write_bytes(data)
    try:
        strength = max(0.15, min(0.95, float(p.get("strength") or 0.5)))
    except (TypeError, ValueError):
        strength = 0.5
    edit_mode = p.get("edit_mode") if p.get("edit_mode") in ("colorize", "add") else "edit"
    region = p.get("region") if isinstance(p.get("region"), list) and len(p["region"]) == 4 else None

    async def runner(emit: Callable[[Dict[str, Any]], Awaitable[None]], cancel: asyncio.Event) -> Dict[str, Any]:
        from .runtime_manager import runtime_manager

        async def on_preview(url: str, info: Dict[str, Any]) -> None:
            try:
                data = (GENERATED_DIR / Path(url).name).read_bytes()
                await emit({"event": "draft", "jpeg": base64.b64encode(data).decode(), "step": info.get("step"),
                            "steps": info.get("steps")})
            except OSError:
                pass

        try:
            res = await runtime_manager.generate_image(
                slot, prompt, str(p.get("negative_prompt") or "")[:1000],
                on_preview=on_preview if slot["draft_preview"] else None,
                init_image=str(init_path) if init_path else "", strength=strength, edit_mode=edit_mode,
                region=region, keep_layout=p.get("keep_layout") is not False)
        finally:
            if init_path:
                init_path.unlink(missing_ok=True)
        if not res.get("ok"):
            return res
        out = Path(res.get("output_path") or GENERATED_DIR / Path(res.get("image_url", "")).name)
        moved = _work_file(".png")
        os.replace(out, moved)  # the image belongs to the brain now: nothing stays in this Mac's gallery
        return {"ok": True, "file": str(moved), "media": "image/png", "elapsed_sec": res.get("elapsed_sec")}

    return _job_stream("Drawing an image", runner)


_studio_lock = asyncio.Lock()


@app.post("/v1/studio/run")
async def studio_run(request: Request) -> Dict[str, Any]:
    """Runs one of PixelBro's GIF / artwork programs in this Mac's studio sandbox for the brain, whose Linux server has
    no sandbox. Same profile as when the Mac was the server (backend/studio.py: no network, no writes outside the run
    folder, no reads of your files, only Python and ffmpeg may run, CPU and file-size limits). Returns the output tail
    and the picture."""
    require_auth(request)
    p = await _body(request, 400_000)
    kind, code = p.get("kind"), str(p.get("code") or "")
    if kind not in ("gif", "art") or not code.strip() or len(code) > 200_000:
        raise HTTPException(status_code=400, detail="Expected a GIF or artwork program.")
    from . import studio

    async with _studio_lock:
        studio.RUNS_DIR.mkdir(parents=True, exist_ok=True)
        studio.PROFILE_PATH.write_text(studio.SANDBOX_PROFILE)
        run_dir = studio.RUNS_DIR / f"node_{int(time.time())}_{secrets.token_hex(3)}"
        run_dir.mkdir()
        try:
            (run_dir / "make.py").write_text(code, encoding="utf-8")
            res = await studio.run_sandboxed(run_dir, [str(studio.VENV / "bin" / "python"), "make.py"])
            target = run_dir / ("out.gif" if kind == "gif" else "out.png")
            data = b""
            if res.get("ok") and target.is_file() and target.stat().st_size <= studio.MAX_IMAGE_BYTES:
                data = target.read_bytes()
            return {**res, "file": base64.b64encode(data).decode() if data else ""}
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)


@app.post("/v1/music")
async def music(request: Request) -> StreamingResponse:
    require_auth(request)
    p = await _body(request)
    from .database import GENERATED_AUDIO_DIR

    opts = p.get("options") if isinstance(p.get("options"), dict) else {}
    slot = {**{k: v for k, v in opts.items() if isinstance(k, str) and len(k) < 40}, "model_id": str(p.get("model_id") or "acestep-v15-turbo")[:80]}
    caption, lyrics = str(p.get("caption") or "")[:4000], str(p.get("lyrics") or "")[:8000]
    duration = _clamp_int(p, "duration_sec", 5, 600, 30)

    async def runner(emit: Callable[[Dict[str, Any]], Awaitable[None]], cancel: asyncio.Event) -> Dict[str, Any]:
        from .runtime_manager import runtime_manager

        from .music import progress_hook

        await emit({"event": "stage", "stage": "Composing"})
        # Progress while ACE-Step works: the brain gives up on a job that's silent for 15 min (long XL songs aren't)
        progress_hook.set(lambda p: emit({"event": "progress", "progress": round(p, 3)}))
        res = await runtime_manager.generate_music(slot, caption, lyrics, duration)
        if not res.get("ok"):
            return res
        src = GENERATED_AUDIO_DIR / str(res.get("filename") or "")
        moved = _work_file(src.suffix or ".m4a")
        os.replace(src, moved)
        return {"ok": True, "file": str(moved), "media": "audio/mp4", "elapsed_sec": res.get("elapsed_sec")}

    def stop() -> None:
        from .music import music_engine

        # ACE-Step can't drop one song mid-way: stopping it frees the GPU now (it loads again for the next song)
        asyncio.ensure_future(music_engine.stop())

    return _job_stream("Composing a song", runner, on_cancel=stop)


@app.post("/v1/video")
async def video(request: Request) -> StreamingResponse:
    require_auth(request)
    p = await _body(request, MAX_VIDEO_BODY)
    prompt = str(p.get("prompt") or "").strip()[:6000]
    if not prompt:
        raise HTTPException(status_code=400, detail="No prompt.")
    from .database import GENERATED_VIDEO_DIR

    slot = p.get("slot") if isinstance(p.get("slot"), dict) else {}
    slot = {k: slot[k] for k in ("model_id", "resolution", "frame_rate", "seed", "audio", "low_ram", "fast_compute",
                                 "sparse_attention", "draft_preview") if k in slot}
    if not re.fullmatch(r"\d{2,4}x\d{2,4}", str(slot.get("resolution") or "704x448")):
        raise HTTPException(status_code=400, detail="Bad resolution.")
    duration = _clamp_int(p, "duration_sec", 1, 60, 5)
    source: Optional[Path] = None
    if p.get("source_video"):
        try:
            data = base64.b64decode(str(p["source_video"]), validate=True)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="The clip to continue isn't valid base64.")
        if data[4:8] != b"ftyp":
            raise HTTPException(status_code=400, detail="The clip to continue isn't an MP4.")
        source = _work_file(".mp4")
        source.write_bytes(data)
    out = _work_file(".mp4")
    want_draft = bool(p.get("draft", True))

    async def runner(emit: Callable[[Dict[str, Any]], Awaitable[None]], cancel: asyncio.Event) -> Dict[str, Any]:
        from .runtime_manager import runtime_manager

        last = {"at": 0.0}

        async def on_preview(url: str, info: Dict[str, Any]) -> None:
            if time.time() - last["at"] < 3:  # drafts can be large: one every few seconds is plenty
                return
            last["at"] = time.time()
            try:
                data = (GENERATED_VIDEO_DIR / Path(url).name).read_bytes()
                if len(data) < 6 * 1024 * 1024:
                    await emit({"event": "draft", "image": base64.b64encode(data).decode(), "info": info})
            except OSError:
                pass

        shot: Dict[str, Any] = {"output_path": out, "make_poster": False, "source_video": source}
        if "seed" in p:
            shot["seed"] = _clamp_int(p, "seed", -1, 2**32 - 1, -1)
        try:
            res = await runtime_manager.generate_video(slot, prompt, duration,
                                                       on_preview=on_preview if want_draft else None, **shot)
        finally:
            if source:
                source.unlink(missing_ok=True)
        if not res.get("ok"):
            out.unlink(missing_ok=True)
            return res
        return {"ok": True, "file": str(out), "media": "video/mp4", "elapsed_sec": res.get("elapsed_sec")}

    def stop() -> None:
        from .video import video_engine

        video_engine.cancel()

    return _job_stream("Rendering a video", runner, on_cancel=stop)


@app.post("/v1/video/cancel")
async def video_cancel(request: Request) -> Dict[str, Any]:
    require_auth(request)
    from .video import video_engine

    video_engine.cancel()
    return {"ok": True}


@app.api_route("/ollama/{path:path}", methods=["GET", "POST"])
async def ollama_proxy(path: str, request: Request) -> Response:
    """This Mac's Ollama for the brain (chat, vision, model lists, loading and unloading, library downloads)."""
    require_auth(request)
    if path not in OLLAMA_PATHS:
        raise HTTPException(status_code=404, detail="Not available through the node.")
    body = await request.body()
    if len(body) > MAX_PROXY_BODY:
        raise HTTPException(status_code=413, detail="Request too large.")
    if path == "api/pull":
        try:
            req = json.loads(body or b"{}")
            name = str(req.get("model") or req.get("name") or "")
        except (ValueError, AttributeError):
            req, name = {}, ""
        if not _LIBRARY_MODEL_RE.fullmatch(name):
            return JSONResponse(status_code=403, content={"error": "Only models from Ollama's own library can be downloaded."})
        body = json.dumps({"model": name, "stream": bool(req.get("stream", True))}).encode()
    from .database import get_settings
    from .runtime_manager import runtime_manager

    await runtime_manager.ensure_ollama_running()
    url = f"{get_settings()['memory_management']['ollama_host'].rstrip('/')}/{path}"
    headers = {"content-type": request.headers.get("content-type", "application/json")}
    client = httpx.AsyncClient(timeout=None if path == "api/pull" else httpx.Timeout(600.0, connect=10.0))
    try:
        up = await client.send(client.build_request(request.method, url, content=body, headers=headers), stream=True)
    except httpx.HTTPError as exc:
        print(f"[node] Ollama proxy error ({path}): {exc}", flush=True)
        await client.aclose()
        return JSONResponse(status_code=502, content={"error": "Ollama isn't answering on the Mac."})

    async def close() -> None:
        await up.aclose()
        await client.aclose()

    async def relay() -> AsyncIterator[bytes]:
        async for chunk in up.aiter_raw():
            yield chunk

    return _GuardedStream(relay(), status_code=up.status_code, cleanup=close,
                          media_type=up.headers.get("content-type", "application/json"))


# ------------------------------------------------------------------ the Host proxy (127.0.0.1:6969)
_PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-original-forwarded-for", "forwarded",
                  "via", "x-real-ip", "cf-connecting-ip", "true-client-ip")
_MOBILE_UA_RE = re.compile(r"(iPhone|iPad|iPod|Android|Mobile|WebOS|BlackBerry)", re.IGNORECASE)
_LOOPBACK = ("127.0.0.1", "::1", "::ffff:127.0.0.1")
_approve_lock = asyncio.Lock()
_approve_last_at: float = 0.0
_unlock_fails: List[float] = []
_unlock_locked_until: float = 0.0


def load_host_access() -> Dict[str, str]:
    """Per-node secrets (stored 0600 outside the source tree) that gate the local 127.0.0.1:6969 Host proxy."""
    try:
        data = json.loads(HOST_ACCESS_PATH.read_text(encoding="utf-8"))
        if data.get("session_secret") and data.get("cli_token"):
            return {"session_secret": str(data["session_secret"]), "cli_token": str(data["cli_token"])}
    except (OSError, ValueError):
        pass
    return _rotate_host_access()


def _rotate_host_access() -> Dict[str, str]:
    data = {"session_secret": secrets.token_hex(32), "cli_token": secrets.token_hex(32), "rotated_at": int(time.time())}
    _write_private(HOST_ACCESS_PATH, json.dumps(data, indent=1))
    HOST_SESSIONS_PATH.unlink(missing_ok=True)
    HOST_UNLOCK_PATH.unlink(missing_ok=True)
    return {"session_secret": data["session_secret"], "cli_token": data["cli_token"]}


def _load_host_sessions() -> Dict[str, float]:
    now = time.time()
    try:
        raw = json.loads(HOST_SESSIONS_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): float(v) for k, v in raw.items() if float(v) > now}
    except (OSError, ValueError, TypeError):
        pass
    return {}


def _save_host_sessions(sessions: Dict[str, float]) -> None:
    now = time.time()
    live = {k: v for k, v in sessions.items() if v > now}
    # Keep at most 16 concurrent Host browser sessions
    if len(live) > 16:
        live = dict(sorted(live.items(), key=lambda kv: kv[1])[-16:])
    _write_private(HOST_SESSIONS_PATH, json.dumps(live, indent=1))


def _mint_host_session_cookie() -> str:
    acc = load_host_access()
    sid = secrets.token_urlsafe(24)
    exp = int(time.time()) + HOST_SESSION_TTL_SEC
    sig = hmac.new(acc["session_secret"].encode(), f"{sid}.{exp}".encode(), hashlib.sha256).hexdigest()
    sessions = _load_host_sessions()
    sessions[hashlib.sha256(sid.encode()).hexdigest()] = float(exp)
    _save_host_sessions(sessions)
    return f"{sid}.{exp}.{sig}"


def _parse_cookie(cookie_header: str, name: str) -> str:
    for part in (cookie_header or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip() == name:
                return v.strip().strip('"')
    return ""


def _strip_cookies(cookie_header: str, drop: set) -> str:
    kept = []
    for part in (cookie_header or "").split(";"):
        if "=" in part:
            k = part.split("=", 1)[0].strip()
            if k in drop:
                continue
            kept.append(part.strip())
    return "; ".join(kept)


def _host_session_ok(cookie_header: str) -> bool:
    raw = _parse_cookie(cookie_header, HOST_SESSION_COOKIE)
    if not raw:
        return False
    try:
        sid, exp_s, sig = raw.split(".")
        exp = int(exp_s)
    except ValueError:
        return False
    if exp <= time.time() or len(sid) < 16:
        return False
    acc = load_host_access()
    expected = hmac.new(acc["session_secret"].encode(), f"{sid}.{exp}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return False
    sessions = _load_host_sessions()
    sid_hash = hashlib.sha256(sid.encode()).hexdigest()
    return float(sessions.get(sid_hash, 0)) > time.time()


def _cli_auth_ok(headers: Any) -> bool:
    presented = (headers.get(HOST_AUTH_HEADER) or "").strip()
    if not presented:
        return False
    acc = load_host_access()
    return hmac.compare_digest(presented.encode(), acc["cli_token"].encode())


def create_host_unlock_code() -> str:
    """Single-use 8-character code valid for 2 minutes (generated from the Mac Terminal via `pixelbro unlock`)."""
    load_host_access()
    raw = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))
    salt = secrets.token_hex(16)
    digest = hashlib.sha256(f"{salt}:{raw}".encode()).hexdigest()
    _write_private(HOST_UNLOCK_PATH, json.dumps({
        "salt": salt, "hash": digest, "expires_at": int(time.time()) + HOST_UNLOCK_TTL_SEC,
    }, indent=1))
    return f"{raw[:4]}-{raw[4:]}"


def _verify_host_unlock_code(code: str) -> Tuple[bool, str]:
    global _unlock_locked_until, _unlock_fails
    now = time.time()
    if _unlock_locked_until > now:
        return False, f"Too many wrong unlock codes. Try again in {int(_unlock_locked_until - now)}s."
    norm = normalize_code(code)
    try:
        rec = json.loads(HOST_UNLOCK_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, "No active unlock code. Run 'pixelbro unlock' in Terminal, or click Approve on this Mac."
    if float(rec.get("expires_at") or 0) <= now:
        HOST_UNLOCK_PATH.unlink(missing_ok=True)
        return False, "That unlock code expired. Run 'pixelbro unlock' again."
    expected = str(rec.get("hash") or "")
    cand = hashlib.sha256(f"{rec.get('salt', '')}:{norm}".encode()).hexdigest()
    if expected and norm and hmac.compare_digest(cand, expected):
        HOST_UNLOCK_PATH.unlink(missing_ok=True)
        _unlock_fails = []
        return True, ""
    _unlock_fails = [t for t in _unlock_fails if now - t < 600] + [now]
    if len(_unlock_fails) >= 5:
        _unlock_locked_until = now + 600
        _unlock_fails = []
        HOST_UNLOCK_PATH.unlink(missing_ok=True)
    return False, "Wrong unlock code."


def lock_host_sessions() -> None:
    """Revokes all unlocked Host browser sessions on this Mac immediately."""
    _rotate_host_access()


def _make_gate_csrf() -> str:
    acc = load_host_access()
    ts = str(int(time.time()))
    nonce = secrets.token_hex(12)
    sig = hmac.new(acc["session_secret"].encode(), f"gate\n{ts}\n{nonce}".encode(), hashlib.sha256).hexdigest()
    return f"{ts}.{nonce}.{sig}"


def _check_gate_csrf(token: str) -> bool:
    try:
        ts, nonce, sig = (token or "").strip().split(".")
        if abs(time.time() - int(ts)) > 600 or len(nonce) != 24:
            return False
    except ValueError:
        return False
    acc = load_host_access()
    expected = hmac.new(acc["session_secret"].encode(), f"gate\n{ts}\n{nonce}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


def _proxy_same_origin(headers: Any) -> bool:
    from urllib.parse import urlparse

    sfs = (headers.get("sec-fetch-site") or "").strip().lower()
    if sfs and sfs not in ("same-origin", "none"):
        return False
    origin = (headers.get("origin") or "").strip()
    if not origin:
        return True
    if origin == "null":
        return False
    return (urlparse(origin).netloc or "").lower() == (headers.get("host") or "").strip().lower()


def _render_host_unlock_gate(csrf_token: str) -> str:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>PixelBro // Host Mac Unlock</title>
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; min-height:100vh; display:grid; place-items:center; background:#050508; color:#f4f4f7;
          font-family:-apple-system,BlinkMacSystemFont,"SF Pro Display",system-ui,sans-serif; padding:24px; }}
  .card {{ width:100%; max-width:440px; background:linear-gradient(180deg,#111018,#0a090f);
           border:1px solid rgba(255,23,68,.35); border-radius:20px; padding:28px;
           box-shadow:0 24px 64px rgba(0,0,0,.85), 0 0 40px rgba(255,23,68,.12); }}
  h1 {{ margin:0 0 8px; font-size:20px; letter-spacing:.04em; color:#fff; }}
  .sub {{ margin:0 0 20px; font-size:13px; line-height:1.5; color:#a4a4b8; }}
  .btn {{ width:100%; padding:13px 16px; border:0; border-radius:12px; font-size:14px; font-weight:600;
          cursor:pointer; transition:opacity .15s, transform .1s; }}
  .btn:disabled {{ opacity:.5; cursor:default; }}
  .btn-primary {{ background:linear-gradient(135deg,#ff1744,#c4002f); color:#fff; margin-bottom:14px; }}
  .btn-secondary {{ background:#191824; color:#e6e6f0; border:1px solid rgba(255,255,255,.12); }}
  .sep {{ display:flex; align-items:center; gap:10px; margin:16px 0; color:#6d6d82; font-size:11px; text-transform:uppercase; }}
  .sep::before, .sep::after {{ content:""; flex:1; height:1px; background:rgba(255,255,255,.08); }}
  input {{ width:100%; padding:12px 14px; border-radius:12px; border:1px solid rgba(255,255,255,.14);
           background:#09090e; color:#fff; font-size:15px; font-family:ui-monospace,SFMono-Regular,monospace;
           letter-spacing:.14em; text-align:center; text-transform:uppercase; margin-bottom:10px; }}
  code {{ background:#161522; padding:2px 6px; border-radius:6px; font-size:12px; color:#ff6b86; }}
  #msg {{ margin-top:14px; font-size:13px; min-height:20px; color:#ff6b86; text-align:center; }}
</style></head>
<body><div class="card">
  <h1>PIXELBRO // HOST LOCK</h1>
  <p class="sub">This Mac's Host proxy requires a local approval gesture before granting Host privileges. Background scripts and unauthenticated local tools are blocked.</p>
  <button id="approveBtn" class="btn btn-primary" type="button">Approve on this Mac</button>
  <div class="sep">or terminal unlock code</div>
  <form id="codeForm">
    <input id="codeInput" autocomplete="off" spellcheck="false" placeholder="XXXX-XXXX" maxlength="12" />
    <button id="codeBtn" class="btn btn-secondary" type="submit">Unlock with Terminal Code</button>
  </form>
  <p class="sub" style="margin:12px 0 0;font-size:12px">Run <code>./pixelbro.sh unlock</code> in Terminal to mint a single-use 2-minute code.</p>
  <div id="msg"></div>
</div>
<script>
const csrf = {json.dumps(csrf_token)};
const msg = document.getElementById("msg");
const approveBtn = document.getElementById("approveBtn");
const codeBtn = document.getElementById("codeBtn");
approveBtn.addEventListener("click", async () => {{
  approveBtn.disabled = true;
  msg.style.color = "#a4a4b8";
  msg.textContent = "Check the macOS dialog on your screen to approve this browser…";
  try {{
    const r = await fetch("/__host_approve", {{
      method: "POST", headers: {{"Content-Type": "application/json"}},
      body: JSON.stringify({{ csrf }})
    }});
    const d = await r.json().catch(() => ({{}}));
    if (r.ok && d.ok) {{ location.reload(); return; }}
    msg.style.color = "#ff6b86";
    msg.textContent = d.detail || "Approval denied or timed out.";
  }} catch (e) {{
    msg.style.color = "#ff6b86";
    msg.textContent = "Could not reach the local node.";
  }} finally {{ approveBtn.disabled = false; }}
}});
document.getElementById("codeForm").addEventListener("submit", async (ev) => {{
  ev.preventDefault();
  const code = document.getElementById("codeInput").value.trim();
  if (!code) return;
  codeBtn.disabled = true;
  try {{
    const r = await fetch("/__host_unlock", {{
      method: "POST", headers: {{"Content-Type": "application/json"}},
      body: JSON.stringify({{ code, csrf }})
    }});
    const d = await r.json().catch(() => ({{}}));
    if (r.ok && d.ok) {{ location.reload(); return; }}
    msg.style.color = "#ff6b86";
    msg.textContent = d.detail || "Invalid code.";
  }} catch (e) {{
    msg.style.color = "#ff6b86";
    msg.textContent = "Could not reach the local node.";
  }} finally {{ codeBtn.disabled = false; }}
}});
</script></body></html>"""


async def _macos_prompt_approve(ua_hint: str) -> bool:
    """Shows a native macOS GUI confirmation dialog requiring an explicit physical click on 'Approve Host Browser'."""
    if sys.platform != "darwin":
        return False
    safe_ua = re.sub(r'[^A-Za-z0-9 ._/()-]', '', (ua_hint or "Browser")[:60])
    script = (
        f'display dialog "A local browser ({safe_ua}) is requesting Host superuser access to PixelBro '
        f'at http://127.0.0.1:{HOST_PROXY_PORT}.\\n\\nOnly click Approve if YOU just opened PixelBro." '
        'with title "PixelBro Host Access" '
        'buttons {"Deny", "Approve Host Browser"} '
        'default button "Deny" cancel button "Deny" giving up after 30'
    )
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/osascript", "-e", script,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=35)
    except asyncio.TimeoutError:
        proc.kill()
        return False
    txt = out.decode("utf-8", "replace")
    return proc.returncode == 0 and "Approve Host Browser" in txt and "gave up:true" not in txt


async def _query_brain_busy(link: Dict[str, Any]) -> List[str]:
    """Queries the brain over the host-link ONLY for busy status (returns short status labels, zero private data)."""
    from .cluster import HOST_LINK_HEADER, sign_host_link

    client = _upstream()
    base = link["brain_url"]

    async def _get_json(path: str) -> Any:
        hdrs = {
            "User-Agent": "Mozilla/5.0 (Macintosh)",
            "Host": f"127.0.0.1:{HOST_PROXY_PORT}",
            HOST_LINK_HEADER: sign_host_link(link["secret"], "GET", path),
        }
        r = await client.get(base + path, headers=hdrs, timeout=15.0)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code} on {path}")
        return r.json()

    why: List[str] = []
    jobs = (await _get_json("/api/v1/jobs")).get("jobs", [])
    if any(j.get("status") in ("working", "queued") for j in jobs):
        why.append("job running")
    if ((await _get_json("/api/v1/elevation?brief=1")).get("status") or {}).get("running"):
        why.append("elevation running")
    try:
        if (await _get_json("/api/v1/studio")).get("running"):
            why.append("studio creating")
    except Exception:
        pass
    bus = str((await _get_json("/api/v1/telemetry")).get("bus_state", ""))
    if bus and bus != "IDLE" and not bus.endswith("_READY"):
        why.append(f"reply in progress ({bus})")
    chats = await _get_json("/api/v1/chats")
    chats = chats.get("chats", chats) if isinstance(chats, dict) else chats
    now = time.time()
    if any(c.get("is_ephemeral") and now - float(c.get("updated_at") or 0) < 900 for c in chats):
        why.append("private chat active")
    return why


def _host_is_local(host_header: str) -> bool:
    raw = (host_header or "").strip().lower()
    name = raw[1:].split("]")[0] if raw.startswith("[") else raw.split(":")[0]
    if name in ("localhost", "127.0.0.1", "::1"):
        return True
    if name.endswith(".localhost"):
        return True
    try:
        return name == socket.gethostname().strip().lower()
    except Exception:
        return False


def _local_request(scope: Dict[str, Any], headers: Any) -> Tuple[bool, str]:
    """The same rules the server has always used for the Host (backend/main.py `_is_physical_host`)."""
    peer = ((scope.get("client") or ("", 0))[0] or "")
    if peer not in _LOOPBACK:
        return False, "not from this Mac"
    if any(headers.get(h) for h in _PROXY_HEADERS):
        return False, "forwarded request"
    if _MOBILE_UA_RE.search(headers.get("user-agent", "")):
        return False, "mobile browser"
    if not _host_is_local(headers.get("host", "")):
        return False, "not addressed to this Mac"
    return True, ""


def _target(scope: Dict[str, Any]) -> str:
    raw = scope.get("raw_path") or scope.get("path", "").encode()
    target = raw.decode("latin-1") if isinstance(raw, bytes) else str(raw)
    qs = scope.get("query_string") or b""
    return target + ("?" + qs.decode("latin-1") if qs else "")


_NOT_LINKED = ("<!doctype html><meta charset=utf-8><title>PixelBro</title><body style='font:16px system-ui;padding:40px'>"
               "<h2>PixelBro runs on your server now</h2><p>This Mac is a model node, but it isn't linked to the server "
               "yet. Pair it from the server (Settings › Mac node) with the code from "
               "<code>python -m backend.node_server status</code>.</p>")
_proxy_client: Dict[str, httpx.AsyncClient] = {}


def _upstream() -> httpx.AsyncClient:
    c = _proxy_client.get("c")
    if c is None:
        c = _proxy_client["c"] = httpx.AsyncClient(timeout=httpx.Timeout(None, connect=10.0), follow_redirects=False,
                                                   limits=httpx.Limits(max_connections=200, max_keepalive_connections=40))
    return c


async def host_proxy(scope: Dict[str, Any], receive: Any, send: Any) -> None:
    global _approve_last_at
    from .cluster import HOST_LINK_HEADER, sign_host_link

    if scope["type"] == "lifespan":
        while True:
            msg = await receive()
            if msg["type"] == "lifespan.startup":
                load_host_access()
                await send({"type": "lifespan.startup.complete"})
            elif msg["type"] == "lifespan.shutdown":
                if "c" in _proxy_client:
                    await _proxy_client.pop("c").aclose()
                await send({"type": "lifespan.shutdown.complete"})
                return
    if scope["type"] == "websocket":
        await _proxy_ws(scope, receive, send)
        return
    request = Request(scope, receive)
    ok, why = _local_request(scope, request.headers)
    if not ok:
        await JSONResponse(status_code=403, content={"detail": f"This address only serves this Mac's own browser ({why})."})(scope, receive, send)
        return
    path = request.url.path
    link = load_link()

    # 1. Read-only health check (no user data, no host-link signing): used by `pixelbro status`
    if path == "/__host_health" and request.method == "GET":
        reachable = False
        if link:
            try:
                r = await _upstream().get(link["brain_url"] + "/api/v1/session-context",
                                          headers={"User-Agent": "PixelBroNodeHealth"}, timeout=4.0)
                reachable = r.status_code in (200, 401, 403)
            except httpx.HTTPError:
                reachable = False
        await JSONResponse({"ok": True, "linked": bool(link), "brain_reachable": reachable},
                           headers={"Cache-Control": "no-store"})(scope, receive, send)
        return

    # 2. Local CLI busy-check (requires 0600 `cli_token` outside the repo; returns busy reasons only, zero user data)
    if path == "/__host_busy" and request.method == "GET":
        if not _cli_auth_ok(request.headers):
            await JSONResponse(status_code=401, content={"detail": "Local CLI authorization required."})(scope, receive, send)
            return
        if not link:
            await JSONResponse(status_code=503, content={"detail": "Mac node is not linked to the server."})(scope, receive, send)
            return
        try:
            busy = await _query_brain_busy(link)
            await JSONResponse({"ok": True, "busy": busy}, headers={"Cache-Control": "no-store"})(scope, receive, send)
        except Exception as exc:
            print(f"[node] Could not query brain status: {exc}", flush=True)
            await JSONResponse(status_code=502, content={"detail": "Could not query brain status."})(scope, receive, send)
        return

    # 3. Cross-origin / CSRF protection on mutating requests to the local Host proxy
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and not _proxy_same_origin(request.headers):
        await JSONResponse(status_code=403, content={"detail": "Cross-origin request blocked by Host proxy."})(scope, receive, send)
        return

    # 4. Interactive macOS GUI confirmation to unlock a local browser session
    if path == "/__host_approve" and request.method == "POST":
        try:
            data = json.loads((await request.body()) or b"{}")
        except ValueError:
            data = {}
        if not _check_gate_csrf(str(data.get("csrf") or "")):
            await JSONResponse(status_code=403, content={"detail": "Unlock page expired — reload and try again."})(scope, receive, send)
            return
        now = time.time()
        if _approve_lock.locked() or now - _approve_last_at < 12.0:
            await JSONResponse(status_code=429, content={"detail": "An approval prompt is already active or cooling down. Wait a few seconds."})(scope, receive, send)
            return
        async with _approve_lock:
            _approve_last_at = time.time()
            approved = await _macos_prompt_approve(request.headers.get("user-agent", "Browser"))
        if not approved:
            await JSONResponse(status_code=403, content={"detail": "Host browser approval was denied or timed out."})(scope, receive, send)
            return
        cookie_val = _mint_host_session_cookie()
        resp = JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})
        resp.set_cookie(HOST_SESSION_COOKIE, cookie_val, max_age=HOST_SESSION_TTL_SEC, path="/", httponly=True, samesite="strict")
        await resp(scope, receive, send)
        return

    # 5. Single-use Terminal unlock code (`./pixelbro.sh unlock`)
    if path == "/__host_unlock" and request.method == "POST":
        try:
            data = json.loads((await request.body()) or b"{}")
        except ValueError:
            data = {}
        if not _check_gate_csrf(str(data.get("csrf") or "")):
            await JSONResponse(status_code=403, content={"detail": "Unlock page expired — reload and try again."})(scope, receive, send)
            return
        ok_code, err_msg = _verify_host_unlock_code(str(data.get("code") or ""))
        if not ok_code:
            await JSONResponse(status_code=403, content={"detail": err_msg})(scope, receive, send)
            return
        cookie_val = _mint_host_session_cookie()
        resp = JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})
        resp.set_cookie(HOST_SESSION_COOKIE, cookie_val, max_age=HOST_SESSION_TTL_SEC, path="/", httponly=True, samesite="strict")
        await resp(scope, receive, send)
        return

    # 6. Lock / revoke all Host browser sessions
    if path == "/__host_lock" and request.method == "POST":
        if not (_host_session_ok(request.headers.get("cookie", "")) or _cli_auth_ok(request.headers)):
            await JSONResponse(status_code=401, content={"detail": "Not unlocked."})(scope, receive, send)
            return
        lock_host_sessions()
        resp = JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})
        resp.delete_cookie(HOST_SESSION_COOKIE, path="/")
        await resp(scope, receive, send)
        return

    # 7. Require an unlocked Host browser session before EVER signing `x-pixelbro-host-link`
    if not _host_session_ok(request.headers.get("cookie", "")):
        if request.method == "GET" and path == "/" and "text/html" in (request.headers.get("accept") or "").lower():
            html = _render_host_unlock_gate(_make_gate_csrf())
            await Response(
                html, status_code=200, media_type="text/html",
                headers={
                    "Cache-Control": "no-store, no-cache, must-revalidate",
                    "X-Frame-Options": "DENY",
                    "X-Content-Type-Options": "nosniff",
                    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'",
                },
            )(scope, receive, send)
            return
        await JSONResponse(
            status_code=401,
            headers={"Cache-Control": "no-store"},
            content={"detail": "Host browser session is locked. Open http://127.0.0.1:6969 in your browser to unlock."},
        )(scope, receive, send)
        return

    if not link:
        await Response(_NOT_LINKED, status_code=503, media_type="text/html")(scope, receive, send)
        return
    target = _target(scope)
    headers = []
    for k_b, v_b in request.headers.raw:
        kl = k_b.decode("latin-1").lower()
        if kl in _HOP or kl in (HOST_LINK_HEADER, HOST_AUTH_HEADER):
            continue
        if kl == "cookie":
            cleaned_cookie = _strip_cookies(v_b.decode("latin-1"), {HOST_SESSION_COOKIE})
            if cleaned_cookie:
                headers.append(("cookie", cleaned_cookie))
            continue
        headers.append((k_b.decode("latin-1"), v_b.decode("latin-1")))
    headers.append((HOST_LINK_HEADER, sign_host_link(link["secret"], request.method, target)))
    client = _upstream()
    # Only a request that really has a body streams one: an empty DELETE/POST must not become an empty chunked
    # upload (the server refuses a body without a length)
    has_body = (request.method not in ("GET", "HEAD", "OPTIONS")
                and (int(request.headers.get("content-length") or 0) > 0 or "chunked" in request.headers.get("transfer-encoding", "").lower()))
    try:
        up = await client.send(client.build_request(request.method, link["brain_url"] + target, headers=headers,
                                                    content=request.stream() if has_body else None), stream=True)
    except httpx.HTTPError as exc:
        await Response(f"<!doctype html><meta charset=utf-8><body style='font:16px system-ui;padding:40px'><h2>Can't reach "
                       f"the PixelBro server</h2><p>{type(exc).__name__}: is Tailscale connected on this Mac and on the "
                       f"server?</p>", status_code=502, media_type="text/html")(scope, receive, send)
        return

    async def body() -> AsyncIterator[bytes]:
        async for chunk in up.aiter_raw():
            yield chunk

    resp = StreamingResponse(body(), status_code=up.status_code, background=BackgroundTask(up.aclose))
    resp.raw_headers = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in up.headers.multi_items()
                        if k.lower() not in _HOP]
    await resp(scope, receive, send)


async def _proxy_ws(scope: Dict[str, Any], receive: Any, send: Any) -> None:
    from websockets.asyncio.client import connect

    from .cluster import HOST_LINK_HEADER, sign_host_link

    ws = WebSocket(scope, receive, send)
    ok, why = _local_request(scope, ws.headers)
    if ok and not _proxy_same_origin(ws.headers):
        ok = False
    if ok and not _host_session_ok(ws.headers.get("cookie", "")):
        ok = False
    link = load_link()
    if not ok or not link:
        await ws.close(code=1008)
        return
    target = _target(scope)
    up_base = link["brain_url"].replace("http://", "ws://", 1)
    try:
        upstream = await connect(up_base + target, origin=link["brain_url"], max_size=1 << 20, compression=None,
                                 additional_headers=[(HOST_LINK_HEADER, sign_host_link(link["secret"], "GET", target))],
                                 user_agent_header=ws.headers.get("user-agent", "PixelBro Mac node")[:300],
                                 open_timeout=10, proxy=None)
    except Exception as exc:
        print(f"[node] WebSocket to the server failed: {exc!r}", flush=True)
        await ws.close(code=1011)
        return
    await ws.accept()

    async def down() -> None:
        async for msg in upstream:
            if isinstance(msg, bytes):
                await ws.send_bytes(msg)
            else:
                await ws.send_text(msg)

    async def up() -> None:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                return
            if msg.get("text") is not None:
                await upstream.send(msg["text"])
            elif msg.get("bytes") is not None:
                await upstream.send(msg["bytes"])

    tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        for t in tasks:
            t.cancel()
        await upstream.close()
        try:
            await ws.close()
        except Exception:
            pass


# ------------------------------------------------------------------ running it
async def serve(bind: str, port: int, proxy_port: int) -> None:
    import uvicorn

    init()
    servers = []
    cfg = uvicorn.Config(app, host=bind, port=port, ssl_certfile=str(CERT_PATH), ssl_keyfile=str(KEY_PATH),
                         ssl_ciphers="ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305",
                         server_header=False, timeout_keep_alive=10, log_level="warning", limit_concurrency=64,
                         timeout_graceful_shutdown=5)
    cfg.load()
    ctx = cfg.ssl
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if BRAIN_CERT_PATH.exists():
        ctx.load_verify_locations(cadata=BRAIN_CERT_PATH.read_text(encoding="ascii"))
        ctx.verify_mode = ssl.CERT_REQUIRED
    else:
        ctx.verify_mode = ssl.CERT_NONE  # until a server pairs and registers its certificate (/v1/client-cert)
    tls["ctx"] = ctx
    servers.append(uvicorn.Server(cfg))
    if proxy_port:
        in_use = False
        with socket.socket() as s:
            in_use = s.connect_ex(("127.0.0.1", proxy_port)) == 0
        if in_use:
            print(f"[node] 127.0.0.1:{proxy_port} is taken (is the old PixelBro server still running?): no Host proxy.", flush=True)
        else:
            servers.append(uvicorn.Server(uvicorn.Config(host_proxy, host="127.0.0.1", port=proxy_port, lifespan="on",
                                                         server_header=False, log_level="warning", ws_max_size=65536,
                                                         timeout_graceful_shutdown=5)))
    print("========================================================")
    print(f"  PixelBro Mac node {VERSION}")
    print(f"  Job API for the server:  https://{bind}:{port}")
    print(f"  Pairing code:            {pretty_code(load_config()['token'])}" if not BRAIN_CERT_PATH.exists()
          else "  Linked to a server (make a new code with init --new-code to re-pair)")
    print(f"  Certificate:             {fingerprint()}")
    if len(servers) > 1:
        print(f"  Host proxy:              http://127.0.0.1:{proxy_port} -> {load_link().get('brain_url') or '(not linked yet)'}")
    print("========================================================", flush=True)
    await asyncio.gather(*(s.serve() for s in servers))


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m backend.node_server")
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init")
    i.add_argument("--new-code", action="store_true", help="a new pairing code (also unlinks the current server)")
    i.add_argument("--new-cert", action="store_true", help="regenerate this node's TLS key and certificate")
    i.add_argument("--name", default="")
    sub.add_parser("status")
    sub.add_parser("unlock", help="generate a single-use 2-minute unlock code for the local Host browser proxy")
    sub.add_parser("lock", help="lock all Host browser sessions on this Mac immediately")
    j = sub.add_parser("join", help="join the Pixel Network with a one-time token from PixelBro's server")
    j.add_argument("--brain", required=True, help="the server's Tailscale address, like http://100.64.0.10:6969")
    j.add_argument("--token", required=True)
    r = sub.add_parser("run")
    r.add_argument("--bind", default="", help="address to serve the job API on (default: this Mac's Tailscale IP)")
    r.add_argument("--port", type=int, default=PORT)
    r.add_argument("--host-proxy-port", type=int, default=HOST_PROXY_PORT, help="0 = no Host proxy")
    a = ap.parse_args()
    if a.cmd == "init":
        cfg = init(a.new_code, new_cert=a.new_cert)
        if a.name:
            cfg["name"] = a.name[:40]
            _write_private(CONFIG_PATH, json.dumps(cfg, indent=1))
        print(f"Node state dir: {NODE_DIR}\nPairing code: {pretty_code(cfg['token'])}\nCertificate:  {fingerprint()}")
    elif a.cmd == "unlock":
        code = create_host_unlock_code()
        print(f"Host browser unlock code (valid 2 minutes, single-use): {code}")
        print(f"Enter it at http://127.0.0.1:{HOST_PROXY_PORT}")
    elif a.cmd == "lock":
        lock_host_sessions()
        print("All Host browser sessions on this Mac have been locked.")
    elif a.cmd == "join":
        cfg = init()
        ip = tailnet_ip()
        if not ip:
            sys.exit("Tailscale isn't connected on this Mac.")
        body = {"token": a.token, "kind": "mac", "address": f"{ip}:{PORT}", "code": cfg["token"], "name": cfg.get("name") or "Mac"}
        try:
            r = httpx.post(a.brain.rstrip("/") + "/api/v1/network/join", json=body, timeout=90)
        except httpx.HTTPError as exc:
            sys.exit(f"Couldn't reach PixelBro's server: {exc}")
        print(r.text)
        sys.exit(0 if r.status_code == 200 else 1)
    elif a.cmd == "status":
        cfg = load_config()
        print(json.dumps({"initialized": bool(cfg.get("token")), "name": cfg.get("name"),
                          "code": pretty_code(cfg["token"]) if cfg.get("token") and not BRAIN_CERT_PATH.exists() else "(linked)",
                          "linked_to_server": BRAIN_CERT_PATH.exists(), "host_link": load_link().get("brain_url", ""),
                          "tailscale_ip": tailnet_ip(), "fingerprint": fingerprint() if CERT_PATH.exists() else ""}, indent=1))
    else:
        bind = a.bind or tailnet_ip()
        if not bind:
            sys.exit("Tailscale isn't up on this Mac (no 100.x address). Start Tailscale, or pass --bind.")
        asyncio.run(serve(bind, a.port, a.host_proxy_port))


if __name__ == "__main__":
    main()
