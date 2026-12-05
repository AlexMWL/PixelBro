"""
The Legion: a Windows PC with an NVIDIA GPU (see legion_worker/) that takes generation jobs off the Mac.

Roles it can take (each switched on in Settings › Legion GPU helper):
  diffusion  images                       music      songs and movie scores
  coding     the coding specialist        reasoning  the deep-reasoning specialist
  standby    chat replies while the Mac's main model is unloaded for a heavy task
Video and movies stay on the Mac (its LTX engine is Apple-only). A job only goes to the Legion when it's paired,
online, not paused and has what the job needs; if it drops out, the Mac does the job itself. Jobs from private
chats stay on the Mac unless the Host allows otherwise.

Security: the worker serves HTTPS with its own certificate, which is pinned here at pairing (after the worker
proves it knows the pairing code, see `pair`); every request carries the code. The address must be on the local
network. The settings live in their own Host-only record, not in the admin-editable settings.
"""

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import time
from typing import Any, Callable, Dict, Optional, Tuple

import httpx

from .database import GENERATED_AUDIO_DIR, GENERATED_DIR, get_conn

SETTINGS_KEY = "legion"
DEFAULT_PORT = 6971
ROLES = ("diffusion", "music", "coding", "reasoning", "standby")
LLM_ROLES = ("coding", "reasoning", "standby")
# Fit fully in an 8 GB card (the Mac's own 14-30B specialists would spill into the PC's RAM and crawl)
DEFAULT_MODELS = {"coding": "qwen2.5-coder:7b", "reasoning": "deepseek-r1:8b", "standby": "qwen2.5:7b-instruct"}
HEALTH_TTL_SEC = 15.0
OFFLINE_TTL_SEC = 30.0  # a PC that's off is re-checked less often, so jobs don't keep waiting on a timeout
MAX_IMAGE_BYTES = 40 * 1024 * 1024
MAX_AUDIO_BYTES = 400 * 1024 * 1024
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,119}$")

# Remote jobs queue among themselves; they never wait for the Mac's heavy-task lock
lock = asyncio.Lock()
_health: Dict[str, Any] = {"at": 0.0, "data": None, "error": ""}
_ctx_cache: Dict[str, ssl.SSLContext] = {}


class LegionError(Exception):
    pass


# ------------------------------------------------------------------ settings (Host-only record)
def _defaults() -> Dict[str, Any]:
    return {"url": "", "token": "", "cert_pem": "", "name": "", "paired_at": 0,
            "roles": {r: True for r in ROLES}, "models": dict(DEFAULT_MODELS), "allow_private": False}


def get_config() -> Dict[str, Any]:
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (SETTINGS_KEY,)).fetchone()
    conn.close()
    cfg = _defaults()
    if row:
        try:
            saved = json.loads(row["value"])
            cfg.update({k: v for k, v in saved.items() if k in cfg})
        except (TypeError, ValueError):
            pass
    cfg["roles"] = {r: bool((cfg.get("roles") or {}).get(r, True)) for r in ROLES}
    models = cfg.get("models") or {}
    cfg["models"] = {r: (models.get(r) if _MODEL_RE.fullmatch(str(models.get(r) or "")) else DEFAULT_MODELS[r]) for r in LLM_ROLES}
    return cfg


def _save(cfg: Dict[str, Any]) -> None:
    conn = get_conn()
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (SETTINGS_KEY, json.dumps(cfg)))
    conn.commit()
    conn.close()
    _health.update(at=0.0, data=None, error="")
    _ctx_cache.clear()


def paired(cfg: Optional[Dict[str, Any]] = None) -> bool:
    cfg = cfg or get_config()
    return bool(cfg.get("url") and cfg.get("token") and cfg.get("cert_pem"))


def update_preferences(roles: Dict[str, Any], models: Dict[str, Any], allow_private: Optional[bool] = None) -> Dict[str, Any]:
    cfg = get_config()
    for r in ROLES:
        if r in (roles or {}):
            cfg["roles"][r] = bool(roles[r])
    for r in LLM_ROLES:
        m = str((models or {}).get(r) or "").strip()
        if m:
            if not _MODEL_RE.fullmatch(m):
                raise LegionError(f"'{m}' isn't a valid model name.")
            cfg["models"][r] = m
    if allow_private is not None:
        cfg["allow_private"] = bool(allow_private)
    _save(cfg)
    return cfg


def unpair() -> None:
    _save(_defaults())


