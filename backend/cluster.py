"""
PixelBro split across machines: the *brain* on a server (a CPU-only VPS), the models on the owner's own computers.

    VPS (PIXELBRO_ROLE=brain)          the web app, the database, every chat, the orchestrator that decides what to
                                       do; it runs no models. Your configured public domain points here.
    Mac  (backend/node_server.py)      the "Mac node": main chat model (Ollama), vision, pictures, songs and video
                                       (LTX, Apple-only), behind the same job API the Legion worker speaks.
    Legion (legion_worker/)            unchanged: pictures, songs and the smaller chat specialists.

The brain reaches both over Tailscale (100.x.y.z addresses: WireGuard-encrypted, only the owner's machines). On top
of that, the Mac node is paired like the Legion: the brain pins the node's own certificate after the node proves it
knows its pairing code, every request carries that code, and the node then locks itself to the brain's client
certificate (certs/legion_client.*, the same identity the Legion already trusts).

The Host. Until now "the Host" meant a browser on the Mac itself (loopback). With the brain on a server, the Mac node
also listens on 127.0.0.1:6969 and forwards the Mac's own requests to the brain, signing each one with a secret the
two share (the *host link*). The brain treats a request as the Host's only when it arrives on its tailnet listener,
from the paired Mac's tailnet address, with a fresh valid signature, and passes the usual checks (no proxy headers,
desktop browser, local Host header, same origin for WebSockets). The node signs only requests that are themselves
local to the Mac by the same rules. So nothing changes for the owner: the Mac's browser at http://127.0.0.1:6969 is
still the Host, and nothing on the internet can become it.

Settings live in their own Host-only record (`settings` key "mac_node"); the host-link secret lives in
certs/host_link.key (0600), never in the database or its backups.
"""

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import ssl
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlparse

import httpx

from . import legion
from .database import GENERATED_VIDEO_DIR, get_conn

ROLE = (os.environ.get("PIXELBRO_ROLE") or "full").strip().lower()
SETTINGS_KEY = "mac_node"
NODE_PORT = 6972
HOST_LINK_HEADER = "x-pixelbro-host-link"
HOST_LINK_WINDOW_SEC = 30
_CERTS_DIR = Path(os.environ.get("PIXELBRO_CERTS_DIR") or Path(__file__).resolve().parent.parent / "certs").expanduser()
HOST_LINK_KEY = _CERTS_DIR / "host_link.key"
MAX_SOURCE_VIDEO_BYTES = 300 * 1024 * 1024

_health: Dict[str, Any] = {"at": 0.0, "data": None, "error": ""}
_seen_nonces: Dict[str, float] = {}


class ClusterError(Exception):
    pass


def is_brain() -> bool:
    """This server runs no models: every model call goes to the Mac node (or the Legion)."""
    return ROLE == "brain"


# ------------------------------------------------------------------ the Mac node's settings (Host-only record)
def _defaults() -> Dict[str, Any]:
    return {"url": "", "token": "", "cert_pem": "", "name": "", "paired_at": 0, "brain_url": ""}


def get_config() -> Dict[str, Any]:
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (SETTINGS_KEY,)).fetchone()
    conn.close()
    cfg = _defaults()
    if row:
        try:
            cfg.update({k: v for k, v in json.loads(row["value"]).items() if k in cfg})
        except (TypeError, ValueError):
            pass
    return cfg


def _save(cfg: Dict[str, Any]) -> None:
    conn = get_conn()
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (SETTINGS_KEY, json.dumps(cfg)))
    conn.commit()
    conn.close()
    _health.update(at=0.0, data=None, error="")


def paired(cfg: Optional[Dict[str, Any]] = None) -> bool:
    cfg = cfg or get_config()
    return bool(cfg.get("url") and cfg.get("token") and cfg.get("cert_pem"))


def node_name(cfg: Optional[Dict[str, Any]] = None) -> str:
    return (cfg or get_config()).get("name") or "Mac"


def node_ip(cfg: Optional[Dict[str, Any]] = None) -> str:
    host = urlparse((cfg or get_config()).get("url") or "").hostname or ""
    return host.strip("[]")


def unpair() -> None:
    _save(_defaults())
    HOST_LINK_KEY.unlink(missing_ok=True)


def client_kwargs(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return legion.client_kwargs(cfg or get_config())


def client(timeout: Any = 20.0, cfg: Optional[Dict[str, Any]] = None) -> httpx.AsyncClient:
    return legion.client(timeout=timeout, cfg=cfg or get_config())


def ollama_base(cfg: Optional[Dict[str, Any]] = None) -> str:
    return (cfg or get_config())["url"] + "/ollama"


def _mac_sync() -> Optional[Dict[str, Any]]:
    """The Mac to use right now without waiting on the network: the first one whose last health check answered,
    else the primary (so a call still tries it)."""
    from . import network

    ms = network.macs()
    for m in ms:
        if network.cached_health(m["id"]):
            return m
    return ms[0] if ms else None


async def online_mac(job: str = "", model_id: str = "", length_sec: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """A Mac node that answers, or None. With `job`, only a Mac whose hardware tier can do it (backend/device_tiers.py:
    an 8 GB Mac never gets a song, a 16 GB one never gets video); among those, an idle one with the exact model and
    the more capable tier first (the primary first among equals)."""
    from . import device_tiers, network

    able = []
    for i, m in enumerate(network.macs()):
        h = await network.health(m)
        if not h:
            continue
        if not job:
            return m
        if device_tiers.allows(h, job, model_id, length_sec)[0]:
            able.append((bool(h.get("busy")), not device_tiers.has_model(h, job, model_id), -device_tiers.rank(h), i, m))
    able.sort(key=lambda t: t[:4])
    return able[0][4] if able else None


async def mac_why_not(job: str, model_id: str = "", length_sec: Optional[float] = None) -> str:
    """Why no online Mac can take this job ('' when none is online at all)."""
    from . import device_tiers, network

    reasons = []
    for m in network.macs():
        h = await network.health(m)
        if h:
            reasons.append(device_tiers.allows(h, job, model_id, length_sec)[1])
    return device_tiers.best_reason(reasons)


def ollama_route() -> Tuple[str, Dict[str, Any]]:
    """(base URL, httpx client kwargs) for the main Ollama: a Mac node's, through its worker API."""
    cfg = _mac_sync()
    if not cfg:
        raise ClusterError("No Mac is connected to this server yet (Settings › Pixel Network).")
    return ollama_base(cfg), client_kwargs(cfg)


async def pair(address: str, code: str, brain_url: str = "") -> Dict[str, Any]:
    """Pairs with the Mac node exactly like the Legion (see legion.pair): the node's certificate is pinned only after
    it proves it knows the code. Then the node is locked to this server's client certificate and given the host-link
    secret and this server's tailnet address, so the Mac's own browser stays the Host."""
    url = legion.parse_address(address, NODE_PORT)
    if not brain_url:
        ts = tailnet_ip()
        if not ts:
            raise ClusterError("Tailscale isn't up on this server, so the Mac couldn't reach it as the Host.")
        brain_url = f"http://{ts}:{int(os.environ.get('PIXELBRO_PORT', '6969'))}"
    token = legion.normalize_code(code)
    if len(token) < 20:
        raise ClusterError("That pairing code is too short. It's shown on the Mac when the node starts.")
    nonce = secrets.token_hex(32)
    probe = ssl.create_default_context()
    probe.check_hostname = False
    probe.verify_mode = ssl.CERT_NONE
    legion._with_identity(probe)
    try:
        async with httpx.AsyncClient(verify=probe, timeout=10.0) as c:
            async with c.stream("POST", f"{url}/pair", json={"nonce": nonce}) as r:
                der = legion._peer_cert(r)
                body = await r.aread()
                status = r.status_code
    except httpx.HTTPError as exc:
        raise ClusterError(f"Couldn't reach the Mac node at {url}: is it running and on the tailnet? ({exc})")
    if status != 200 or not der:
        raise ClusterError(f"The Mac answered unexpectedly (HTTP {status}). Is that the PixelBro node?")
    try:
        data = json.loads(body)
    except ValueError:
        raise ClusterError("The Mac's answer wasn't understood.")
    expected = hmac.new(token.encode(), bytes.fromhex(nonce) + hashlib.sha256(der).digest(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, str(data.get("proof") or "")):
        raise ClusterError("The pairing code doesn't match the one shown on the Mac.")
    cfg = _defaults()
    cfg.update(url=url, token=token, cert_pem=ssl.DER_cert_to_PEM_cert(der), name=str(data.get("name") or "Mac")[:40],
               paired_at=int(time.time()), brain_url=brain_url.strip())
    _save(cfg)
    async with client(timeout=15.0, cfg=cfg) as c:
        r = await c.post("/v1/client-cert", json={"cert_pem": legion.CLIENT_CERT.read_text(encoding="ascii")})
        if r.status_code != 200:
            unpair()
            raise ClusterError(f"The Mac refused this server's certificate (HTTP {r.status_code}): {r.text[:200]}")
        r = await c.post("/v1/host-link", json={"secret": host_link_secret(create=True), "brain_url": cfg["brain_url"]})
        if r.status_code != 200:
            unpair()
            raise ClusterError(f"The Mac refused the host link (HTTP {r.status_code}): {r.text[:200]}")
    snap = await status_snapshot(refresh=True)
    if not snap.get("online"):
        unpair()
        raise ClusterError(f"Paired, but the Mac refused the code afterwards: {snap.get('error') or 'unknown error'}")
    return snap


async def status_snapshot(refresh: bool = False) -> Dict[str, Any]:
    cfg = get_config()
    if not paired(cfg):
        return {"paired": False, "online": False, "role": ROLE}
    now = time.time()
    ttl = 10.0 if _health.get("data") else 20.0
    if refresh or now - _health["at"] > ttl:
        try:
            async with client(timeout=httpx.Timeout(8.0, connect=4.0), cfg=cfg) as c:
                r = await c.get("/v1/health")
            if r.status_code == 200:
                _health.update(at=now, data=r.json(), error="")
                if is_brain():
                    from . import clock

                    clock.adopt_from_node(str(_health["data"].get("timezone") or ""))
            else:
                _health.update(at=now, data=None, error=f"HTTP {r.status_code}: {r.text[:200]}")
        except httpx.HTTPError as exc:
            _health.update(at=now, data=None, error=legion._friendly(exc))
    h = _health.get("data")
    return {"paired": True, "online": bool(h), "role": ROLE, "name": node_name(cfg), "url": cfg["url"],
            "health": h, "error": _health.get("error", ""), "paired_at": cfg.get("paired_at")}


_hud_task: Dict[str, Any] = {"t": None}


def hud_health() -> Optional[Dict[str, Any]]:
    """The online Mac's last health (for telemetry, never waits): refreshes every Mac node in the background."""
    from . import network

    task = _hud_task["t"]
    if task is None or task.done():
        async def refresh() -> None:
            for m in network.macs():
                try:
                    await network.health(m)
                except Exception:
                    pass
        try:
            _hud_task["t"] = asyncio.get_running_loop().create_task(refresh())
        except RuntimeError:
            pass
    for m in network.macs():
        h = network.cached_health(m["id"])
        if h:
            return {**h, "_id": m["id"], "_name": m.get("name") or "Mac"}
    return None


async def mac_storage() -> Optional[Dict[str, Any]]:
    """The primary Mac's downloaded image, music and video models (its node's /v1/storage), or None if unreachable."""
    if not paired():
        return None
    try:
        async with client(timeout=httpx.Timeout(20.0, connect=3.0)) as c:
            r = await c.get("/v1/storage")
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


async def ollama_ready() -> bool:
    m = await online_mac()
    if not m:
        return False
    from . import network

    return bool(((network.cached_health(m["id"]) or {}).get("ollama") or {}).get("ready"))


# ------------------------------------------------------------------ jobs on the Mac node
NO_DEVICE = "No device that can do this is online right now (the Mac and the helpers are unreachable)."


async def mac_busy() -> bool:
    """Is there no Mac free for a new job right now (none online, or the one online is in the middle of a job)?"""
    mac = await online_mac()
    if not mac:
        return True
    h = _health.get("data") or {}
    return bool(h.get("busy"))


async def generate_image(slot: Dict[str, Any], prompt: str, negative_prompt: str = "", **kw: Any) -> Dict[str, Any]:
    """On a Mac if one is up; otherwise on a worker device (any of them, whichever can)."""
    mac = await online_mac("diffusion", str(slot.get("model_id") or ""))
    if mac:
        return await legion.generate_image(slot, prompt, negative_prompt, cfg=mac, **kw)
    if await legion.ready_for("diffusion") and (not kw.get("init_image") or legion.can_edit()):
        print(f"[network] no Mac online: the picture goes to the {legion.device_name()}", flush=True)
        async with legion.lock:
            return await legion.generate_image(legion.slot_cfg("diffusion", slot), prompt, negative_prompt, **kw)
    return {"ok": False, "error": NO_DEVICE}


async def studio_run(kind: str, code: str) -> Dict[str, Any]:
    """Runs a studio GIF/artwork program in an online Mac's sandbox (node /v1/studio/run): the brain's Linux server
    has no sandbox, and his code never runs without one. {ok, code, out, file (base64)}."""
    mac = await online_mac()
    if not mac:
        return {"ok": False, "code": -1, "out": "GIFs and artwork run in the Mac's sandbox, and no Mac is online right now."}
    try:
        async with client(timeout=httpx.Timeout(260.0, connect=8.0), cfg=mac) as c:
            r = await c.post("/v1/studio/run", json={"kind": kind, "code": code})
    except httpx.HTTPError as exc:
        return {"ok": False, "code": -1, "out": f"Couldn't reach the Mac's sandbox: {legion._friendly(exc)}"}
    if r.status_code != 200:
        return {"ok": False, "code": -1, "out": f"The Mac's sandbox refused it (HTTP {r.status_code})."}
    return r.json()


async def generate_music(slot: Dict[str, Any], caption: str, lyrics: str, duration_sec: int) -> Dict[str, Any]:
    model = str(slot.get("model_id") or "")
    mac = await online_mac("music", model, duration_sec)
    if not mac and "-xl-" in model:
        # No Mac here can run the XL model: a Mac that can make songs uses SFT rather than no song at all
        mac = await online_mac("music", "", duration_sec)
        if mac:
            print(f"[network] the {node_name(mac)} can't run {model}: using SFT", flush=True)
            slot = {**slot, "model_id": "acestep-v15-sft"}
    if mac:
        return await legion.generate_music(slot, caption, lyrics, duration_sec, cfg=mac)
    if await legion.ready_for("music", length_sec=duration_sec):
        print(f"[network] no Mac online: the song goes to the {legion.device_name()}", flush=True)
        wslot = legion.slot_cfg("music", slot)
        if not await legion.ready_for("music", model_id=str(wslot.get("model_id") or ""), length_sec=duration_sec):
            wslot["model_id"] = "acestep-v15-sft"  # the XL models need the Mac; the 2B SFT beats no song at all
            print("[network] the worker can't run the XL song model: using SFT", flush=True)
        async with legion.lock:
            return await legion.generate_music(wslot, caption, lyrics, duration_sec)
    return {"ok": False, "error": NO_DEVICE}


async def generate_video(slot: Dict[str, Any], prompt: str, duration_sec: int,
                         on_preview: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
                         source_video: Optional[Path] = None, output_path: Optional[Path] = None,
                         make_poster: bool = True, seed: Optional[int] = None,
                         cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Same result shape as VideoEngine.generate; the clip is rendered on the Mac (LTX is Apple-only) and lands here."""
    import base64

    from .video import video_engine

    cfg = cfg or await online_mac("video", str(slot.get("model_id") or ""), duration_sec)
    if not cfg:
        why = await mac_why_not("video", str(slot.get("model_id") or ""), duration_sec)
        return {"ok": False, "error": f"No Mac that can render video is online right now{(': ' + why) if why else ''}."}
    stem = f"pixelbro_vid_{int(time.time() * 1000)}_{secrets.token_urlsafe(9).replace('-', 'x').replace('_', 'y')}"
    GENERATED_VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    out_path = output_path or GENERATED_VIDEO_DIR / f"{stem}.mp4"
    draft = GENERATED_VIDEO_DIR / f"{stem}_draft.webp"

    async def on_event(ev: Dict[str, Any]) -> None:
        if ev.get("event") == "draft" and on_preview and ev.get("image"):
            try:
                tmp = draft.with_name(draft.name + ".tmp")
                tmp.write_bytes(base64.b64decode(ev["image"]))
                os.replace(tmp, draft)
                os.chmod(draft, 0o644)
                res = on_preview(f"/static/generated_video/{draft.name}", ev.get("info") or {})
                if hasattr(res, "__await__"):
                    await res
            except Exception:
                pass

    body: Dict[str, Any] = {
        "prompt": prompt, "duration_sec": int(duration_sec), "draft": on_preview is not None,
        "slot": {k: slot.get(k) for k in ("model_id", "resolution", "frame_rate", "seed", "audio", "low_ram",
                                          "fast_compute", "sparse_attention", "draft_preview") if k in slot},
    }
    if seed is not None:
        body["seed"] = int(seed)
    if source_video:
        data = await asyncio.to_thread(Path(source_video).read_bytes)
        if len(data) > MAX_SOURCE_VIDEO_BYTES:
            return {"ok": False, "error": "The clip to continue is too big to send to the Mac."}
        body["source_video"] = base64.b64encode(data).decode("ascii")
    t0 = time.time()
    try:
        final, data = await legion._run_job("/v1/video", body, on_event, timeout_sec=90 * 60, cfg=cfg)
    finally:
        draft.unlink(missing_ok=True)
    if not final.get("ok"):
        return final
    if not data or data[4:8] != b"ftyp":
        return {"ok": False, "error": f"The {node_name(cfg)} sent back something that isn't an MP4 video."}
    tmp = out_path.with_name(out_path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, out_path)
    if output_path is None and source_video is None:
        # A single clip: the film finish and a clean encode happen here (the node renders to a temporary file and
        # can't tell a clip from a movie shot; movie shots are finished when the movie is stitched)
        from .video import finish_clip, realism

        await finish_clip(out_path, realism(prompt))
    os.chmod(out_path, 0o644)
    poster = out_path.with_suffix(".jpg")
    if make_poster:
        await video_engine._make_poster(out_path, poster, at_sec=max(0.5, duration_sec / 2))
    return {"ok": True, "filename": out_path.name, "video_url": f"/static/generated_video/{out_path.name}",
            "poster_url": f"/static/generated_video/{poster.name}" if make_poster and poster.exists() else "",
            "output_path": str(out_path), "elapsed_sec": round(time.time() - t0, 1), "device": node_name(cfg),
            "duration_sec": duration_sec, "resolution": slot.get("resolution", ""), "model_id": slot.get("model_id")}


async def cancel_video() -> None:
    from . import network

    for m in network.macs():  # whichever Mac is rendering it
        try:
            async with client(timeout=8.0, cfg=m) as c:
                await c.post("/v1/video/cancel")
        except httpx.HTTPError:
            pass


# ------------------------------------------------------------------ the host link
def host_link_secret(create: bool = False) -> str:
    if HOST_LINK_KEY.exists():
        return HOST_LINK_KEY.read_text(encoding="ascii").strip()
    if not create:
        return ""
    HOST_LINK_KEY.parent.mkdir(mode=0o700, exist_ok=True)
    secret = secrets.token_hex(32)
    old = os.umask(0o077)
    try:
        tmp = HOST_LINK_KEY.with_suffix(".tmp")
        tmp.write_text(secret, encoding="ascii")
        os.chmod(tmp, 0o600)
        os.replace(tmp, HOST_LINK_KEY)
    finally:
        os.umask(old)
    return secret


def sign_host_link(secret: str, method: str, target: str, now: Optional[float] = None) -> str:
    """The header value the Mac node adds: <unix time>.<nonce>.<HMAC-SHA256 over time, nonce, method, path+query>."""
    ts = str(int(now if now is not None else time.time()))
    nonce = secrets.token_hex(12)
    mac = hmac.new(secret.encode(), f"{ts}\n{nonce}\n{method.upper()}\n{target}".encode(), hashlib.sha256).hexdigest()
    return f"{ts}.{nonce}.{mac}"


def _target(scope: Dict[str, Any]) -> str:
    raw = scope.get("raw_path") or scope.get("path", "").encode()
    target = raw.decode("latin-1") if isinstance(raw, bytes) else str(raw)
    qs = scope.get("query_string") or b""
    return target + ("?" + qs.decode("latin-1") if qs else "")


def host_link_ok(scope: Dict[str, Any], headers: Any) -> bool:
    """True when this request is the Mac's own browser, forwarded by the paired Mac node (see the module notes)."""
    if not is_brain():
        return False
    if "pixelbro.host_link" in scope:  # already checked for this request (each nonce is accepted only once)
        return bool(scope["pixelbro.host_link"])
    ok = _check_host_link(scope, headers)
    scope["pixelbro.host_link"] = ok
    return ok


def _check_host_link(scope: Dict[str, Any], headers: Any) -> bool:
    value = (headers.get(HOST_LINK_HEADER) or "").strip()
    if not value:
        return False
    secret = host_link_secret()
    peer = ((scope.get("client") or ("", 0))[0] or "").strip()
    local = ((scope.get("server") or ("", 0))[0] or "").strip()
    if not secret or not legion.is_tailnet(local) or not peer or peer != node_ip():
        return False
    try:
        ts, nonce, mac = value.split(".")
        age = abs(time.time() - int(ts))
    except ValueError:
        return False
    if age > HOST_LINK_WINDOW_SEC or len(nonce) != 24 or nonce in _seen_nonces:
        return False
    method = "GET" if scope.get("type") == "websocket" else str(scope.get("method") or "GET")
    expected = hmac.new(secret.encode(), f"{ts}\n{nonce}\n{method.upper()}\n{_target(scope)}".encode(),
                        hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, mac):
        return False
    now = time.time()
    _seen_nonces[nonce] = now
    if len(_seen_nonces) > 5000:
        for k in [k for k, t in _seen_nonces.items() if now - t > HOST_LINK_WINDOW_SEC]:
            _seen_nonces.pop(k, None)
    return True


def tailnet_ip() -> str:
    """This machine's Tailscale IPv4 address ('' when Tailscale isn't up). PIXELBRO_TAILNET_IP overrides it."""
    forced = (os.environ.get("PIXELBRO_TAILNET_IP") or "").strip()
    if forced:
        return forced
    import shutil
    import subprocess

    for exe in (shutil.which("tailscale"), "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        if exe and Path(exe).exists():
            try:
                out = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=5).stdout.split()
                if out and legion.is_tailnet(out[0]):
                    return out[0]
            except (OSError, subprocess.SubprocessError):
                pass
    return ""


def _cli() -> None:
    """On the server (over SSH):  .venv/bin/python -m backend.cluster pair 100.x.y.z CODE | status | unpair"""
    import argparse

    global ROLE
    ROLE = "brain"
    ap = argparse.ArgumentParser(prog="python -m backend.cluster")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pair", help="pair this server with the Mac node")
    p.add_argument("address", help="the Mac's Tailscale address, like 100.101.102.103")
    p.add_argument("code", help="the code from `python -m backend.node_server status` on the Mac")
    sub.add_parser("status")
    sub.add_parser("unpair")
    lg = sub.add_parser("legion-address", help="point the already-paired Legion at its Tailscale address")
    lg.add_argument("address", help="the Legion's Tailscale address, like 100.64.1.2 (port 6971 by default)")
    a = ap.parse_args()
    # Never init_db() here: on a live server it would drop everyone's private chats
    from .database import add_security_audit_log
    if a.cmd == "legion-address":
        cfg = legion.get_config()
        if not legion.paired(cfg):
            raise SystemExit("The Legion isn't paired. Pair it from Settings › Legion GPU helper instead.")
        try:
            url = legion.parse_address(a.address)
        except legion.LegionError as exc:
            raise SystemExit(str(exc))
        cfg["url"] = url
        legion._save(cfg)  # same pinned certificate and code: only the address changes
        snap = asyncio.run(legion.status_snapshot(refresh=True))
        print(f"The Legion is now reached at {url}: {'online' if snap.get('online') else 'NOT answering: ' + str(snap.get('error'))}")
        return
    if a.cmd == "pair":
        try:
            snap = asyncio.run(pair(a.address, a.code))
        except (ClusterError, legion.LegionError) as exc:
            raise SystemExit(f"Pairing failed: {exc}")
        add_security_audit_log(event_type="MAC_NODE_PAIRED", client_ip="Host (server console)", user_agent="cluster CLI",
                               detail=f"Paired the Mac node '{snap.get('name')}' at {snap.get('url')}.")
        print(f"Paired with {snap.get('name')} at {snap.get('url')}. The Mac's browser at http://127.0.0.1:6969 is the Host again.")
    elif a.cmd == "unpair":
        unpair()
        add_security_audit_log(event_type="MAC_NODE_UNPAIRED", client_ip="Host (server console)", user_agent="cluster CLI",
                               detail="Unpaired the Mac node and revoked its host link.")
        print("Unpaired.")
    else:
        snap = asyncio.run(status_snapshot(refresh=True))
        h = snap.get("health") or {}
        print(json.dumps({"paired": snap.get("paired"), "online": snap.get("online"), "name": snap.get("name"),
                          "url": snap.get("url"), "error": snap.get("error"), "tailnet_ip": tailnet_ip(),
                          "ollama": (h.get("ollama") or {}).get("ready"), "models": (h.get("ollama") or {}).get("models"),
                          "video": h.get("video"), "music": h.get("music")}, indent=1))


if __name__ == "__main__":
    _cli()