# ------------------------------------------------------------------ address and pairing
def normalize_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def _is_private(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return (a.is_private or a.is_link_local) and not a.is_loopback and not a.is_multicast and not a.is_unspecified


def parse_address(address: str) -> str:
    """'192.168.1.40', '192.168.1.40:6971', 'legion.local' or 'https://…' -> https://host:port, on the local network only."""
    raw = (address or "").strip()
    raw = re.sub(r"^https?://", "", raw, flags=re.IGNORECASE).rstrip("/")
    m = re.fullmatch(r"(\[[0-9a-fA-F:]+\]|[A-Za-z0-9.\-]+)(?::(\d{2,5}))?", raw)
    if not m:
        raise LegionError("Enter the PC's address, like 192.168.1.40 (shown at the end of setup on the PC).")
    host, port = m.group(1), int(m.group(2) or DEFAULT_PORT)
    if not 1024 <= port <= 65535:
        raise LegionError("The port must be between 1024 and 65535.")
    bare = host.strip("[]")
    try:
        ipaddress.ip_address(bare)
        is_ip = True
    except ValueError:
        is_ip = False
    if is_ip:
        if not _is_private(bare):
            raise LegionError("That address isn't on your local network.")
    else:
        try:
            resolved = {i[4][0] for i in socket.getaddrinfo(bare, port, proto=socket.IPPROTO_TCP)}
        except OSError:
            raise LegionError(f"Couldn't find '{bare}' on the network. Try its IP address instead.")
        if not resolved or not all(_is_private(ip) for ip in resolved):
            raise LegionError("That name doesn't point to a device on your local network.")
    return f"https://{host}:{port}"


def _peer_cert(response: httpx.Response) -> Optional[bytes]:
    try:
        stream = response.extensions.get("network_stream")
        obj = stream.get_extra_info("ssl_object") if stream else None
        return obj.getpeercert(binary_form=True) if obj else None
    except Exception:
        return None


async def pair(address: str, code: str) -> Dict[str, Any]:
    """Pairs with the worker. The connection starts unverified only to learn the worker's certificate; it's trusted
    only if the worker proves it knows the pairing code, with a proof bound to that exact certificate. The code is
    never sent until then."""
    url = parse_address(address)
    token = normalize_code(code)
    if len(token) < 20:
        raise LegionError("That pairing code is too short. It's the 8 groups of letters and numbers shown on the PC.")
    nonce = secrets.token_hex(32)
    probe = ssl.create_default_context()
    probe.check_hostname = False
    probe.verify_mode = ssl.CERT_NONE
    try:
        async with httpx.AsyncClient(verify=probe, timeout=10.0) as c:
            async with c.stream("POST", f"{url}/pair", json={"nonce": nonce}) as r:
                der = _peer_cert(r)
                body = await r.aread()
                status = r.status_code
    except httpx.HTTPError as exc:
        raise LegionError(f"Couldn't reach the PC at {url}: is the worker running, and is the PC on the same network? ({exc})")
    if status == 429:
        raise LegionError("Too many pairing attempts. Wait a minute and try again.")
    if status != 200 or not der:
        raise LegionError(f"The PC answered unexpectedly (HTTP {status}). Is that the PixelBro worker?")
    try:
        data = json.loads(body)
    except ValueError:
        raise LegionError("The PC's answer wasn't understood.")
    expected = hmac.new(token.encode(), bytes.fromhex(nonce) + hashlib.sha256(der).digest(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, str(data.get("proof") or "")):
        raise LegionError("The pairing code doesn't match the one shown on the PC.")
    cfg = get_config()
    cfg.update(url=url, token=token, cert_pem=ssl.DER_cert_to_PEM_cert(der), name=str(data.get("name") or "Legion")[:40],
               paired_at=int(time.time()))
    _save(cfg)
    health = await status_snapshot(refresh=True)
    if not health.get("online"):
        unpair()
        raise LegionError(f"Paired, but the PC refused the code afterwards: {health.get('error') or 'unknown error'}")
    return health


# ------------------------------------------------------------------ talking to it
def _ssl_context(pem: str) -> ssl.SSLContext:
    key = hashlib.sha256(pem.encode()).hexdigest()
    ctx = _ctx_cache.get(key)
    if ctx is None:
        ctx = ssl.create_default_context(cadata=pem)
        ctx.check_hostname = False  # the pinned certificate itself is the identity, whatever address it's reached at
        _ctx_cache[key] = ctx
    return ctx


def client_kwargs(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = cfg or get_config()
    return {"verify": _ssl_context(cfg["cert_pem"]), "headers": {"Authorization": f"Bearer {cfg['token']}"}}


def client(timeout: Any = 20.0, cfg: Optional[Dict[str, Any]] = None) -> httpx.AsyncClient:
    cfg = cfg or get_config()
    return httpx.AsyncClient(base_url=cfg["url"], timeout=timeout, **client_kwargs(cfg))


def ollama_base(cfg: Optional[Dict[str, Any]] = None) -> str:
    return (cfg or get_config())["url"] + "/ollama"


async def status_snapshot(refresh: bool = False) -> Dict[str, Any]:
    """{paired, online, name, url, paused, gpu, busy, models, …} (cached for a few seconds)."""
    cfg = get_config()
    base = {"paired": paired(cfg), "url": cfg.get("url", ""), "name": cfg.get("name") or "Legion",
            "roles": cfg["roles"], "models": cfg["models"], "allow_private": cfg["allow_private"], "online": False}
    if not base["paired"]:
        return base
    now = time.time()
    ttl = HEALTH_TTL_SEC if _health["data"] else OFFLINE_TTL_SEC
    if refresh or now - _health["at"] > ttl:
        try:
            async with client(timeout=httpx.Timeout(6.0, connect=2.5), cfg=cfg) as c:
                r = await c.get("/v1/health")
            if r.status_code == 200:
                _health.update(at=now, data=r.json(), error="")
            else:
                detail = ""
                try:
                    detail = r.json().get("detail", "")
                except ValueError:
                    pass
                _health.update(at=now, data=None, error=detail or f"HTTP {r.status_code}")
        except httpx.HTTPError as exc:
            _health.update(at=now, data=None, error=_friendly(exc))
    data = _health["data"]
    if not data:
        return {**base, "error": _health["error"] or "Not reachable"}
    return {**base, "online": True, "health": data, "paused": bool(data.get("paused"))}


def _friendly(exc: Exception) -> str:
    text = str(exc) or type(exc).__name__
    if "CERTIFICATE_VERIFY_FAILED" in text or "certificate" in text.lower():
        return "The PC's certificate changed (was the worker reinstalled?). Pair it again."
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return "Offline (the PC is off, asleep, or the worker isn't running)"
    return text[:200]


def _model_installed(name: str, models: list) -> bool:
    def norm(n: str) -> str:
        return n if ":" in n else f"{n}:latest"
    have = {norm(str(m.get("name") or "")) for m in models if isinstance(m, dict)}
    return norm(name) in have


async def ready_for(role: str, private: bool = False, model_id: str = "") -> bool:
    """Should this job go to the Legion right now? `model_id`: for images, the Mac's image model (the Legion must
    have it)."""
    if role not in ROLES:
        return False
    cfg = get_config()
    if not paired(cfg) or not cfg["roles"].get(role) or (private and not cfg.get("allow_private")):
        return False
    snap = await status_snapshot()
    h = snap.get("health") or {}
    if not snap.get("online") or snap.get("paused"):
        return False
    if role == "diffusion":
        img = h.get("image") or {}
        return bool(img.get("ready")) and (not model_id or model_id in (img.get("models") or []))
    if role == "music":
        return bool((h.get("music") or {}).get("ready"))
    ol = h.get("ollama") or {}
    return bool(ol.get("ready")) and _model_installed(cfg["models"][role], ol.get("models") or [])


def slot_cfg(role: str, base: Dict[str, Any]) -> Dict[str, Any]:
    """The Mac's slot settings with the Legion's model for text roles, marked so runtime_manager routes the call."""
    cfg = get_config()
    out = {**base, "_legion": True}
    if role in LLM_ROLES:
        out["model_id"] = cfg["models"][role]
        out["provider"] = "ollama"
        # Context that fits beside a 7-8B model in 8 GB of VRAM
        out["ctx_size"] = min(int(base.get("ctx_size") or 8192), 16384)
    return out


def device_name() -> str:
    return get_config().get("name") or "Legion"


def _unreachable(error: str) -> Dict[str, Any]:
    return {"ok": False, "error": error, "legion_unreachable": True}


async def _run_job(path: str, body: Dict[str, Any], on_event: Callable[[Dict[str, Any]], Any],
                   timeout_sec: float) -> Tuple[Dict[str, Any], Optional[bytes]]:
    """Posts a job, follows its NDJSON events, and fetches the result. Returns (final event, result bytes)."""
    cfg = get_config()
    started = time.time()
    done: Dict[str, Any] = {}
    try:
        async with client(timeout=httpx.Timeout(60.0, connect=8.0), cfg=cfg) as c:
            async with c.stream("POST", path, json=body) as r:
                if r.status_code == 503:
                    return _unreachable("The Legion is paused."), None
                if r.status_code != 200:
                    text = (await r.aread()).decode("utf-8", "replace")[:300]
                    return {"ok": False, "error": f"The Legion refused the job (HTTP {r.status_code}): {text}"}, None
                async for line in r.aiter_lines():
                    if time.time() - started > timeout_sec:
                        return {"ok": False, "error": "The Legion took too long."}, None
                    if not line.strip():
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    kind = ev.get("event")
                    if kind == "done":
                        done = ev
                        break
                    if kind == "error":
                        return {"ok": False, "error": f"On the Legion: {ev.get('error')}"}, None
                    if kind != "ping":
                        res = on_event(ev)
                        if hasattr(res, "__await__"):
                            await res
            if not done.get("result"):
                return _unreachable("The Legion stopped before finishing."), None
            limit = MAX_IMAGE_BYTES if path.endswith("image") else MAX_AUDIO_BYTES
            got = await c.get(f"/v1/results/{done['result']}", timeout=httpx.Timeout(300.0, connect=8.0))
            if got.status_code != 200 or len(got.content) > limit:
                return {"ok": False, "error": f"Couldn't fetch the result from the Legion (HTTP {got.status_code})."}, None
            return {"ok": True, **done}, got.content
    except httpx.HTTPError as exc:
        return _unreachable(_friendly(exc)), None


async def generate_image(slot: Dict[str, Any], prompt: str, negative_prompt: str = "",
                         on_preview: Optional[Callable[[str, Dict[str, Any]], Any]] = None) -> Dict[str, Any]:
    """Same result shape as RuntimeManager.generate_image (the image lands in static/generated/)."""
    filename = f"pixelbro_gen_{int(time.time() * 1000)}_{secrets.token_urlsafe(9).replace('-', 'x').replace('_', 'y')}.png"
    draft = GENERATED_DIR / filename.replace(".png", "_draft.jpg")
    want_draft = on_preview is not None and slot.get("draft_preview", True)

    async def on_event(ev: Dict[str, Any]) -> None:
        if ev.get("event") == "draft" and want_draft and ev.get("jpeg"):
            try:
                tmp = draft.with_name(draft.name + ".tmp")
                tmp.write_bytes(base64.b64decode(ev["jpeg"]))
                os.replace(tmp, draft)
                os.chmod(draft, 0o644)
                res = on_preview(f"/static/generated/{draft.name}", {"step": ev.get("step"), "steps": ev.get("steps")})
                if hasattr(res, "__await__"):
                    await res
            except Exception:
                pass

    body = {"model_id": slot.get("model_id"), "prompt": prompt, "negative_prompt": negative_prompt,
            "steps": int(slot.get("steps", 4)), "guidance_scale": float(slot.get("guidance_scale", 0.0)),
            "width": int(slot.get("width", 768)), "height": int(slot.get("height", 768)),
            "seed": int(slot.get("seed", -1)), "draft": bool(want_draft)}
    t0 = time.time()
    try:
        final, data = await _run_job("/v1/image", body, on_event, timeout_sec=15 * 60)
    finally:
        draft.unlink(missing_ok=True)
    if not final.get("ok"):
        return final
    if not data or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return {"ok": False, "error": "The Legion sent back something that isn't a PNG image."}
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    out = GENERATED_DIR / filename
    out.write_bytes(data)
    os.chmod(out, 0o644)
    return {"ok": True, "engine": "legion", "device": device_name(), "image_url": f"/static/generated/{filename}",
            "model_id": slot.get("model_id"), "elapsed_sec": round(time.time() - t0, 2), "output_path": str(out)}


async def generate_music(slot: Dict[str, Any], caption: str, lyrics: str, duration_sec: int,
                         on_stage: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]:
    """Same result shape as MusicEngine.generate (the song lands in static/generated_audio/ as AAC)."""
    from .music import MusicEngine

    async def on_event(ev: Dict[str, Any]) -> None:
        if ev.get("event") == "stage" and on_stage:
            res = on_stage(str(ev.get("stage") or ""))
            if hasattr(res, "__await__"):
                await res

    opts = {k: slot.get(k) for k in ("inference_steps", "guidance_scale", "seed", "vocal_language", "infer_method",
                                     "bpm", "key_scale", "time_signature", "thinking") if slot.get(k) not in (None, "")}
    body = {"caption": caption, "lyrics": lyrics, "duration_sec": int(duration_sec),
            "model_id": slot.get("model_id", "acestep-v15-turbo"), "options": opts}
    t0 = time.time()
    final, data = await _run_job("/v1/music", body, on_event, timeout_sec=40 * 60)
    if not final.get("ok"):
        return final
    if not data or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return {"ok": False, "error": "The Legion sent back something that isn't a WAV file."}
    GENERATED_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    stem = f"pixelbro_song_{int(time.time() * 1000)}_{secrets.token_urlsafe(9).replace('-', 'x').replace('_', 'y')}"
    wav = GENERATED_AUDIO_DIR / f"{stem}.wav.tmp"
    wav.write_bytes(data)
    filename = await asyncio.to_thread(MusicEngine._to_aac, wav, GENERATED_AUDIO_DIR / f"{stem}.m4a")
    if not filename:
        return {"ok": False, "error": "Couldn't convert the Legion's song to AAC."}
    return {"ok": True, "filename": filename, "audio_url": f"/static/generated_audio/{filename}",
            "elapsed_sec": round(time.time() - t0, 1), "device": device_name()}
