"""
PixelBro server: the FastAPI app and WebSocket hub.
- The host Mac is trusted by loopback + local Host header; remote devices pair with a rotating 8-character code
  or a one-time guest code, then authenticate with a rolling HttpOnly cookie (key-bound over HTTPS).
- Every response and WebSocket event is filtered by the viewer's current permissions (chat locks, profiles,
  admin / show-code / OP mode), re-read from the database so revocations take effect immediately.
"""

import asyncio
import contextlib
import base64
import hmac
import hashlib
import html as html_lib
import json
import logging
import os
import re
import secrets
import signal
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .catalog import HARDWARE_SPEC, RECOMMENDED_MODELS
from . import db_maintenance, elevation, library, mindscape
from .database import (
    GUEST_PROFILE_ID,
    add_memory,
    add_security_audit_log,
    add_task,
    authenticate_device_token,
    bind_device_key,
    archive_chat_thread,
    can_access_chat_thread,
    can_view_gallery_image,
    can_view_track,
    can_view_video,
    clear_messages,
    consume_guest_code,
    format_pairing_code,
    hash_pairing_code,
    new_pairing_code_hash,
    normalize_pairing_code,
    random_pairing_code,
    create_chat_thread,
    create_user_profile,
    delete_chat_thread,
    ensure_guest_codes,
    delete_messages_from,
    delete_gallery_image_record,
    delete_track_record,
    delete_video_record,
    delete_memory,
    get_memory,
    get_task,
    may_delete_item,
    delete_task,
    delete_user_profile,
    get_chat_thread,
    feedback_stats,
    get_feedback_for_messages,
    get_active_device,
    get_device_pubkey,
    get_gallery_image,
    get_track,
    get_video,
    GENERATED_AUDIO_DIR,
    GENERATED_VIDEO_DIR,
    get_latest_user_message,
    get_learned_preferences,
    get_message,
    get_gate_seal_secret,
    get_security_gate_status,
    get_settings,
    get_user_profile,
    issue_device_session,
    init_db,
    list_archived_chat_threads,
    list_chat_threads,
    list_feedback,
    list_guest_codes,
    list_gallery_images,
    list_tracks,
    list_videos,
    list_memories,
    list_messages,
    list_remote_devices,
    list_sanity_logs,
    list_security_audit_logs,
    list_security_event_types,
    clear_security_audit_logs,
    set_audit_listener,
    list_tasks,
    list_user_profiles,
    public_gate_status,
    regenerate_guest_codes,
    purge_ephemeral_images,
    purge_ephemeral_tracks,
    purge_ephemeral_videos,
    record_security_gate_failure,
    register_remote_device,
    reset_security_gate_state,
    restore_chat_thread,
    revoke_remote_device,
    set_device_op_mode,
    save_learned_preferences,
    set_guest_code_device,
    save_settings,
    set_message_feedback,
    sync_gallery_index,
    toggle_task,
    update_chat_thread,
    update_remote_device_permissions,
    update_user_profile,
    DEVICE_COOKIE_MAX_AGE,
    KEY_SESSION_TTL_SEC,
)
from .orchestrator import HEAVY_JOB_ACCEPTED, orchestrator
from .runtime_manager import GENERATED_DIR, runtime_manager
from . import model_store, public_cert, tls
from .music import music_engine
from .jobs import job_tracker
from . import video as video_mod

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = PROJECT_ROOT / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)

SERVER_PORT = int(os.environ.get("PIXELBRO_PORT", "6969"))  # same source as backend/serve.py
COOKIE_NAME = "pixelbro_device_token"
COOKIE_MAX_AGE = DEVICE_COOKIE_MAX_AGE  # rolling 30 days, renewed on every token rotation
# Only these static files are ever served, and only to paired devices / the Host. Everything else under
# /static (backups, dotfiles, stray copies) is a 404, and unpaired visitors get no static files at all.
_STATIC_ALLOWED_RE = re.compile(
    r"^/static/(app\.js|styles\.css|index\.html|generated/(?:jarvis|pixelbro)_gen_[A-Za-z0-9_\-]{1,80}\.png"
    r"|generated_audio/(?:jarvis|pixelbro)_song_[A-Za-z0-9_\-]{1,80}\.(m4a|mp3)"
    r"|generated_video/pixelbro_vid_[A-Za-z0-9_\-]{1,80}\.(mp4|jpg)|generated_video/pixelbro_vid_[A-Za-z0-9_\-]{1,80}_draft\.webp"
    r"|generated/pixelbro_gen_[A-Za-z0-9_\-]{1,80}_draft\.jpg"
    r"|fonts/[a-z0-9-]{1,40}\.woff2|icons/pixelbro-(?:[0-9]{2,3}|maskable-512)\.png|manifest\.webmanifest)$"
)
# Public on purpose: the pixel fonts (open-licensed) are needed by the pairing page before a device is
# paired, and the app icons and web-app manifest (name, icons, colours; no user data) are fetched by phones when
# adding PixelBro to the home screen, without the device's session cookie.
_PUBLIC_STATIC_RE = re.compile(r"^/static/(fonts/[a-z0-9-]{1,40}\.woff2|icons/pixelbro-(?:[0-9]{2,3}|maskable-512)\.png|manifest\.webmanifest)$")
_SENSITIVE_CTX_KEYS = ("new_device_token", "auth_status")


def _public_ctx(ctx: Dict[str, Any]) -> Dict[str, Any]:
    # The Host's LAN address is only useful (and only shown) to the Host itself
    hidden = _SENSITIVE_CTX_KEYS if ctx.get("is_host") else (*_SENSITIVE_CTX_KEYS, "host_lan_ip")
    return {k: v for k, v in ctx.items() if k not in hidden}


def _viewer(ctx: Dict[str, Any]) -> tuple[str, bool]:
    """(profile id, is host) for permission checks. A context without a profile counts as the Guest, never the Host."""
    return ctx.get("profile_id") or GUEST_PROFILE_ID, bool(ctx.get("is_host"))


_DETACHED_RUNS: set = set()


def _spawn(coro) -> asyncio.Task:
    """Runs `coro` as a background task that outlives the request (kept referenced until it finishes)."""
    task = asyncio.create_task(coro)
    _DETACHED_RUNS.add(task)
    task.add_done_callback(_DETACHED_RUNS.discard)
    return task


GATE_SEAL_COOKIE_NAME = "pixelbro_gate_seal"
GATE_SEAL_MAX_AGE = 365 * 24 * 3600  # 1 year persistent seal for Security Gate tracking
SERVER_BOOT_ID = f"boot-{int(time.time() * 1000)}-{secrets.token_hex(4)}"

MAX_REQUEST_BODY_BYTES = 1_000_000  # 1 MB hard cap on any request body (checked before parsing)
MAX_CHATS_PER_PROFILE = 60
WS_MAX_MESSAGE_CHARS = 1024
WS_PING_MIN_INTERVAL_SEC = 1.0


class _RedactTokenFilter(logging.Filter):
    """Device tokens may travel in the WebSocket query string; never write them to the access log."""

    _TOKEN_RE = re.compile(r"([?&]token=)[^&\s\"]+")

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    self._TOKEN_RE.sub(r"\1[REDACTED]", a) if isinstance(a, str) else a
                    for a in record.args
                )
            if isinstance(record.msg, str):
                record.msg = self._TOKEN_RE.sub(r"\1[REDACTED]", record.msg)
        except Exception:
            pass
        return True


logging.getLogger("uvicorn.access").addFilter(_RedactTokenFilter())


class VerificationCodeManager:
    """
    Rotating 8-character pairing code shown on the Host.

    - Each code is drawn fresh from the OS CSPRNG (secrets); nothing derives or predicts it.
    - The verification cache keeps only a salted scrypt hash per time step, never the code. The one
      plaintext copy is the current code in process memory, which the Host has to be able to display.
    - A code issued in step t is accepted during t and t+1 only (t and t-1 from the verifier's side),
      so with 45 s steps no code is ever valid for more than 90 s.
    - A code is deleted the moment it is used successfully, whatever time it had left.
    """

    def __init__(self, interval_sec: int = 45) -> None:
        self.interval_sec = interval_sec
        self._lock = threading.Lock()
        self._hashes: Dict[int, tuple] = {}  # step -> (salt, scrypt hash)
        self._display: Optional[tuple] = None  # (step, code) for the Host's screen

    def _step(self, now: float) -> int:
        return int(now // self.interval_sec)

    def _ensure_current(self, step: int) -> None:
        """Issue a code for this step if there isn't one, and drop hashes older than step t-1. Hold _lock."""
        if self._display is None or self._display[0] != step:
            code = random_pairing_code()
            self._hashes[step] = new_pairing_code_hash(code)
            self._display = (step, code)
        for old in [s_ for s_ in self._hashes if s_ < step - 1]:
            del self._hashes[old]

    def get_current_code_info(self) -> Dict[str, Any]:
        now = time.time()
        step = self._step(now)
        with self._lock:
            self._ensure_current(step)
            code = self._display[1]
        return {
            "code": code,
            "formatted_code": format_pairing_code(code),
            "expires_in_sec": max(1, int(self.interval_sec - (now % self.interval_sec))),
            "interval_sec": self.interval_sec,
        }

    def verify_and_consume(self, submitted_code: str) -> bool:
        """True if the code matches step t or t-1; the matching code is invalidated before returning."""
        cleaned = normalize_pairing_code(submitted_code)
        if cleaned is None:
            return False
        step = self._step(time.time())
        with self._lock:
            self._ensure_current(step)
            candidates = [(s_, salt, h) for s_, (salt, h) in self._hashes.items() if s_ in (step, step - 1)]
        # Hash against every candidate (no early exit), outside the lock: scrypt is deliberately slow
        matched = None
        for s_, salt, h in candidates:
            if hmac.compare_digest(hash_pairing_code(cleaned, salt), h):
                matched = (s_, h)
        if matched is None:
            return False
        with self._lock:
            entry = self._hashes.get(matched[0])
            if entry is None or not hmac.compare_digest(entry[1], matched[1]):
                return False  # already used by a concurrent attempt
            del self._hashes[matched[0]]
            if self._display and self._display[0] == matched[0]:
                self._display = None
            self._ensure_current(self._step(time.time()))
        return True

    def rotate_now(self) -> Dict[str, Any]:
        """Retire every outstanding code (t and t-1) and issue a new one."""
        with self._lock:
            self._hashes.clear()
            self._display = None
        return self.get_current_code_info()


class AtomicRateCounters:
    """
    Fixed-window counters with an atomic increment-then-read, the same contract as Redis INCR + EXPIRE.
    PixelBro runs as a single server process, so one lock-guarded dict gives the same atomicity
    without a separate cache server.
    """

    _MAX_KEYS = 20000

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: Dict[str, tuple] = {}  # key -> (count, window_end)

    def incr(self, key: str, window_sec: float) -> int:
        now = time.monotonic()
        with self._lock:
            count, window_end = self._data.get(key, (0, 0.0))
            if now >= window_end:
                count, window_end = 0, now + window_sec
            count += 1
            self._data[key] = (count, window_end)
            if len(self._data) > self._MAX_KEYS:
                for k in [k for k, (_, end) in self._data.items() if end <= now]:
                    del self._data[k]
            return count

    def reset(self) -> None:
        with self._lock:
            self._data.clear()


code_manager = VerificationCodeManager(interval_sec=45)
pair_rate_counters = AtomicRateCounters()
# Pairing attempts allowed per window, counted before any code is checked
PAIR_RATE_WINDOW_SEC = 60
PAIR_RATE_LIMIT_PER_IP = 5
PAIR_RATE_LIMIT_PER_SEAL = 5
PAIR_RATE_LIMIT_GLOBAL = 20

@contextlib.asynccontextmanager
async def _lifespan(_app: FastAPI):
    # on_startup / on_shutdown are defined further down; looked up when the server starts.
    await on_startup()
    try:
        yield
    finally:
        await on_shutdown()


app = FastAPI(
    lifespan=_lifespan,
    title="PixelBro M1 Pro Neural Server",
    description="On-Device Multi-Model AI Orchestrator & Hardened Public/LAN Remote Gateway",
    version="2.6.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.exception_handler(RequestValidationError)
async def _validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """
    Never echo the submitted input back. Unpaired callers get a bare message (no field names or limits);
    paired devices get field, message and length limit so the app can say e.g. "Bio is too long".
    """
    ctx = getattr(request.state, "device_ctx", None) or {}
    if not (ctx.get("authenticated") or ctx.get("is_host")):
        return JSONResponse(status_code=422, content={"detail": "Invalid request."})
    detail = []
    for e in exc.errors():
        item = {"loc": [str(p) for p in e.get("loc", ())], "type": e.get("type", ""), "msg": e.get("msg", "")}
        limit = (e.get("ctx") or {}).get("max_length")
        if isinstance(limit, int):
            item["ctx"] = {"max_length": limit}
        detail.append(item)
    return JSONResponse(status_code=422, content={"detail": detail})


def _create_signed_gate_seal(seal_id: Optional[str] = None) -> tuple[str, str]:
    sid = seal_id if (seal_id and re.fullmatch(r"[a-f0-9]{24,64}", seal_id)) else secrets.token_hex(16)
    secret = get_gate_seal_secret()
    sig = hmac.new(secret, sid.encode("utf-8"), hashlib.sha256).hexdigest()
    return sid, f"{sid}.{sig}"


def _verify_signed_gate_seal(raw_seal: str) -> Optional[str]:
    if not raw_seal or "." not in raw_seal:
        return None
    parts = raw_seal.strip().split(".", 1)
    if len(parts) != 2:
        return None
    sid, sig = parts[0], parts[1]
    if not re.fullmatch(r"[a-f0-9]{24,64}", sid):
        return None
    secret = get_gate_seal_secret()
    expected = hmac.new(secret, sid.encode("utf-8"), hashlib.sha256).hexdigest()
    if hmac.compare_digest(sig, expected):
        return sid
    return None


def _extract_or_issue_gate_seal(request: Request) -> tuple[str, str]:
    cookie_raw = request.cookies.get(GATE_SEAL_COOKIE_NAME, "").strip()
    header_raw = request.headers.get("x-pixelbro-gate-seal", "").strip()
    sid = _verify_signed_gate_seal(cookie_raw) or _verify_signed_gate_seal(header_raw)
    return _create_signed_gate_seal(sid)


_lan_ip_cache: tuple[str, float] = ("", 0.0)


def get_lan_ip() -> str:
    """Cached for 30s: this is consulted on every request by the host-detection logic."""
    global _lan_ip_cache
    cached_ip, cached_ts = _lan_ip_cache
    if cached_ip and (time.time() - cached_ts) < 30:
        return cached_ip
    ip = "127.0.0.1"
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
        finally:
            s.close()
    except Exception:
        pass
    _lan_ip_cache = (ip, time.time())
    return ip


_cached_public_ip: Optional[str] = None
_cached_public_ip_ts: float = 0.0


async def get_public_ip() -> str:
    global _cached_public_ip, _cached_public_ip_ts
    if _cached_public_ip and (time.time() - _cached_public_ip_ts) < 600:
        return _cached_public_ip
    try:
        async with httpx.AsyncClient(timeout=2.5) as client:
            r = await client.get("https://api.ipify.org?format=json")
            if r.status_code == 200:
                _cached_public_ip = r.json().get("ip", "")
                _cached_public_ip_ts = time.time()
                return _cached_public_ip
    except Exception:
        pass
    return _cached_public_ip or "Unavailable"


def _extract_raw_device_token(request: Request) -> str:
    """
    The HttpOnly cookie is the only accepted credential. Header / bearer / query-string tokens were
    removed: they had to live in page-readable storage, where they could be copied off the device.
    """
    return request.cookies.get(COOKIE_NAME, "").strip()


def _guess_friendly_device_name(ua: str, client_ip: str) -> str:
    ua_l = ua.lower()
    if "iphone" in ua_l:
        return f"iPhone ({client_ip})"
    if "ipad" in ua_l:
        return f"iPad ({client_ip})"
    if "android" in ua_l:
        return f"Android Device ({client_ip})"
    if "macintosh" in ua_l:
        return f"Remote Mac ({client_ip})"
    if "windows" in ua_l:
        return f"Windows PC ({client_ip})"
    return f"Remote Device ({client_ip})"


def _get_true_client_ip(client_host: str, headers: Any) -> str:
    """
    Prevents X-Forwarded-For IP spoofing on a directly port-forwarded public server.
    Only trusts X-Forwarded-For if the TCP socket peer is local loopback (127.0.0.1 / ::1);
    otherwise always uses the kernel TCP peer IP (`client_host`).
    """
    raw_peer = (client_host or "").strip()
    if raw_peer in ("127.0.0.1", "::1", "localhost"):
        xff = (headers.get("x-forwarded-for") or "").strip()
        if xff:
            first_ip = xff.split(",")[0].strip()
            if first_ip:
                return first_ip
    return raw_peer


_LOOPBACK_PEERS = ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1")
_PROXY_HEADER_NAMES = (
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-original-forwarded-for",
    "forwarded",
    "via",
    "x-real-ip",
    "cf-connecting-ip",
    "true-client-ip",
)
_MOBILE_UA_RE = re.compile(r"(iPhone|iPad|iPod|Android|Mobile|WebOS|BlackBerry)", re.IGNORECASE)


def _has_proxy_headers(headers: Any) -> bool:
    return any(headers.get(h) for h in _PROXY_HEADER_NAMES)


def _host_header_is_local(headers: Any) -> bool:
    """
    DNS-rebinding defence: a web page on `evil.example` that re-points its DNS to 127.0.0.1 would
    otherwise reach us over loopback and be mistaken for the Host computer. Host trust therefore also
    requires that the browser addressed us by a local name / the LAN IP, never an arbitrary domain.
    """
    raw = (headers.get("host") or "").strip().lower()
    if not raw:
        return False
    hostname = raw[1:].split("]")[0] if raw.startswith("[") else raw.split(":")[0]
    if hostname in ("localhost", "127.0.0.1", "::1", "0.0.0.0", get_lan_ip()):
        return True
    if hostname.endswith(".local") or hostname.endswith(".localhost"):
        return True
    try:
        return hostname == socket.gethostname().strip().lower()
    except Exception:
        return False


def _is_physical_host(raw_socket_ip: str, headers: Any, is_mobile_ua: bool) -> bool:
    """
    Physical Host MacBook Pro check. Requires ALL of:
    - direct TCP peer is loopback or this Mac's own LAN IP,
    - no reverse-proxy / tunnel forwarding headers,
    - a desktop (non-mobile) user agent,
    - a local `Host:` header (see `_host_header_is_local`).
    """
    if is_mobile_ua or _has_proxy_headers(headers):
        return False
    if raw_socket_ip not in _LOOPBACK_PEERS and raw_socket_ip != get_lan_ip():
        return False
    return _host_header_is_local(headers)


def _is_same_origin(headers: Any) -> bool:
    """True when there is no Origin header (non-browser client) or Origin's host matches the Host header."""
    origin = (headers.get("origin") or "").strip()
    if not origin:
        return True
    if origin == "null":
        return False
    origin_host = (urlparse(origin).netloc or "").lower()
    return bool(origin_host) and origin_host == (headers.get("host") or "").strip().lower()


def inspect_client_device(request: Request) -> Dict[str, Any]:
    """
    Evaluates whether the request comes from:
    1. The physical Host MacBook Pro running PixelBro (`is_host=True`), OR
    2. A previously paired Remote Device with a valid rolling cookie (`authenticated=True`), OR
    3. An unrecognized Remote Device that must enter the 8-character Host Verification Code (`authenticated=False`).
    """
    raw_socket_ip = (request.client.host if request.client else "") or ""
    effective_ip = _get_true_client_ip(raw_socket_ip, request.headers)
    lan_ip = get_lan_ip()
    ua = request.headers.get("user-agent", "")
    is_mobile_ua = bool(_MOBILE_UA_RE.search(ua))
    is_host = _is_physical_host(raw_socket_ip, request.headers, is_mobile_ua)

    if is_host:
        host_prof = get_user_profile("usr-host")
        return {
            "is_host": True,
            "authenticated": True,
            "requires_verification_code": False,
            "can_access_admin": True,
            "can_show_code": True,
            "can_shutdown": True,
            "is_mobile_ua": False,
            "device_id": "host-m1pro",
            "device_name": "Host MacBook Pro (M1 Pro)",
            "profile_id": "usr-host",
            "active_profile": host_prof,
            "client_ip": raw_socket_ip,
            "host_lan_ip": lan_ip,
            "device_profile": "host_brain",
            "is_physical_host": True,
            "new_device_token": None,
            "auth_status": "host",
        }

    # Remote or Mobile device: check persistent device cookie/token (IP-agnostic!)
    raw_token = _extract_raw_device_token(request)
    auth = authenticate_device_token(raw_token, client_ip=effective_ip, user_agent=ua)
    dev_record = auth["device"] if auth["status"] in ("ok", "rotated", "grace") else None

    if dev_record:
        allow_admin = bool(dev_record.get("allow_admin", 0))
        allow_show_code = bool(dev_record.get("allow_show_code", 0))
        op_active = _op_mode_active(dev_record)
        # A device whose profile is missing is parked on the unprivileged Guest profile,
        # NEVER on the Host profile (which owns the Host's locked chats).
        prof_id = (dev_record.get("profile_id") or "").strip() or GUEST_PROFILE_ID
        active_prof = get_user_profile(prof_id)
        if not active_prof:
            prof_id = GUEST_PROFILE_ID
            active_prof = get_user_profile(GUEST_PROFILE_ID)
        return {
            "is_host": op_active,
            "is_physical_host": False,
            "op_mode": op_active,
            "can_op": bool(dev_record.get("allow_op")),
            "authenticated": True,
            "requires_verification_code": False,
            "can_access_admin": allow_admin or op_active,
            "can_show_code": allow_show_code or op_active,
            "can_shutdown": False,  # Shutdown is NEVER allowed from remote devices
            "is_mobile_ua": is_mobile_ua,
            "device_id": dev_record["device_id"],
            "device_name": dev_record["device_name"],
            "profile_id": prof_id,
            "active_profile": active_prof,
            "client_ip": effective_ip,
            "host_lan_ip": lan_ip,
            "device_profile": "remote_op" if op_active else "remote_admin" if allow_admin else "remote_companion",
            "key_bound": bool(dev_record.get("key_bound")),
            "secure_transport": request.url.scheme == "https",
            "key_session_ttl_sec": KEY_SESSION_TTL_SEC if dev_record.get("key_bound") else None,
            "new_device_token": auth["new_token"],
            "auth_status": auth["status"],
        }

    # Unauthenticated remote device -> Requires 8-character verification code from Host MacBook Pro
    return {
        "is_host": False,
        "authenticated": False,
        "requires_verification_code": True,
        "can_access_admin": False,
        "can_show_code": False,
        "can_shutdown": False,
        "is_mobile_ua": is_mobile_ua,
        "device_id": None,
        "device_name": _guess_friendly_device_name(ua, effective_ip),
        "client_ip": effective_ip,
        "device_profile": "unpaired_remote",
        "new_device_token": None,
        "auth_status": auth["status"] if raw_token else "none",
        "flagged_device": auth["device"] if auth["status"] == "clone_detected" else None,
    }


def _op_mode_active(dev_record: Dict[str, Any]) -> bool:
    """A device acts as a second host only while the Host allows it, it has switched OP mode on, and its
    login is locked to its device key (so a copied cookie can never carry host powers)."""
    return bool(dev_record.get("allow_op") and dev_record.get("op_mode") and dev_record.get("key_bound"))


def _ws_ctx_from_device(dev_record: Dict[str, Any], effective_ip: str) -> Dict[str, Any]:
    prof_id = (dev_record.get("profile_id") or "").strip() or GUEST_PROFILE_ID
    if not get_user_profile(prof_id):
        prof_id = GUEST_PROFILE_ID
    op_active = _op_mode_active(dev_record)
    return {
        "authenticated": True,
        "is_host": op_active,
        "op_mode": op_active,
        "profile_id": prof_id,
        "device_id": dev_record.get("device_id"),
        "can_access_admin": bool(dev_record.get("allow_admin")) or op_active,
        "can_show_code": bool(dev_record.get("allow_show_code")) or op_active,
        "client_ip": effective_ip,
    }


def _inspect_websocket_device(ws: WebSocket) -> Dict[str, Any]:
    raw_socket_ip = (ws.client.host if ws.client else "") or ""
    effective_ip = _get_true_client_ip(raw_socket_ip, ws.headers)
    ua = ws.headers.get("user-agent", "")
    is_mobile_ua = bool(_MOBILE_UA_RE.search(ua))
    # Browsers always send Origin on WebSocket handshakes: a cross-origin page must never ride the
    # Host's loopback trust or a paired device's cookie (Cross-Site WebSocket Hijacking).
    if _is_same_origin(ws.headers) and _is_physical_host(raw_socket_ip, ws.headers, is_mobile_ua):
        return {
            "authenticated": True,
            "is_host": True,
            "profile_id": "usr-host",
            "device_id": "host-m1pro",
            "can_access_admin": True,
            "can_show_code": True,
            "client_ip": raw_socket_ip,
        }

    if not _is_same_origin(ws.headers):
        return {"authenticated": False, "is_host": False, "client_ip": effective_ip, "cross_origin": True}

    raw_token = ws.cookies.get(COOKIE_NAME, "").strip()
    # No rotation here: a WebSocket handshake can't hand a new cookie back to the browser.
    auth = authenticate_device_token(raw_token, client_ip=effective_ip, user_agent=ua, allow_rotation=False)
    if auth["status"] in ("ok", "grace"):
        return _ws_ctx_from_device(auth["device"], effective_ip)
    return {"authenticated": False, "is_host": False, "client_ip": effective_ip}


_IP_REQUEST_LOG: Dict[str, list[float]] = {}
_RATE_LIMIT_WINDOW_SEC = 2.0
_MAX_REQUESTS_PER_WINDOW = 40
# A paired device opening the app fires a few dozen requests at once (shell, data, image thumbnails), and
# every device behind the home router shares one public IP. So paired devices are counted per device,
# with room for a full app load, instead of competing for one IP-wide budget.
_MAX_REQUESTS_PER_WINDOW_PAIRED = 160


def _check_ip_rate_limit(client_ip: str, limit: Optional[int] = None) -> bool:
    """Protects against rapid refresh loops and DoS by capping requests per window (key: IP or device)."""
    if not client_ip or client_ip in ("127.0.0.1", "localhost", "::1"):
        return True
    limit = _MAX_REQUESTS_PER_WINDOW if limit is None else limit
    now = time.time()
    if len(_IP_REQUEST_LOG) > 5000:  # forget idle IPs so the table can't grow without bound
        for ip in [ip for ip, ts in _IP_REQUEST_LOG.items() if not ts or ts[-1] < now - _RATE_LIMIT_WINDOW_SEC]:
            _IP_REQUEST_LOG.pop(ip, None)
    history = _IP_REQUEST_LOG.setdefault(client_ip, [])
    cutoff = now - _RATE_LIMIT_WINDOW_SEC
    _IP_REQUEST_LOG[client_ip] = [t for t in history if t > cutoff]
    if len(_IP_REQUEST_LOG[client_ip]) >= limit:
        return False
    _IP_REQUEST_LOG[client_ip].append(now)
    return True


@app.middleware("http")
async def security_and_rolling_cookie_middleware(request: Request, call_next):
    """
    Every request: identify the device, rate-limit, answer only our own domain, gate static files by
    viewer, cap body size, block cross-origin writes, then add security headers, the signed gate-seal
    cookie and (when it was rotated) the device cookie.
    """
    ctx = inspect_client_device(request)
    seal_id, signed_seal = _extract_or_issue_gate_seal(request)
    request.state.device_ctx = ctx
    request.state.gate_seal_id = seal_id
    request.state.signed_gate_seal = signed_seal

    # Rate limiting on rapid client refreshes / flooding
    if ctx.get("authenticated") and ctx.get("device_id"):
        allowed = _check_ip_rate_limit(f"device:{ctx['device_id']}", _MAX_REQUESTS_PER_WINDOW_PAIRED)
    else:
        allowed = _check_ip_rate_limit(ctx.get("client_ip", ""))
    if not allowed:
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": "2"},
            content={"detail": "Too many requests. Please slow down."},
        )

    # Copied cookie caught: tell the Host right away and clear the cookie on this client.
    if ctx.get("auth_status") == "clone_detected":
        flagged = ctx.get("flagged_device") or {}
        await ws_hub.broadcast_to_host(
            "security_alert",
            {
                "kind": "cookie_clone",
                "device_id": flagged.get("device_id"),
                "device_name": flagged.get("device_name"),
                "client_ip": ctx.get("client_ip", ""),
                "message": f"A copied login cookie for '{flagged.get('device_name', 'a device')}' was used. "
                "The device was revoked and must pair again.",
            },
        )
        await ws_hub.broadcast_to_host("devices_updated", {"event": "device_revoked", "devices": list_remote_devices()})

    # Only answer remote traffic addressed to our own domain (once a trusted certificate exists). Bots that
    # scan IP addresses, or anything replaying requests with another Host, get nothing back but a 421.
    domain = public_cert.configured_domain() if public_cert.has_certificate() else ""
    if domain and not ctx.get("is_host"):
        host_name = (request.headers.get("host") or "").split(":")[0].strip().lower()
        if host_name in public_cert.configured_aliases():
            # An old name (e.g. from before the PixelBro rebrand): send the browser to the current one.
            # The target host is fixed, never taken from the request, so this can't be an open redirect.
            path = request.url.path if request.url.path.startswith("/") and not request.url.path.startswith("//") else "/"
            query = f"?{request.url.query}" if request.url.query else ""
            return Response(
                status_code=301 if request.method in ("GET", "HEAD") else 308,
                headers={"Location": f"https://{domain}:{SERVER_PORT}{path}{query}", "Cache-Control": "no-store"},
            )
        if host_name != domain:
            return JSONResponse(status_code=421, content={"detail": "Misdirected request."})

    # The local-CA install page is only meaningful while no trusted certificate exists
    if domain and request.url.path.startswith("/trust"):
        return JSONResponse(status_code=404, content={"detail": "Not found."})

    # Static files: paired devices / Host only, and only the files the app actually uses
    path = request.url.path
    if path == "/index.html" or path.startswith("/static"):
        if not (ctx.get("authenticated") or _PUBLIC_STATIC_RE.fullmatch(path)) or not _STATIC_ALLOWED_RE.fullmatch(path):
            return JSONResponse(status_code=404, content={"detail": "Not found."})
        # A generated image is only served to viewers allowed to see it in the gallery, so a copied link
        # can't expose an image from someone else's locked chat.
        if path.startswith("/static/generated/") and not ctx.get("is_host"):
            image = get_gallery_image(path.rsplit("/", 1)[-1])
            if image and not _can_view_media_file(image, can_view_gallery_image, ctx):
                return JSONResponse(status_code=404, content={"detail": "Not found."})
        if path.startswith("/static/generated_audio/") and not ctx.get("is_host"):
            track = get_track(path.rsplit("/", 1)[-1])
            if not track or not _can_view_media_file(track, can_view_track, ctx):
                return JSONResponse(status_code=404, content={"detail": "Not found."})
        if path.endswith(("_draft.webp", "_draft.jpg")):
            # A live draft exists only while its job runs. Everyone in the household may watch it (the Host's
            # choice), except drafts from private (temporary) chats, which only people who can open that chat see.
            job = next((j for j in job_tracker.snapshot() if j.get("preview_url") == path), None)
            if not job or not (ctx.get("is_host") or _draft_shareable(job) or _can_open_chat(job.get("chat_id") or "", ctx)):
                return JSONResponse(status_code=404, content={"detail": "Not found."})
        elif path.startswith("/static/generated_video/") and not ctx.get("is_host"):
            # The poster JPEG follows its video's visibility
            video = get_video(re.sub(r"\.jpg$", ".mp4", path.rsplit("/", 1)[-1]))
            if not video or not _can_view_media_file(video, can_view_video, ctx):
                return JSONResponse(status_code=404, content={"detail": "Not found."})

    # Request-size cap (rejected before any body parsing so unauthenticated callers cannot exhaust memory)
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        declared = request.headers.get("content-length", "").strip()
        too_big = False
        if declared:
            try:
                limit = library.UPLOAD_MAX_BYTES + 1_000_000 if path == "/api/v1/uploads" else MAX_REQUEST_BODY_BYTES
                too_big = int(declared) > limit
            except ValueError:
                too_big = True
        elif request.headers.get("transfer-encoding"):
            too_big = True  # no declared length -> cannot be bounded up front
        if too_big:
            return JSONResponse(status_code=413, content={"detail": "Request body too large."})

    # CSRF & Cross-Origin protection on mutating HTTP requests (Origin 'null' is rejected too)
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and not _is_same_origin(request.headers):
        origin = request.headers.get("origin", "").strip()
        host_hdr = request.headers.get("host", "").strip()
        add_security_audit_log(
            event_type="CSRF_ORIGIN_BLOCKED",
            client_ip=ctx.get("client_ip", ""),
            user_agent=request.headers.get("user-agent", ""),
            detail=f"Blocked cross-origin {request.method} {request.url.path} from Origin '{origin[:120]}' (Host '{host_hdr[:80]}')",
        )
        return JSONResponse(
            status_code=403,
            content={"detail": "Cross-origin state-mutating request blocked by PixelBro Security Gate."},
        )

    response: Response = await call_next(request)
    is_https = (
        request.url.scheme == "https"
        or (
            request.client is not None
            and request.client.host in _LOOPBACK_PEERS
            and request.headers.get("x-forwarded-proto", "").lower() == "https"
        )
    )

    # Security Headers
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    if is_https:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "connect-src 'self' ws: wss:; "
        "object-src 'none'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )
    response.headers["X-PixelBro-Boot-Id"] = SERVER_BOOT_ID
    if (
        request.url.path == "/"
        or request.url.path.startswith("/api/")
        or request.url.path.startswith("/static/generated/")
        or request.url.path.endswith("_draft.webp")  # live drafts change at the same URL
        or request.url.path in ("/static/app.js", "/static/styles.css", "/static/index.html")
    ):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"

    # Always bind the signed Gate Seal cookie so client state is tracked across sessions
    response.set_cookie(
        key=GATE_SEAL_COOKIE_NAME,
        value=signed_seal,
        max_age=GATE_SEAL_MAX_AGE,
        path="/",
        httponly=True,
        samesite="strict",
        secure=is_https,
    )

    # The device cookie is only (re)written when it was rotated in this request. Re-sending the presented
    # token on every response would let a slow, older request overwrite a freshly rotated cookie.
    new_tok = ctx.get("new_device_token")
    if new_tok and ctx.get("authenticated") and not ctx.get("is_host"):
        response.set_cookie(
            key=COOKIE_NAME,
            value=new_tok,
            max_age=COOKIE_MAX_AGE,
            path="/",
            httponly=True,
            samesite="strict",
            secure=is_https,
        )
    elif ctx.get("auth_status") in ("clone_detected", "invalid") and request.cookies.get(COOKIE_NAME):
        response.delete_cookie(COOKIE_NAME, path="/")
    return response


def require_authenticated_device(request: Request) -> Dict[str, Any]:
    ctx = getattr(request.state, "device_ctx", None) or inspect_client_device(request)
    if not ctx["authenticated"]:
        raise HTTPException(
            status_code=401,
            detail="This device isn't paired with PixelBro.",
        )
    return ctx


def require_admin_or_host(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    if not (ctx["is_host"] or ctx["can_access_admin"]):
        raise HTTPException(
            status_code=403,
            detail="Access Denied: Admin Settings permission has not been granted to this remote device by the Host computer.",
        )
    return ctx


def require_show_code_or_host(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    if not (ctx["is_host"] or ctx.get("can_show_code") or ctx.get("can_access_admin")):
        raise HTTPException(
            status_code=403,
            detail="Access Denied: Verification Code display permission has not been granted to this device by the Host computer.",
        )
    return ctx


def require_physical_host(request: Request) -> Dict[str, Any]:
    """The Mac itself, not a device in OP mode: shutting down, and granting or revoking OP mode."""
    ctx = getattr(request.state, "device_ctx", None) or inspect_client_device(request)
    if not ctx.get("is_physical_host"):
        raise HTTPException(status_code=403, detail="Only the host Mac itself can do this.")
    return ctx


def require_strict_host_device(request: Request) -> Dict[str, Any]:
    ctx = getattr(request.state, "device_ctx", None) or inspect_client_device(request)
    if not ctx["is_host"]:
        raise HTTPException(
            status_code=403,
            detail=f"Restricted to Host MacBook Pro only (Your IP: {ctx['client_ip']}).",
        )
    return ctx


_PUBLIC_PROFILE_FIELDS = ("profile_id", "display_name", "avatar_color", "honorific", "role_relation", "public_summary")
_IP_IN_LABEL_RE = re.compile(r"\s*\((?:\d{1,3}(?:\.\d{1,3}){3}|[0-9a-fA-F:]{3,39})\)")


def profile_for_viewer(profile: Optional[Dict[str, Any]], ctx: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Shared household, private dossiers: the Host sees every profile in full, and so does the person it
    belongs to. Everyone else gets the name, how PixelBro addresses them, their role and a short summary
    built only from shared chats (never the full dossier, humour notes, response strategy or traits).
    """
    if profile is None:
        return None
    if ctx.get("is_host") or profile.get("profile_id") == ctx.get("profile_id"):
        return profile
    # IP addresses never leave in shared fields (old auto-written text sometimes named one)
    return {**{k: _scrub_ips(profile.get(k)) for k in _PUBLIC_PROFILE_FIELDS}, "limited": True}


def profiles_for_viewer(ctx: Dict[str, Any], profiles: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    return [profile_for_viewer(p, ctx) for p in (profiles if profiles is not None else list_user_profiles())]


def strip_ip_from_label(label: Any) -> Any:
    """'iPhone (172.56.47.185)' -> 'iPhone'. Other people's IP addresses are never shown to non-host devices."""
    return _IP_IN_LABEL_RE.sub("", label).strip() if isinstance(label, str) else label


_BARE_IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


def _scrub_ips(value: Any) -> Any:
    """Removes IP addresses from every string in a metadata tree (device labels, handoff-trace details...)."""
    if isinstance(value, str):
        return _BARE_IPV4_RE.sub("[hidden]", strip_ip_from_label(value))
    if isinstance(value, dict):
        return {k: _scrub_ips(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_ips(v) for v in value]
    return value


def message_for_viewer(msg: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Non-host devices never see other devices' IP addresses, wherever they sit in message metadata."""
    if ctx.get("is_host"):
        return msg
    meta = msg.get("metadata")
    if isinstance(meta, dict):
        msg = {**msg, "metadata": _scrub_ips(meta)}
    return msg


class WebSocketHub:
    """
    Tracks live WebSocket sessions. Every outbound event is filtered by the *current* permissions of
    each recipient (re-read from the database, so a revoked device or a changed profile/permission
    takes effect immediately and revoked sessions are dropped).
    """

    def __init__(self) -> None:
        self.clients: List[WebSocket] = []
        self.client_contexts: Dict[int, Dict[str, Any]] = {}

    async def connect(self, ws: WebSocket, ws_ctx: Optional[Dict[str, Any]] = None) -> None:
        await ws.accept()
        self.clients.append(ws)
        self.client_contexts[id(ws)] = ws_ctx or {"is_host": False, "profile_id": GUEST_PROFILE_ID}

    def disconnect(self, ws: WebSocket) -> None:
        if ws in self.clients:
            self.clients.remove(ws)
        self.client_contexts.pop(id(ws), None)

    def _fresh_ctx(self, ws: WebSocket) -> Optional[Dict[str, Any]]:
        """Current permissions for `ws`, or None if its device has been revoked."""
        base = self.client_contexts.get(id(ws)) or {}
        if base.get("is_host"):
            return base
        # Re-checked by device id, so token rotation doesn't drop the socket but a revocation does.
        rec = get_active_device(base.get("device_id", ""))
        if not rec:
            return None
        fresh = _ws_ctx_from_device(rec, base.get("client_ip", ""))
        self.client_contexts[id(ws)] = fresh
        return fresh

    async def _send_filtered(
        self,
        event_type: str,
        payload_for: Callable[[Dict[str, Any]], Optional[Any]],
    ) -> None:
        """
        Sends `event_type` to every client. `payload_for(ctx)` returns the payload that client may see,
        or None to skip it.
        """
        dead: List[WebSocket] = []
        for ws in list(self.clients):
            ctx = self._fresh_ctx(ws)
            if ctx is None:
                dead.append(ws)
                continue
            payload = payload_for(ctx)
            if payload is None:
                continue
            try:
                await ws.send_text(json.dumps({"type": event_type, "data": payload}))
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)
            try:
                await ws.close(code=1008)
            except Exception:
                pass

    async def broadcast(self, event_type: str, payload: Any) -> None:
        """Event that every authenticated device may see."""
        await self._send_filtered(event_type, lambda ctx: payload)

    async def broadcast_to_host(self, event_type: str, payload: Any) -> None:
        await self._send_filtered(event_type, lambda ctx: payload if ctx.get("is_host") else None)

    async def broadcast_profiles(self, payload: Dict[str, Any]) -> None:
        """'profiles_updated' with each client getting only the profile detail it may see."""
        def for_ctx(ctx: Dict[str, Any]) -> Dict[str, Any]:
            out = {**payload, "profiles": profiles_for_viewer(ctx, payload.get("profiles"))}
            if payload.get("updated_profile") is not None:
                out["updated_profile"] = profile_for_viewer(payload["updated_profile"], ctx)
            return out

        await self._send_filtered("profiles_updated", for_ctx)

    async def broadcast_to_admins(self, event_type: str, payload: Any) -> None:
        """Host + remote devices granted Admin Settings permission."""
        await self._send_filtered(
            event_type,
            lambda ctx: payload if (ctx.get("is_host") or ctx.get("can_access_admin")) else None,
        )

    async def broadcast_to_code_viewers(self, event_type: str, payload: Any) -> None:
        """Host + devices permitted to see the 8-character verification code."""
        await self._send_filtered(
            event_type,
            lambda ctx: payload
            if (ctx.get("is_host") or ctx.get("can_show_code") or ctx.get("can_access_admin"))
            else None,
        )

    async def broadcast_device_event(
        self, event_type: str, host_payload: Any, device_id: str, device_payload: Any
    ) -> None:
        """Full payload to the Host; a minimal payload only to the affected device; nobody else."""

        def pick(ctx: Dict[str, Any]) -> Optional[Any]:
            if ctx.get("is_host"):
                return host_payload
            if ctx.get("device_id") == device_id:
                return device_payload
            return None

        await self._send_filtered(event_type, pick)

    async def drop_device(self, device_id: str) -> None:
        """Hard-closes every live session that belongs to a (just revoked) device."""
        for ws in list(self.clients):
            if (self.client_contexts.get(id(ws)) or {}).get("device_id") == device_id:
                self.disconnect(ws)
                try:
                    await ws.close(code=1008)
                except Exception:
                    pass

    async def broadcast_for_chat(
        self, event_type: str, payload: Any, chat_thread: Optional[Dict[str, Any]]
    ) -> None:
        """
        Broadcasts a chat message ONLY to clients authorized to view `chat_thread`.
        If the chat is locked to a profile, only that profile and the Host computer receive it.
        """
        await self._send_filtered(
            event_type,
            lambda ctx: (message_for_viewer(payload, ctx) if isinstance(payload, dict) else payload)
            if (
                not chat_thread
                or can_access_chat_thread(
                    chat_thread, *_viewer(ctx)
                )
            )
            else None,
        )

    async def broadcast_chats_updated(
        self,
        updated_chat: Optional[Dict[str, Any]] = None,
        deleted_chat_id: Optional[str] = None,
    ) -> None:
        """
        Sends each connected client its own permission-filtered list of chat threads.
        """

        def build(ctx: Dict[str, Any]) -> Dict[str, Any]:
            prof_id = ctx.get("profile_id") or GUEST_PROFILE_ID
            is_host = bool(ctx.get("is_host"))
            payload: Dict[str, Any] = {"chats": list_chat_threads(profile_id=prof_id, is_host=is_host)}
            if updated_chat and can_access_chat_thread(updated_chat, prof_id, is_host):
                payload["updated_chat"] = updated_chat
            if deleted_chat_id:
                payload["deleted_chat_id"] = deleted_chat_id
            return payload

        await self._send_filtered("chats_updated", build)

    async def broadcast_gallery_image(self, image: Dict[str, Any]) -> None:
        """Sends an updated gallery image only to clients allowed to see the chat it came from."""
        await self._send_filtered(
            "gallery_updated",
            lambda ctx: {"image": image}
            if can_view_gallery_image(image, *_viewer(ctx))
            else None,
        )


ws_hub = WebSocketHub()


_audit_push: Dict[str, Any] = {"pending": False}


def _schedule_audit_push(loop: asyncio.AbstractEventLoop) -> None:
    """The intrusion log changed (possibly from a worker thread): tell admin screens, at most twice a second."""
    def arm() -> None:
        if _audit_push["pending"]:
            return
        _audit_push["pending"] = True

        async def push() -> None:
            await asyncio.sleep(0.5)
            _audit_push["pending"] = False
            with contextlib.suppress(Exception):
                await ws_hub.broadcast_to_admins("security_audit_changed", {"at": time.time()})

        loop.create_task(push())

    with contextlib.suppress(RuntimeError):
        loop.call_soon_threadsafe(arm)


async def on_startup() -> None:
    init_db()
    job_tracker.set_listener(_publish_jobs)
    _loop = asyncio.get_running_loop()
    set_audit_listener(lambda: _schedule_audit_push(_loop))
    # Private chats never survive a restart (init_db drops them), so neither do their images.
    purge_ephemeral_images()
    purge_ephemeral_tracks()
    purge_ephemeral_videos()
    ensure_guest_codes()
    sync_gallery_index(GENERATED_DIR, include_messages=True)
    orchestrator.gallery_listeners.append(ws_hub.broadcast_gallery_image)

    async def on_preferences(prefs: Dict[str, Any]) -> None:
        await ws_hub.broadcast_to_admins("preferences_updated", {"preferences": prefs, "stats": feedback_stats()})

    orchestrator.preference_listeners.append(on_preferences)

    async def on_telemetry(snapshot: Dict[str, Any]) -> None:
        snapshot["server_boot_id"] = SERVER_BOOT_ID
        await ws_hub.broadcast("telemetry", snapshot)

    runtime_manager.telemetry_listeners.append(on_telemetry)

    # Elevation Protocol: PixelBro's twice-daily self-study; progress goes to the Host and admins only
    elevation.configure(runtime_manager, lambda: bool(orchestrator._inflight))

    async def on_elevation(event: str, payload: Dict[str, Any]) -> None:
        await ws_hub.broadcast_to_admins(event, payload)

    elevation.add_listener(on_elevation)
    elevation.start_scheduler()
    db_maintenance.start()  # integrity check now, then a daily backup (backups/db, last 7 kept)


async def on_shutdown() -> None:
    # music_engine.stop: don't leave ACE-Step (several GB) running behind us
    for step in (elevation.shutdown, db_maintenance.shutdown, music_engine.stop):
        with contextlib.suppress(Exception):
            await step()
    with contextlib.suppress(Exception):
        await ws_hub.broadcast("force_reload", {"reason": "server_restarted", "server_boot_id": SERVER_BOOT_ID})


# ==================== PYDANTIC SCHEMAS ====================
class PairDeviceRequest(BaseModel):
    code: str = Field(..., max_length=12)  # 8 characters plus optional spaces/dashes
    device_name: Optional[str] = Field(default=None, max_length=80)
    # Base64 SPKI of the device's unexportable WebCrypto key (HTTPS only)
    public_key: Optional[str] = Field(default=None, max_length=200)


class ChallengeRequest(BaseModel):
    device_id: str = Field(..., max_length=40)


class KeyLoginRequest(BaseModel):
    device_id: str = Field(..., max_length=40)
    nonce: str = Field(..., max_length=80)
    signature: str = Field(..., max_length=120)


class BindKeyRequest(BaseModel):
    public_key: str = Field(..., max_length=200)


class DevicePermissionUpdateRequest(BaseModel):
    allow_op: Optional[bool] = None
    allow_admin: Optional[bool] = None
    allow_show_code: Optional[bool] = None
    device_name: Optional[str] = Field(default=None, max_length=80)
    profile_id: Optional[str] = Field(default=None, max_length=64)


class UserProfileCreateRequest(BaseModel):
    display_name: str = Field(..., max_length=64)
    honorific: str = Field(default="Friend", max_length=80)
    role_relation: str = Field(default="Companion", max_length=200)
    humor_and_tone: str = Field(default="Witty, observant & adaptive", max_length=2000)
    response_directive: str = Field(default="", max_length=4000)
    bio_summary: str = Field(default="", max_length=6000)
    learned_traits: Optional[List[str]] = None
    avatar_color: str = Field(default="#ff1737", max_length=20)


class UserProfileUpdateRequest(BaseModel):
    display_name: Optional[str] = Field(default=None, max_length=64)
    honorific: Optional[str] = Field(default=None, max_length=80)
    role_relation: Optional[str] = Field(default=None, max_length=200)
    humor_and_tone: Optional[str] = Field(default=None, max_length=2000)
    response_directive: Optional[str] = Field(default=None, max_length=4000)
    bio_summary: Optional[str] = Field(default=None, max_length=6000)
    learned_traits: Optional[List[str]] = None
    avatar_color: Optional[str] = Field(default=None, max_length=20)


class ChatRequest(BaseModel):
    prompt: str = Field(..., max_length=12000)
    route_override: str = Field(default="auto", max_length=32)
    profile_id: Optional[str] = Field(default=None, max_length=64)
    chat_id: str = Field(default="chat-main", max_length=64)
    attachments: List[str] = Field(default_factory=list, max_length=8)  # library file IDs
    # The web app sets this: when the prompt becomes a background job (image, song, video...), answer right away
    # instead of holding the request open for the whole render. Older clients (the iOS Shortcut) wait as before.
    detach_heavy: bool = False


class ChatThreadCreateRequest(BaseModel):
    title: str = Field(default="New Chat", max_length=80)
    is_locked: bool = Field(default=False)
    is_ephemeral: bool = Field(default=False)
    icon: str = Field(default="", max_length=16)


class ChatThreadUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=80)
    is_locked: Optional[bool] = None
    is_ephemeral: Optional[bool] = None
    icon: Optional[str] = Field(default=None, max_length=16)


class TaskCreateRequest(BaseModel):
    title: str = Field(..., max_length=250)
    category: str = Field(default="General", max_length=64)
    priority: str = Field(default="normal", max_length=24)
    due_date: str = Field(default="Today", max_length=64)


class MemoryCreateRequest(BaseModel):
    content: str = Field(..., max_length=1000)
    tag: str = Field(default="preference", max_length=40)


class SanityCheckRequest(BaseModel):
    slots: Optional[List[str]] = None


# ==================== AUTH, PAIRING & REMOTE DEVICES ENDPOINTS ====================
@app.get("/api/v1/session-context")
async def api_session_context(request: Request) -> Dict[str, Any]:
    ctx = getattr(request.state, "device_ctx", None) or inspect_client_device(request)
    seal_id = getattr(request.state, "gate_seal_id", None)
    signed_seal = getattr(request.state, "signed_gate_seal", None)
    if not seal_id or not signed_seal:
        seal_id, signed_seal = _extract_or_issue_gate_seal(request)

    gate = get_security_gate_status(seal_id)
    if not ctx.get("authenticated") and not ctx["is_host"]:
        # Unpaired callers learn only what the gate page needs: not paired, and whether pairing is open.
        # No IP echo, guessed device name, capability flags or server boot id.
        return {
            "authenticated": False,
            "is_host": False,
            "requires_verification_code": True,
            "security_gate": public_gate_status(gate),
        }

    safe_ctx = _public_ctx(ctx)
    safe_ctx.pop("flagged_device", None)
    safe_ctx["server_boot_id"] = SERVER_BOOT_ID
    safe_ctx["security_gate"] = gate if (ctx["is_host"] or ctx.get("can_access_admin")) else public_gate_status(gate)

    # Include the live 8-character verification code if this request is on the Host MacBook Pro OR a permitted device!
    if ctx["is_host"] or ctx.get("can_show_code"):
        safe_ctx["host_verification"] = code_manager.get_current_code_info()
    return safe_ctx


def _device_cookie(resp: Response, token: str, request: Request) -> None:
    resp.set_cookie(
        key=COOKIE_NAME, value=token, max_age=COOKIE_MAX_AGE, path="/",
        httponly=True, samesite="strict", secure=request.url.scheme == "https",
    )


# One pairing attempt at a time: the lockout check, the code check and recording a failure must be a
# single step, or a burst of parallel requests could all slip past the "is locked?" check.
_PAIR_LOCK = asyncio.Lock()

# Deliberately vague: unpaired visitors learn nothing about attempt counts, tiers or lockout lengths.
_PAIR_MSG_WRONG = "That code didn't work. Check the code on the host and try again."
_PAIR_MSG_LOCKED = "Pairing is temporarily unavailable. Please try again later."


@app.post("/api/v1/auth/pair")
async def api_pair_remote_device(request: Request, req: PairDeviceRequest) -> Response:
    """
    Validates the 8-character Host Verification Code submitted by a remote device.
    Failed attempts escalate a global, server-side lockout (see GATE_COOLDOWN_TIERS_SEC) that switching
    networks, IPs or clearing cookies cannot reset. Details are only visible to the Host / admin devices.
    """
    ctx = getattr(request.state, "device_ctx", None) or inspect_client_device(request)
    seal_id = getattr(request.state, "gate_seal_id", None)
    if not seal_id:
        seal_id, _ = _extract_or_issue_gate_seal(request)

    effective_ip = ctx.get("client_ip") or ""
    ua = request.headers.get("user-agent", "")
    is_https = request.url.scheme == "https"

    # 1. Rate limits: atomic increments, before anything looks at the code (no hashing work for floods)
    over = [
        name
        for name, key, limit in (
            ("ip", f"pair:ip:{effective_ip}", PAIR_RATE_LIMIT_PER_IP),
            ("seal", f"pair:seal:{seal_id}", PAIR_RATE_LIMIT_PER_SEAL),
            ("global", "pair:global", PAIR_RATE_LIMIT_GLOBAL),
        )
        if pair_rate_counters.incr(key, PAIR_RATE_WINDOW_SEC) > limit
    ]
    if over:
        add_security_audit_log(
            event_type="PAIR_RATE_LIMITED",
            client_ip=effective_ip,
            user_agent=ua,
            detail=f"Pairing attempt refused before code check (limit: {', '.join(over)}).",
        )
        return JSONResponse(status_code=429, content={"detail": _PAIR_MSG_LOCKED, "security_gate": {"is_locked": True}})

    # 2. Over HTTPS the login must be locked to a device key; refuse before any code can be spent
    pubkey = ""
    if is_https:
        if not (req.public_key and tls.parse_device_public_key(req.public_key)):
            return JSONResponse(
                status_code=400,
                content={"detail": "This browser couldn't create a secure device key. Please use Safari or Chrome."},
            )
        pubkey = req.public_key

    async with _PAIR_LOCK:
        if get_security_gate_status(seal_id)["is_locked"]:
            gate = record_security_gate_failure(seal_id, effective_ip, ua)
            await ws_hub.broadcast_to_admins("security_gate_updated", gate)
            return JSONResponse(status_code=429, content={"detail": _PAIR_MSG_LOCKED, "security_gate": {"is_locked": True}})

        # Either the rotating code or one of the Host's one-time guest codes
        provisional_name = re.sub(r"[\x00-\x1f\x7f<>]", "", (req.device_name or "")).strip()[:80] or _guess_friendly_device_name(ua, effective_ip)
        # 3. Check the code. A match is invalidated on the spot (scrypt runs off the event loop).
        rotating_ok = await asyncio.to_thread(code_manager.verify_and_consume, req.code)
        guest_code_id = None if rotating_ok else await asyncio.to_thread(consume_guest_code, req.code, provisional_name)
        if not rotating_ok and guest_code_id is None:
            gate = record_security_gate_failure(seal_id, effective_ip, ua)
            await ws_hub.broadcast_to_admins("security_gate_updated", gate)
            if gate["is_locked"]:
                # A fresh code every time a lockout starts
                new_code = code_manager.rotate_now()
                await ws_hub.broadcast_to_code_viewers("verification_code_rotated", new_code)
                return JSONResponse(status_code=429, content={"detail": _PAIR_MSG_LOCKED, "security_gate": {"is_locked": True}})
            return JSONResponse(status_code=401, content={"detail": _PAIR_MSG_WRONG, "security_gate": {"is_locked": False}})

        # Valid code: register the device (binding its key when one was sent over HTTPS) and reset the gate
        friendly_name = provisional_name
        created = register_remote_device(
            device_name=friendly_name,
            user_agent=ua,
            client_ip=effective_ip,
            allow_admin=False,
            device_pubkey=pubkey,
        )
        raw_token = created.pop("raw_token")
        if guest_code_id is not None:
            set_guest_code_device(guest_code_id, created.get("device_id", ""))
        reset_gate = reset_security_gate_state(
            seal_id, reason=f"Device '{friendly_name}' ({effective_ip}) paired successfully."
        )
        # The used code is already gone; also retire the other outstanding rotating code (t / t-1)
        new_code = code_manager.rotate_now()

    add_security_audit_log(
        event_type="DEVICE_PAIRED_SUCCESS",
        client_ip=effective_ip,
        user_agent=ua,
        detail=f"Device '{friendly_name}' ({created.get('device_id')}) paired with "
        + ("a one-time guest code." if guest_code_id is not None else "the rotating 8-character code."),
    )
    if guest_code_id is not None:
        await ws_hub.broadcast_to_host("guest_codes_updated", {"guest_codes": list_guest_codes()})
    await ws_hub.broadcast_to_code_viewers("verification_code_rotated", new_code)
    await ws_hub.broadcast_to_admins("security_gate_updated", reset_gate)
    await ws_hub.broadcast_to_host(
        "devices_updated",
        {"event": "device_paired", "device": created, "devices": list_remote_devices()},
    )
    await ws_hub.broadcast_profiles({"profiles": list_user_profiles()})

    # The token only ever travels as an HttpOnly cookie; it is never handed to page scripts.
    resp = JSONResponse(
        {
            "ok": True,
            "device": {"device_id": created.get("device_id"), "device_name": friendly_name, "key_bound": bool(pubkey)},
        }
    )
    _device_cookie(resp, raw_token, request)
    return resp


# ==================== DEVICE KEYS (HTTPS) ====================
# A key-bound device's cookie lasts KEY_SESSION_TTL_SEC. To keep going (or to sign back in after the
# cookie expired) the browser signs a one-time challenge with its unexportable WebCrypto key. A copied
# cookie therefore dies within minutes and can never be renewed on another device.
_KEY_NONCES: Dict[str, tuple] = {}
_NONCE_TTL_SEC = 60
_MAX_PENDING_NONCES = 2000


def _prune_nonces() -> None:
    now = time.time()
    for n in [n for n, (_, exp) in _KEY_NONCES.items() if exp < now]:
        _KEY_NONCES.pop(n, None)
    while len(_KEY_NONCES) > _MAX_PENDING_NONCES:
        _KEY_NONCES.pop(next(iter(_KEY_NONCES)))


def _require_secure_transport(request: Request) -> None:
    peer = (request.client.host if request.client else "") or ""
    if request.url.scheme != "https" and peer not in _LOOPBACK_PEERS:
        raise HTTPException(status_code=400, detail="Device keys require an HTTPS connection.")


@app.post("/api/v1/auth/challenge")
async def api_key_challenge(request: Request, req: ChallengeRequest) -> Dict[str, Any]:
    """One-time nonce for a key login. Issued for any id so device ids can't be probed."""
    _require_secure_transport(request)
    _prune_nonces()
    nonce = secrets.token_urlsafe(32)
    _KEY_NONCES[nonce] = (req.device_id, time.time() + _NONCE_TTL_SEC)
    return {"nonce": nonce}


@app.post("/api/v1/auth/key-login")
async def api_key_login(request: Request, req: KeyLoginRequest) -> Response:
    _require_secure_transport(request)
    entry = _KEY_NONCES.pop(req.nonce, None)
    ctx = getattr(request.state, "device_ctx", None) or {}
    fail = JSONResponse(status_code=401, content={"detail": "Device key not recognized."})
    if not entry or entry[0] != req.device_id or entry[1] < time.time():
        return fail
    pub_b64 = get_device_pubkey(req.device_id)
    spki = tls.parse_device_public_key(pub_b64) if pub_b64 else None
    try:
        sig = base64.b64decode(req.signature, validate=True)
    except Exception:
        sig = b""
    ok = bool(spki) and await asyncio.to_thread(tls.verify_device_signature, spki, req.nonce.encode(), sig)
    if not ok:
        add_security_audit_log(
            event_type="DEVICE_KEY_LOGIN_FAILED",
            client_ip=ctx.get("client_ip", ""),
            user_agent=request.headers.get("user-agent", ""),
            detail=f"Signed login for device id '{req.device_id[:40]}' failed verification.",
        )
        return fail
    token = issue_device_session(req.device_id)
    if not token:
        return fail
    resp = JSONResponse({"ok": True, "session_ttl_sec": KEY_SESSION_TTL_SEC})
    _device_cookie(resp, token, request)
    return resp


@app.post("/api/v1/auth/bind-key")
async def api_bind_device_key(request: Request, req: BindKeyRequest) -> Response:
    """Upgrades an already-paired device to a device-bound key (first HTTPS visit after the upgrade)."""
    ctx = require_authenticated_device(request)
    if ctx["is_host"]:
        raise HTTPException(status_code=400, detail="The Host does not use device keys.")
    if request.url.scheme != "https":
        raise HTTPException(status_code=400, detail="Device keys require an HTTPS connection.")
    if not tls.parse_device_public_key(req.public_key):
        raise HTTPException(status_code=400, detail="Invalid device key.")
    result = bind_device_key(ctx["device_id"], req.public_key)
    if result == "already_bound":
        # A second key for the same login means the cookie exists in two places.
        revoke_remote_device(ctx["device_id"])
        add_security_audit_log(
            event_type="DEVICE_KEY_CONFLICT",
            client_ip=ctx.get("client_ip", ""),
            user_agent=request.headers.get("user-agent", ""),
            detail=f"'{ctx.get('device_name')}' tried to bind a second device key; its cookie was copied. Device revoked.",
        )
        await ws_hub.broadcast_to_host(
            "security_alert",
            {"kind": "key_conflict", "message": f"A copied login for '{ctx.get('device_name')}' tried to register "
             "a second device key. The device was revoked and must pair again."},
        )
        await ws_hub.broadcast_to_host("devices_updated", {"event": "device_revoked", "devices": list_remote_devices()})
        return JSONResponse(status_code=409, content={"detail": "This device must pair again."})
    if result != "bound":
        raise HTTPException(status_code=404, detail="Device not found.")
    token = issue_device_session(ctx["device_id"])
    resp = JSONResponse({"ok": True, "session_ttl_sec": KEY_SESSION_TTL_SEC})
    if token:
        _device_cookie(resp, token, request)
    await ws_hub.broadcast_to_host("devices_updated", {"event": "device_key_bound", "devices": list_remote_devices()})
    return resp


# ==================== CERTIFICATE INSTALL (/trust) ====================
@app.get("/trust/pixelbro-ca.mobileconfig")
async def api_trust_mobileconfig() -> Response:
    return Response(
        content=tls.ca_mobileconfig(),
        media_type="application/x-apple-aspen-config",
        headers={"Content-Disposition": 'attachment; filename="PIXELBRO-Secure-Connection.mobileconfig"'},
    )


@app.get("/trust/pixelbro-ca.crt")
async def api_trust_ca_cert() -> Response:
    return Response(
        content=tls.ca_der(),
        media_type="application/x-x509-ca-cert",
        headers={"Content-Disposition": 'attachment; filename="PIXELBRO-Root-CA.crt"'},
    )


@app.get("/trust")
async def api_trust_page(request: Request) -> HTMLResponse:
    return render_trust_page(request)


# ==================== ONE-TIME GUEST CODES (Host only) ====================
@app.get("/api/v1/host/guest-codes")
async def api_list_guest_codes(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    return {"guest_codes": list_guest_codes()}


@app.post("/api/v1/host/guest-codes/regenerate")
async def api_regenerate_guest_codes(request: Request) -> Response:
    require_strict_host_device(request)
    codes = await asyncio.to_thread(regenerate_guest_codes)  # scrypt-hashes each code
    add_security_audit_log(
        event_type="GUEST_CODES_REGENERATED",
        client_ip="Host",
        user_agent=request.headers.get("user-agent", ""),
        detail="Host generated a new set of one-time guest codes; previous unused codes no longer work.",
    )
    # Other Host windows only learn the status; the codes themselves go to this response alone, once
    await ws_hub.broadcast_to_host("guest_codes_updated", {"guest_codes": list_guest_codes()})
    response = JSONResponse({"ok": True, "guest_codes": codes, "shown_once": True})
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/v1/host/security-gate")
async def api_host_get_security_gate(request: Request, event_type: str = "") -> Dict[str, Any]:
    require_admin_or_host(request)
    event_type = event_type.strip()[:64]
    # A filtered view reaches further back than the latest 35, since one type can be sparse
    return {
        "security_gate": get_security_gate_status(),
        "audit_logs": list_security_audit_logs(limit=100 if event_type else 35, event_type=event_type or None),
        "event_types": list_security_event_types(),
        "event_type": event_type,
    }


@app.post("/api/v1/host/security-gate/reset")
async def api_host_reset_security_gate(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    reset_gate = reset_security_gate_state(reason="Manual reset by Host MacBook Pro operator.")
    await ws_hub.broadcast_to_admins("security_gate_updated", reset_gate)
    return {
        "ok": True,
        "security_gate": reset_gate,
        "audit_logs": list_security_audit_logs(limit=35),
    }


@app.post("/api/v1/host/security-gate/clear-log")
async def api_host_clear_security_log(request: Request) -> Dict[str, Any]:
    """Empties the intrusion log. One entry stays behind to record that it was cleared."""
    require_strict_host_device(request)
    removed = clear_security_audit_logs()
    add_security_audit_log(event_type="AUDIT_LOG_CLEARED", client_ip="Host", user_agent=request.headers.get("user-agent", ""),
                           detail=f"The Host cleared the intrusion log ({removed} entries).")
    return {"ok": True, "removed": removed, "audit_logs": list_security_audit_logs(limit=35),
            "event_types": list_security_event_types()}


@app.get("/api/v1/host/verification-code")
async def api_host_get_verification_code(request: Request) -> Dict[str, Any]:
    require_show_code_or_host(request)
    pub_ip = await get_public_ip()
    lan_ip = get_lan_ip()
    port = SERVER_PORT
    domain = public_cert.configured_domain() if public_cert.has_certificate() else ""
    return {
        **code_manager.get_current_code_info(),
        "lan_ip": lan_ip,
        "public_ip": pub_ip,
        **(
            {
                # Trusted Let's Encrypt certificate: one name everywhere, nothing to install on devices.
                "lan_url": f"https://{domain}:{port}",
                "public_url": f"https://{domain}:{port}",
                "trust_url": "Not needed — trusted certificate (Let's Encrypt)",
                "ca_fingerprint": "Not needed — trusted certificate (Let's Encrypt)",
            }
            if domain
            else {
                "lan_url": f"https://{lan_ip}:{port}",
                "public_url": f"https://{pub_ip}:{port}" if pub_ip != "Unavailable" else f"Configure Port Forwarding (TCP {port})",
                "trust_url": f"https://{lan_ip}:{port}/trust",
                "ca_fingerprint": tls.ca_fingerprint(),
            }
        ),
    }


@app.post("/api/v1/host/verification-code/rotate")
async def api_host_rotate_verification_code(request: Request) -> Dict[str, Any]:
    require_show_code_or_host(request)
    return code_manager.rotate_now()


@app.get("/api/v1/devices")
async def api_list_remote_devices(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    return {"devices": list_remote_devices(), "profiles": list_user_profiles()}


@app.patch("/api/v1/devices/{device_id}")
async def api_update_remote_device(
    request: Request, device_id: str, req: DevicePermissionUpdateRequest
) -> Dict[str, Any]:
    # Only the physical Host MacBook Pro can grant/revoke Admin Settings or Verification Code visibility for remote devices
    host_ctx = require_strict_host_device(request)
    if req.allow_op is not None and not host_ctx.get("is_physical_host"):
        raise HTTPException(status_code=403, detail="Only the host Mac itself can grant or remove OP mode.")
    if req.profile_id is not None and req.profile_id.strip() and not get_user_profile(req.profile_id.strip()):
        raise HTTPException(status_code=400, detail="Unknown profile_id.")
    updated = update_remote_device_permissions(
        device_id=device_id,
        allow_admin=req.allow_admin,
        allow_show_code=req.allow_show_code,
        device_name=req.device_name,
        profile_id=req.profile_id,
        allow_op=req.allow_op,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Device not found")

    changes = []
    if req.allow_admin is not None:
        changes.append(f"admin={'ON' if req.allow_admin else 'OFF'}")
    if req.allow_show_code is not None:
        changes.append(f"show_code={'ON' if req.allow_show_code else 'OFF'}")
    if req.allow_op is not None:
        changes.append(f"op_mode_allowed={'ON' if req.allow_op else 'OFF'}")
    if req.profile_id is not None:
        changes.append(f"profile={req.profile_id.strip()[:40]}")
    if changes:
        add_security_audit_log(
            event_type="DEVICE_PERMISSIONS_CHANGED",
            client_ip=host_ctx.get("client_ip", ""),
            user_agent=request.headers.get("user-agent", ""),
            detail=f"Host updated device {device_id[:40]}: {', '.join(changes)}",
        )

    device_payload = {
        "device_id": device_id,
        "allow_admin": bool(updated["allow_admin"]),
        "allow_show_code": bool(updated.get("allow_show_code", 0)),
        "allow_op": bool(updated.get("allow_op", 0)),
        "op_mode": bool(updated.get("op_mode", 0)),
        "profile_id": updated.get("profile_id") or GUEST_PROFILE_ID,
        "active_profile": get_user_profile(updated.get("profile_id") or GUEST_PROFILE_ID),
        "device_name": updated["device_name"],
    }
    # The full device roster (IPs, user agents) goes to the Host only; the affected device gets just its own flags
    await ws_hub.broadcast_device_event(
        "device_permissions_changed",
        {**device_payload, "devices": list_remote_devices()},
        device_id,
        device_payload,
    )
    await ws_hub.broadcast_profiles({"profiles": list_user_profiles()})
    await ws_hub.broadcast_chats_updated()
    return {"ok": True, "device": updated}


class OpModeRequest(BaseModel):
    enabled: bool


@app.post("/api/v1/auth/op-mode")
async def api_set_op_mode(request: Request, req: OpModeRequest) -> Dict[str, Any]:
    """A device the Host allowed switches itself into (or out of) OP mode: full host controls."""
    ctx = require_authenticated_device(request)
    if ctx.get("is_physical_host") or not ctx.get("device_id"):
        raise HTTPException(status_code=400, detail="The host Mac is always the host.")
    if req.enabled and not ctx.get("can_op"):
        raise HTTPException(status_code=403, detail="The host hasn't allowed OP mode for this device.")
    if req.enabled and not ctx.get("key_bound"):
        raise HTTPException(status_code=403, detail="OP mode needs a device-key login. Pair this device again over HTTPS.")
    updated = set_device_op_mode(ctx["device_id"], req.enabled)
    if updated is None:
        raise HTTPException(status_code=403, detail="The host hasn't allowed OP mode for this device.")
    add_security_audit_log(
        event_type="OP_MODE_ENTERED" if req.enabled else "OP_MODE_EXITED",
        client_ip=ctx.get("client_ip", ""),
        user_agent=request.headers.get("user-agent", ""),
        detail=f"Device '{ctx.get('device_name', '')}' ({ctx['device_id']}) {'entered' if req.enabled else 'left'} OP mode (second host).",
    )
    if req.enabled:
        await ws_hub.broadcast_to_host(
            "security_alert",
            {"kind": "op_mode", "message": f"'{ctx.get('device_name', 'A device')}' entered OP mode and now has host controls."},
        )
    await ws_hub.broadcast_to_host("devices_updated", {"event": "op_mode", "devices": list_remote_devices()})
    return {"ok": True, "op_mode": bool(updated.get("op_mode"))}


# ==================== USER PROFILES & AI DOSSIERS ENDPOINTS ====================
@app.get("/api/v1/profiles")
async def api_list_profiles(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    return {"profiles": profiles_for_viewer(ctx)}


@app.post("/api/v1/profiles")
async def api_create_profile(request: Request, req: UserProfileCreateRequest) -> Dict[str, Any]:
    require_strict_host_device(request)
    created = create_user_profile(**req.model_dump())
    await ws_hub.broadcast_profiles({"profiles": list_user_profiles(), "updated_profile": created})
    return {"ok": True, "profile": created, "profiles": list_user_profiles()}


@app.patch("/api/v1/profiles/{profile_id}")
async def api_update_profile(
    request: Request, profile_id: str, req: UserProfileUpdateRequest
) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    # Each profile is ONLY allowed to edit their own profile; ONLY the physical Host computer can edit all profiles
    if not (ctx["is_host"] or profile_id == ctx.get("profile_id")):
        raise HTTPException(
            status_code=403,
            detail="Access Denied: You can only edit your own user profile. All other profiles are locked to the Host computer.",
        )
    updated = update_user_profile(profile_id=profile_id, **req.model_dump())
    if not updated:
        raise HTTPException(status_code=404, detail="User profile not found")
    await ws_hub.broadcast_profiles({"profiles": list_user_profiles(), "updated_profile": updated})
    return {"ok": True, "profile": updated, "profiles": profiles_for_viewer(ctx)}


@app.get("/api/v1/profiles/{profile_id}/public-view")
async def api_profile_public_view(request: Request, profile_id: str) -> Dict[str, Any]:
    """Exactly what another household member's device receives for this profile, built by the same filter, plus
    the one detail PixelBro itself keeps in mind about this person when others are talking in the same chat."""
    ctx = require_authenticated_device(request)
    if not (ctx["is_host"] or profile_id == ctx.get("profile_id")):
        raise HTTPException(status_code=403, detail="You can only preview your own profile.")
    profile = get_user_profile(profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="User profile not found")
    outsider = {"is_host": False, "profile_id": ""}
    return {
        "ok": True,
        "profile": profile_for_viewer(profile, outsider),
        "in_shared_chats": {"humor_and_tone": _scrub_ips(profile.get("humor_and_tone") or "")},
    }


@app.post("/api/v1/profiles/{profile_id}/analyze")
async def api_analyze_profile_history(request: Request, profile_id: str) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    # Each profile is ONLY allowed to analyze their own profile; ONLY the physical Host computer can analyze all profiles
    if not (ctx["is_host"] or profile_id == ctx.get("profile_id")):
        raise HTTPException(
            status_code=403,
            detail="Access Denied: You can only analyze your own user profile. All other profiles are locked to the Host computer.",
        )
    analyzed = await orchestrator.analyze_and_rebuild_profile_from_history(profile_id)
    if not analyzed:
        raise HTTPException(status_code=404, detail="User profile not found")
    await ws_hub.broadcast_profiles({"profiles": list_user_profiles(), "updated_profile": analyzed})
    return {"ok": True, "profile": analyzed, "profiles": profiles_for_viewer(ctx)}


@app.delete("/api/v1/profiles/{profile_id}")
async def api_delete_profile(request: Request, profile_id: str) -> Dict[str, Any]:
    require_strict_host_device(request)
    if profile_id == "usr-host":
        raise HTTPException(status_code=400, detail="Cannot delete the primary Host Creator profile.")
    if profile_id == GUEST_PROFILE_ID:
        raise HTTPException(status_code=400, detail="Cannot delete the built-in Guest profile.")
    delete_user_profile(profile_id)
    await ws_hub.broadcast_profiles({"profiles": list_user_profiles()})
    return {"ok": True, "profiles": list_user_profiles()}


@app.delete("/api/v1/devices/{device_id}")
async def api_revoke_remote_device(request: Request, device_id: str) -> Dict[str, Any]:
    require_strict_host_device(request)
    revoke_remote_device(device_id)
    await ws_hub.broadcast_device_event(
        "device_revoked",
        {"device_id": device_id, "devices": list_remote_devices()},
        device_id,
        {"device_id": device_id},
    )
    # Terminate the revoked device's live sessions right away (the HTTP token is already invalid)
    await ws_hub.drop_device(device_id)
    add_security_audit_log(
        event_type="DEVICE_REVOKED",
        client_ip=(getattr(request.state, "device_ctx", {}) or {}).get("client_ip", ""),
        user_agent=request.headers.get("user-agent", ""),
        detail=f"Host revoked device {device_id[:40]}.",
    )
    return {"ok": True}


# ==================== HOST-ONLY SERVER RESTART & SHUTDOWN ====================
POWEROFF_FLAG_FILE = PROJECT_ROOT / ".pixelbro_poweroff"


@app.post("/api/v1/system/restart")
async def api_system_restart(request: Request) -> Dict[str, Any]:
    host_ctx = require_strict_host_device(request)
    try:
        if POWEROFF_FLAG_FILE.exists():
            POWEROFF_FLAG_FILE.unlink()
    except OSError:
        pass

    add_security_audit_log(
        event_type="SERVER_RESTART_INITIATED",
        client_ip=host_ctx.get("client_ip", ""),
        user_agent=request.headers.get("user-agent", ""),
        detail="Host MacBook Pro operator triggered full PixelBro process restart and multi-device reload.",
    )

    await ws_hub.broadcast(
        "force_reload",
        {"reason": "server_restarted", "server_boot_id": SERVER_BOOT_ID},
    )

    async def _delayed_restart() -> None:
        await asyncio.sleep(0.35)
        if "1" not in (os.environ.get("PIXELBRO_SUPERVISED"), os.environ.get("JARVIS_SUPERVISED")):
            subprocess.Popen(
                ["/bin/zsh", "-c", f"sleep 0.7 && exec '{PROJECT_ROOT / 'start_pixelbro.sh'}'"],
                cwd=str(PROJECT_ROOT),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        os.kill(os.getpid(), signal.SIGTERM)

    asyncio.create_task(_delayed_restart())
    return {
        "ok": True,
        "message": "Restarting PixelBro server process and reloading all connected devices...",
    }


@app.post("/api/v1/system/shutdown")
async def api_system_shutdown(request: Request) -> Dict[str, Any]:
    require_physical_host(request)  # an OP device couldn't start PixelBro again afterwards
    settings = get_settings()

    # Also the pre-rebrand flag: the supervisor loop running since then (start_jarvis.sh) still watches it
    for flag in (POWEROFF_FLAG_FILE, PROJECT_ROOT / ".jarvis_poweroff"):
        try:
            flag.write_text("1", encoding="utf-8")
        except OSError:
            pass

    await ws_hub.broadcast(
        "system_shutdown",
        {"message": "PixelBro Brain Server is powering down and releasing Unified Memory..."},
    )

    for slot_name in ("main", "coding", "reasoning"):
        slot_cfg = settings.get("models", {}).get(slot_name)
        if slot_cfg:
            try:
                await runtime_manager.unload_model(slot_name, slot_cfg)
            except Exception:
                pass

    async def _delayed_exit() -> None:
        await asyncio.sleep(0.6)
        os.kill(os.getpid(), signal.SIGTERM)

    asyncio.create_task(_delayed_exit())
    return {
        "ok": True,
        "message": "All resident models unloaded from M1 Pro Unified Memory. PixelBro server shutting down now.",
    }


# ==================== TELEMETRY, CHAT & CAPABILITIES ====================
@app.get("/api/v1/telemetry")
async def api_telemetry(
    request: Request, since_msg_id: int = 0, chat_id: str = "chat-main"
) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    telemetry = await runtime_manager.get_telemetry()
    lan_ip = get_lan_ip()
    active_prof_id, is_host = _viewer(ctx)
    resolved_chat_id = (chat_id or "").strip() or "chat-main"
    target_thread = get_chat_thread(resolved_chat_id)
    new_msgs: List[Dict[str, Any]] = []
    if target_thread and can_access_chat_thread(target_thread, active_prof_id, is_host):
        all_msgs = list_messages(limit=80, chat_id=resolved_chat_id)
        new_msgs = [m for m in all_msgs if m.get("id", 0) > since_msg_id] if since_msg_id >= 0 else []

    tasks = list_tasks()
    memories = list_memories()
    profiles = list_user_profiles()
    chats = list_chat_threads(profile_id=active_prof_id, is_host=is_host)
    prof_sig = round(max([p.get("updated_at", 0) for p in profiles] or [0]), 1)
    chat_sig = round(max([c.get("updated_at", 0) for c in chats] or [0]), 1)
    sync_signature = f"{len(tasks)}:{sum(t['completed'] for t in tasks)}:{len(memories)}:{len(profiles)}:{prof_sig}:{len(chats)}:{chat_sig}"

    origin = f"{public_cert.configured_domain() if public_cert.has_certificate() else lan_ip}:{SERVER_PORT}"
    out = {
        **telemetry,
        "server_boot_id": SERVER_BOOT_ID,
        "lan_ip": lan_ip if ctx["is_host"] else "",
        "ios_endpoint": f"https://{origin}/api/v1/chat",
        "ws_endpoint": f"wss://{origin}/ws",
        "session": _public_ctx(ctx),
        "new_messages": [message_for_viewer(m, ctx) for m in new_msgs],
        "jobs": jobs_for_viewer(ctx),
        "sync_signature": sync_signature,
    }
    if ctx["is_host"] or ctx.get("can_show_code"):
        out["host_verification"] = code_manager.get_current_code_info()
    return out


@app.get("/api/v1/chats")
async def api_list_chats(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    active_prof_id, is_host = _viewer(ctx)
    return {"chats": list_chat_threads(profile_id=active_prof_id, is_host=is_host)}


@app.post("/api/v1/chats")
async def api_create_chat(request: Request, req: ChatThreadCreateRequest) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    active_prof_id, is_host = _viewer(ctx)
    owned = sum(
        1
        for c in list_chat_threads(profile_id=active_prof_id, is_host=True)
        if c.get("owner_profile_id") == active_prof_id and c.get("chat_id") != "chat-main"
    )
    if owned >= MAX_CHATS_PER_PROFILE:
        raise HTTPException(
            status_code=429,
            detail=f"Chat limit reached ({MAX_CHATS_PER_PROFILE}). Delete an old chat before creating a new one.",
        )
    created = create_chat_thread(
        title=req.title,
        owner_profile_id=active_prof_id,
        is_locked=bool(req.is_locked or req.is_ephemeral),
        icon=req.icon,
        is_ephemeral=bool(req.is_ephemeral),
    )
    await ws_hub.broadcast_chats_updated(updated_chat=created)
    return {
        "ok": True,
        "chat": created,
        "chats": list_chat_threads(profile_id=active_prof_id, is_host=is_host),
    }


@app.patch("/api/v1/chats/{chat_id}")
async def api_update_chat(
    request: Request, chat_id: str, req: ChatThreadUpdateRequest
) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    active_prof_id, is_host = _viewer(ctx)

    existing = get_chat_thread(chat_id)
    if not existing or not can_access_chat_thread(existing, active_prof_id, is_host):
        raise HTTPException(
            status_code=403,
            detail="Access Denied: This chat is locked to another profile.",
        )

    if chat_id == "chat-main" and (req.is_locked is True or req.is_ephemeral is True):
        raise HTTPException(
            status_code=400,
            detail="The Main Neural Channel cannot be locked or set to ephemeral.",
        )

    # If the chat is already locked, only the profile that locked it or the Host computer can unlock/edit it
    if existing.get("is_locked") and not (
        is_host or existing.get("owner_profile_id") == active_prof_id
    ):
        raise HTTPException(
            status_code=403,
            detail="Access Denied: Only the profile owner can modify a locked chat.",
        )

    # When a user locks a chat to their profile, bind owner_profile_id to their profile (unless Host is locking another user's private chat)
    new_owner_id: Optional[str] = None
    if (req.is_locked is True or req.is_ephemeral is True) and chat_id != "chat-main":
        if not is_host or not existing.get("is_locked"):
            new_owner_id = active_prof_id

    updated = update_chat_thread(
        chat_id=chat_id,
        title=req.title,
        is_locked=False if chat_id == "chat-main" else req.is_locked,
        owner_profile_id="usr-host" if chat_id == "chat-main" else new_owner_id,
        icon=req.icon,
        is_ephemeral=False if chat_id == "chat-main" else req.is_ephemeral,
    )
    await ws_hub.broadcast_chats_updated(updated_chat=updated)
    return {
        "ok": True,
        "chat": updated,
        "chats": list_chat_threads(profile_id=active_prof_id, is_host=is_host),
    }


@app.delete("/api/v1/chats/{chat_id}")
async def api_delete_chat(request: Request, chat_id: str) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    active_prof_id, is_host = _viewer(ctx)

    if chat_id == "chat-main":
        raise HTTPException(
            status_code=400, detail="Cannot delete the primary Main Neural Channel."
        )

    existing = get_chat_thread(chat_id)
    if not existing or not can_access_chat_thread(existing, active_prof_id, is_host):
        raise HTTPException(status_code=404, detail="Chat not found or access denied.")

    if not (is_host or existing.get("owner_profile_id") == active_prof_id):
        raise HTTPException(
            status_code=403,
            detail="Access Denied: Only the creator of this chat can delete it.",
        )

    # Remote deletions go to the Host's archive (restorable); Host deletions and private RAM-only
    # chats are erased outright.
    archived = False
    if not is_host and not existing.get("is_ephemeral"):
        prof = get_user_profile(active_prof_id) or {}
        who = prof.get("display_name") or "Unknown user"
        archived = archive_chat_thread(chat_id, f"{who} ({ctx.get('device_name') or 'remote device'})")
    if not archived:
        delete_chat_thread(chat_id)
    await ws_hub.broadcast_chats_updated(deleted_chat_id=chat_id)
    if archived:
        await ws_hub.broadcast_to_host("archive_updated", {"archived": list_archived_chat_threads()})
    return {
        "ok": True,
        "chats": list_chat_threads(profile_id=active_prof_id, is_host=is_host),
    }


# ==================== HOST-ONLY CHAT ARCHIVE ====================
def _archived_chat_or_404(chat_id: str) -> Dict[str, Any]:
    thread = get_chat_thread(chat_id)
    if not thread or not thread.get("is_archived"):
        raise HTTPException(status_code=404, detail="Archived chat not found.")
    return thread


async def _broadcast_archive_change() -> None:
    await ws_hub.broadcast_to_host("archive_updated", {"archived": list_archived_chat_threads()})


@app.get("/api/v1/archive/chats")
async def api_list_archived_chats(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    return {"archived": list_archived_chat_threads()}


@app.get("/api/v1/archive/chats/{chat_id}/messages")
async def api_archived_chat_messages(request: Request, chat_id: str, limit: int = 40) -> Dict[str, Any]:
    require_strict_host_device(request)
    _archived_chat_or_404(chat_id)
    return {"messages": list_messages(limit=max(1, min(limit, 200)), chat_id=chat_id)}


@app.patch("/api/v1/archive/chats/{chat_id}")
async def api_edit_archived_chat(request: Request, chat_id: str, req: ChatThreadUpdateRequest) -> Dict[str, Any]:
    require_strict_host_device(request)
    _archived_chat_or_404(chat_id)
    # Only cosmetic edits while archived; lock/privacy is managed after restoring.
    updated = update_chat_thread(chat_id=chat_id, title=req.title, icon=req.icon)
    await _broadcast_archive_change()
    return {"ok": True, "chat": updated, "archived": list_archived_chat_threads()}


@app.post("/api/v1/archive/chats/{chat_id}/restore")
async def api_restore_archived_chat(request: Request, chat_id: str) -> Dict[str, Any]:
    require_strict_host_device(request)
    _archived_chat_or_404(chat_id)
    restored = restore_chat_thread(chat_id)
    await ws_hub.broadcast_chats_updated(updated_chat=restored)
    await _broadcast_archive_change()
    return {"ok": True, "chat": restored, "archived": list_archived_chat_threads()}


@app.delete("/api/v1/archive/chats/{chat_id}")
async def api_purge_archived_chat(request: Request, chat_id: str) -> Dict[str, Any]:
    require_strict_host_device(request)
    _archived_chat_or_404(chat_id)
    delete_chat_thread(chat_id)
    await _broadcast_archive_change()
    return {"ok": True, "archived": list_archived_chat_threads()}


@app.get("/api/v1/catalog")
async def api_catalog(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    installed_ollama = await runtime_manager.list_installed_ollama_models()
    settings = get_settings()
    cli_previews = {}
    for slot, cfg in settings.get("models", {}).items():
        if slot != "diffusion":
            cli_previews[slot] = runtime_manager.build_llama_cpp_command(
                cfg, port=settings["memory_management"].get("llama_server_port", 8089)
            )
    return {
        "hardware": HARDWARE_SPEC,
        "recommended": RECOMMENDED_MODELS,
        "installed_ollama_models": installed_ollama,
        "llama_cpp_cli_previews": cli_previews,
    }


@app.get("/api/v1/settings")
async def api_get_settings(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    return get_settings()


@app.post("/api/v1/settings")
async def api_save_settings(request: Request, payload: Dict[str, Any]) -> Dict[str, Any]:
    require_admin_or_host(request)
    updated = save_settings(payload)
    await ws_hub.broadcast_to_admins("settings_updated", updated)
    return updated


def _accessible_thread_or_403(ctx: Dict[str, Any], chat_id: str) -> Dict[str, Any]:
    thread = get_chat_thread(chat_id)
    if not thread or not can_access_chat_thread(thread, *_viewer(ctx)):
        raise HTTPException(status_code=403, detail="Access Denied: This chat is locked to another profile.")
    return thread


@app.get("/api/v1/messages")
async def api_list_messages(request: Request, chat_id: str = "chat-main") -> List[Dict[str, Any]]:
    ctx = require_authenticated_device(request)
    resolved_chat_id = (chat_id or "").strip() or "chat-main"
    _accessible_thread_or_403(ctx, resolved_chat_id)
    msgs = list_messages(limit=80, chat_id=resolved_chat_id)
    ratings = get_feedback_for_messages(
        [m["id"] for m in msgs if m.get("role") == "assistant" and m.get("id")], _viewer(ctx)[0]
    )
    for m in msgs:
        if m.get("id") in ratings:
            m["my_feedback"] = ratings[m["id"]]
    return [message_for_viewer(m, ctx) for m in msgs]


class MessageEditRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=12000)
    route_override: str = Field(default="auto", max_length=32)


class MessageFeedbackRequest(BaseModel):
    rating: int = Field(..., ge=-1, le=1)
    comment: str = Field(default="", max_length=500)


@app.post("/api/v1/chats/{chat_id}/messages/{message_id}/edit")
async def api_edit_message(request: Request, chat_id: str, message_id: int, req: MessageEditRequest) -> Dict[str, Any]:
    """
    Edit-and-resend: replaces your most recent message in a chat, drops everything after it, and asks
    PixelBro again. Only the latest user message can be edited, and only by the profile that sent it.
    """
    ctx = require_authenticated_device(request)
    thread = _accessible_thread_or_403(ctx, chat_id)
    msg = get_message(message_id, chat_id)
    if not msg or msg.get("role") != "user":
        raise HTTPException(status_code=404, detail="Message not found.")
    if (msg.get("metadata") or {}).get("profile_id") != _viewer(ctx)[0]:
        raise HTTPException(status_code=403, detail="You can only edit your own messages.")
    latest = get_latest_user_message(chat_id)
    if not latest or latest.get("id") != message_id:
        raise HTTPException(status_code=409, detail="Only your most recent message in this chat can be edited.")
    if not req.content.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    delete_messages_from(chat_id, message_id)
    await ws_hub.broadcast_for_chat(
        "messages_truncated", {"chat_id": chat_id, "from_message_id": message_id}, thread
    )
    route = req.route_override or (msg.get("metadata") or {}).get("route_override") or "auto"
    # Return both halves of the new exchange so the editing device can redraw without relying on WebSocket events.
    capture: Dict[str, Any] = {}
    reply = await _run_chat_prompt(ctx, req.content, route, chat_id, capture=capture)
    return {"replaced_from_id": message_id, "user_message": capture.get("user_message"), "reply": reply}


@app.post("/api/v1/chats/{chat_id}/messages/{message_id}/feedback")
async def api_message_feedback(
    request: Request, chat_id: str, message_id: int, req: MessageFeedbackRequest
) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    thread = _accessible_thread_or_403(ctx, chat_id)
    if thread.get("is_ephemeral"):
        raise HTTPException(status_code=400, detail="Private chats are not stored, so their replies can't be rated.")
    msg = get_message(message_id, chat_id)
    if not msg or msg.get("role") != "assistant":
        raise HTTPException(status_code=404, detail="Only PixelBro replies can be rated.")
    set_message_feedback(message_id, chat_id, _viewer(ctx)[0], req.rating, req.comment)
    orchestrator.maybe_update_preferences()
    return {"ok": True, "message_id": message_id, "rating": req.rating, "stats": feedback_stats()}


# ==================== LEARNED PREFERENCES (Host + Admin devices) ====================
class PreferenceGuideRequest(BaseModel):
    guide: str = Field(default="", max_length=3000)


@app.get("/api/v1/preferences")
async def api_get_preferences(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    return {"preferences": get_learned_preferences(), "stats": feedback_stats()}


@app.put("/api/v1/preferences")
async def api_set_preferences(request: Request, req: PreferenceGuideRequest) -> Dict[str, Any]:
    require_admin_or_host(request)
    prefs = save_learned_preferences(req.guide, get_learned_preferences().get("based_on", 0))
    await ws_hub.broadcast_to_admins("preferences_updated", {"preferences": prefs, "stats": feedback_stats()})
    return {"ok": True, "preferences": prefs, "stats": feedback_stats()}


@app.post("/api/v1/preferences/rebuild")
async def api_rebuild_preferences(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    res = await orchestrator.synthesize_preferences()
    if not res.get("ok"):
        raise HTTPException(status_code=409, detail=res.get("error", "Could not rebuild preferences."))
    return {"ok": True, "preferences": res["preferences"], "stats": feedback_stats()}


@app.get("/api/v1/preferences/export")
async def api_export_feedback(request: Request) -> Response:
    """All ratings as JSONL (prompt / response / rating / comment) for offline fine-tuning."""
    require_admin_or_host(request)
    lines = [
        json.dumps(
            {
                "prompt": r["prompt_text"],
                "response": r["response_text"],
                "label": "good" if r["rating"] > 0 else "bad",
                "comment": r["comment"],
                "model_id": r["model_id"],
                "rated_at": r["updated_at"],
            },
            ensure_ascii=False,
        )
        for r in list_feedback()
    ]
    return Response(
        content="\n".join(lines) + ("\n" if lines else ""),
        media_type="application/x-ndjson",
        headers={"Content-Disposition": 'attachment; filename="pixelbro_feedback.jsonl"'},
    )


@app.delete("/api/v1/messages")
async def api_clear_messages(request: Request, chat_id: str = "chat-main") -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    active_prof_id, is_host = _viewer(ctx)
    resolved_chat_id = (chat_id or "").strip() or "chat-main"

    if resolved_chat_id == "chat-main":
        raise HTTPException(
            status_code=400,
            detail="The Main Neural Channel cannot be cleared.",
        )

    thread = get_chat_thread(resolved_chat_id)
    if not thread or not can_access_chat_thread(thread, active_prof_id, is_host):
        raise HTTPException(status_code=403, detail="Access Denied: Cannot clear a locked chat.")
    if thread.get("is_locked") and not (is_host or thread.get("owner_profile_id") == active_prof_id):
        raise HTTPException(status_code=403, detail="Access Denied: Only the owner can clear this chat.")

    clear_messages(chat_id=resolved_chat_id)
    await ws_hub.broadcast_for_chat("messages_cleared", {"chat_id": resolved_chat_id}, thread)
    await ws_hub.broadcast_chats_updated()
    return {"ok": True, "chat_id": resolved_chat_id}


@app.post("/api/v1/chat")
async def api_chat(request: Request, req: ChatRequest) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    if not req.prompt.strip() and not req.attachments:
        raise HTTPException(status_code=400, detail="Prompt cannot be empty")
    viewer = ctx.get("profile_id") or GUEST_PROFILE_ID
    attachments = []
    for fid in dict.fromkeys(req.attachments):
        f = library.get_file(fid)
        if not library.can_view(f, viewer, bool(ctx.get("is_host"))):
            raise HTTPException(status_code=404, detail="An attached file wasn't found.")
        attachments.append(f)
    prompt = req.prompt.strip() or "Take a look at the attached file" + ("s." if len(attachments) > 1 else ".")
    return await _run_chat_prompt(ctx, prompt, req.route_override, req.chat_id, attachments=attachments,
                                  detach_heavy=req.detach_heavy)


def _draft_shareable(job: Dict[str, Any]) -> bool:
    """Live drafts are shown to everyone, except a job from a private (temporary) chat: nothing from those is
    meant to be seen by anyone else or kept."""
    thread = get_chat_thread(job.get("chat_id") or "")
    return bool(thread) and not thread.get("is_ephemeral")


def _can_open_chat(chat_id: str, ctx: Dict[str, Any]) -> bool:
    thread = get_chat_thread(chat_id)
    return bool(thread) and can_access_chat_thread(thread, *_viewer(ctx))


def _can_view_media_file(item: Dict[str, Any], gallery_rule, ctx: Dict[str, Any]) -> bool:
    """Who may load a generated image / song / video file. The gallery rule keeps private-chat media out of the
    shared gallery; the file itself is still shown to whoever can open the private chat it was made in (its owner)."""
    if gallery_rule(item, ctx.get("profile_id") or GUEST_PROFILE_ID, False):
        return True
    return bool(item.get("is_ephemeral")) and _can_open_chat(item.get("chat_id") or "", ctx)


def jobs_for_viewer(ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Everyone sees every running job and its progress; the title and chat only if they can open that chat."""
    out = []
    for job in job_tracker.snapshot():
        visible = _can_open_chat(job.get("chat_id") or "", ctx)
        if not visible:
            # The live draft is for everyone (except from private chats); the title and chat link stay private
            shareable = _draft_shareable(job)
            job = {**job, "title": "", "chat_id": ""}
            if not shareable:
                job["preview_url"] = ""
        out.append(job)
    return out


async def _publish_jobs() -> None:
    await ws_hub._send_filtered("jobs_updated", lambda ctx: {"jobs": jobs_for_viewer(ctx)})


async def _run_chat_prompt(
    ctx: Dict[str, Any],
    prompt: str,
    route_override: str,
    chat_id: str,
    capture: Optional[Dict[str, Any]] = None,
    attachments: Optional[List[Dict[str, Any]]] = None,
    detach_heavy: bool = False,
) -> Dict[str, Any]:
    """
    Runs one prompt through the orchestrator with live broadcasts (shared by send and edit-and-resend).
    `detach_heavy`: return {"accepted": ...} as soon as the prompt becomes a background job (the reply is pushed later).
    `attachments`: library files the person attached (already checked as theirs to see).
    If `capture` is given, the stored user message is placed in `capture["user_message"]`.
    """
    source_label = ctx.get("device_name") or ("Host MacBook Pro" if ctx["is_host"] else f"Remote ({ctx['client_ip']})")
    active_profile_id, is_host = _viewer(ctx)
    resolved_chat_id = (chat_id or "").strip() or "chat-main"

    thread = get_chat_thread(resolved_chat_id)
    if not thread:
        thread = get_chat_thread("chat-main")
        resolved_chat_id = "chat-main"
    if not can_access_chat_thread(thread, active_profile_id, is_host):
        raise HTTPException(
            status_code=403,
            detail="Access Denied: This chat is locked to another profile.",
        )

    async def on_user_msg(user_msg: Dict[str, Any]) -> None:
        if capture is not None:
            capture["user_message"] = user_msg
        # Broadcast incoming prompt ONLY to authorized viewers of this chat thread (and always Host!)
        latest_thread = get_chat_thread(resolved_chat_id) or thread
        await ws_hub.broadcast_for_chat("chat_message", user_msg, latest_thread)
        await ws_hub.broadcast_chats_updated(updated_chat=latest_thread)

    async def on_step(step_entry: Dict[str, Any]) -> None:
        latest_thread = get_chat_thread(resolved_chat_id) or thread
        await ws_hub.broadcast_for_chat("swap_step", step_entry, latest_thread)

    async def on_profile_updated(updated_prof: Dict[str, Any]) -> None:
        await ws_hub.broadcast_profiles({"profiles": list_user_profiles(), "updated_profile": updated_prof})

    stream_id = secrets.token_hex(6)

    async def on_stream(evt: Dict[str, Any]) -> None:
        latest = get_chat_thread(resolved_chat_id) or thread
        await ws_hub.broadcast_for_chat(
            "chat_stream",
            {
                "chat_id": resolved_chat_id,
                "stream_id": stream_id,
                "kind": evt.get("kind", "delta"),
                "text": evt.get("text", ""),
                "slot": evt.get("slot", "main"),
                "profile_id": active_profile_id,
            },
            latest,
        )

    accepted: asyncio.Future = asyncio.get_running_loop().create_future()

    def on_accepted(info: Dict[str, Any]) -> None:
        if not accepted.done():
            accepted.set_result(info)

    async def run_and_publish() -> Dict[str, Any]:
        if detach_heavy:
            HEAVY_JOB_ACCEPTED.set(on_accepted)  # this task's own context only
        response_msg = await orchestrator.process_user_prompt(
            prompt=prompt,
            route_override=route_override,
            source_device_label=source_label,
            profile_id=active_profile_id,
            chat_id=resolved_chat_id,
            progress_cb=on_step,
            user_msg_cb=on_user_msg,
            profile_updated_cb=on_profile_updated,
            stream_cb=on_stream,
            attachments=attachments,
            viewer_is_host=is_host,
            use_mindscape=elevation.knowledge_allowed(is_host, bool(ctx.get("can_access_admin"))),
        )
        latest_thread = get_chat_thread(resolved_chat_id) or thread
        await ws_hub.broadcast_for_chat("chat_message", response_msg, latest_thread)
        if (response_msg.get("metadata") or {}).get("files"):
            await ws_hub.broadcast("library_updated", {"source": "pixelbro"})
        await ws_hub.broadcast_chats_updated(updated_chat=latest_thread)
        await ws_hub.broadcast_profiles({"profiles": list_user_profiles()})
        if response_msg.get("metadata", {}).get("life_actions"):
            await ws_hub.broadcast("tasks_updated", list_tasks())
            await ws_hub.broadcast("memories_updated", list_memories())
        return response_msg

    # The work runs as its own task: if the person leaves the page (or their phone sleeps) the request is
    # cancelled, but the generation carries on and its result is still saved and pushed to every screen.
    task = _spawn(run_and_publish())
    if detach_heavy:
        await asyncio.wait({task, accepted}, return_when=asyncio.FIRST_COMPLETED)
        if accepted.done() and not task.done():
            return {"accepted": True, "chat_id": resolved_chat_id, "user_message": (capture or {}).get("user_message"),
                    **accepted.result()}
    return await asyncio.shield(task)


@app.get("/api/v1/gallery")
async def api_list_gallery(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    is_host = bool(ctx.get("is_host"))
    sync_gallery_index(GENERATED_DIR)
    main_cfg = get_settings()["models"]["main"]
    return {
        "images": list_gallery_images(ctx.get("profile_id") or GUEST_PROFILE_ID, is_host),
        "can_delete": bool(is_host or ctx.get("can_access_admin")),
        "vision": {
            "model_id": main_cfg.get("model_id", ""),
            "available": await runtime_manager.model_supports_vision(main_cfg),
        },
    }


def _visible_gallery_image_or_404(ctx: Dict[str, Any], image_id: str) -> Dict[str, Any]:
    image = get_gallery_image(image_id)
    if not can_view_gallery_image(image, *_viewer(ctx)):
        raise HTTPException(status_code=404, detail="Image not found.")
    return image


@app.delete("/api/v1/gallery/{image_id}")
async def api_delete_gallery_image(request: Request, image_id: str) -> Dict[str, Any]:
    # Host can always delete; remote devices need the Admin Settings permission.
    ctx = require_admin_or_host(request)
    _visible_gallery_image_or_404(ctx, image_id)
    try:
        (GENERATED_DIR / image_id).unlink(missing_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not delete image file: {exc}")
    touched_chats = delete_gallery_image_record(image_id)
    await ws_hub.broadcast("gallery_updated", {"deleted_image_id": image_id, "chat_ids": touched_chats})
    return {"ok": True, "deleted_image_id": image_id}


@app.get("/api/v1/music")
async def api_list_music(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    is_host = bool(ctx.get("is_host"))
    return {
        "tracks": list_tracks(ctx.get("profile_id") or GUEST_PROFILE_ID, is_host),
        "can_delete": bool(is_host or ctx.get("can_access_admin")),
        "installed": music_engine.installed(),
    }


@app.delete("/api/v1/music/{track_id}")
async def api_delete_music(request: Request, track_id: str) -> Dict[str, Any]:
    ctx = require_admin_or_host(request)
    track = get_track(track_id)
    if not can_view_track(track, *_viewer(ctx)):
        raise HTTPException(status_code=404, detail="Song not found.")
    try:
        (GENERATED_AUDIO_DIR / track_id).unlink(missing_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not delete song file: {exc}")
    touched = delete_track_record(track_id)
    await ws_hub.broadcast("music_updated", {"deleted_track_id": track_id, "chat_ids": touched})
    return {"ok": True, "deleted_track_id": track_id}


@app.get("/api/v1/jobs")
async def api_list_jobs(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    return {"jobs": jobs_for_viewer(ctx)}


# ==================== LEGION GPU HELPER (Host only) ====================
def _legion_public(snap: Dict[str, Any]) -> Dict[str, Any]:
    """Status for the Settings panel (never the pairing code or certificate)."""
    h = snap.get("health") or {}
    return {
        "paired": snap.get("paired", False), "online": snap.get("online", False), "name": snap.get("name", "Legion"),
        "url": snap.get("url", ""), "paused": snap.get("paused", False), "error": snap.get("error", ""),
        "roles": snap.get("roles", {}), "models": snap.get("models", {}), "allow_private": snap.get("allow_private", False),
        "gpu": h.get("gpu") or {}, "ram": h.get("ram") or {}, "busy": h.get("busy"), "version": h.get("version", ""),
        "image_ready": (h.get("image") or {}).get("ready", False),
        "music_ready": (h.get("music") or {}).get("ready", False),
        "ollama_ready": (h.get("ollama") or {}).get("ready", False),
        "ollama_models": [m.get("name") for m in (h.get("ollama") or {}).get("models", []) if isinstance(m, dict)],
    }


@app.get("/api/v1/legion")
async def api_legion_status(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    from . import legion

    return _legion_public(await legion.status_snapshot(refresh=request.query_params.get("refresh") == "1"))


@app.post("/api/v1/legion/pair")
async def api_legion_pair(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    from . import legion

    body = await request.json()
    try:
        snap = await legion.pair(str(body.get("address") or ""), str(body.get("code") or ""))
    except legion.LegionError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    add_security_audit_log(event_type="LEGION_PAIRED", client_ip="Host", user_agent=request.headers.get("user-agent", ""),
                           detail=f"Paired the GPU helper '{snap.get('name')}' at {snap.get('url')}.")
    return _legion_public(snap)


@app.post("/api/v1/legion/preferences")
async def api_legion_preferences(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    from . import legion

    body = await request.json()
    try:
        legion.update_preferences(body.get("roles") or {}, body.get("models") or {},
                                  body.get("allow_private") if isinstance(body.get("allow_private"), bool) else None)
    except legion.LegionError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _legion_public(await legion.status_snapshot(refresh=True))


@app.post("/api/v1/legion/unpair")
async def api_legion_unpair(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    from . import legion

    legion.unpair()
    add_security_audit_log(event_type="LEGION_UNPAIRED", client_ip="Host", user_agent=request.headers.get("user-agent", ""),
                           detail="Unpaired the GPU helper; every job runs on the Mac again.")
    return _legion_public(await legion.status_snapshot())


@app.post("/api/v1/jobs/{job_id}/stop")
async def api_stop_job(job_id: str, request: Request) -> Dict[str, Any]:
    """Cancels a generation job (image, song, video, coding, reasoning), queued or running. A movie instead stops
    and keeps its finished shots (they're stitched and posted). Only the person who asked for it, or the Host."""
    ctx = require_authenticated_device(request)
    job = next((j for j in job_tracker.snapshot() if j.get("id") == job_id), None)
    if not job or job.get("kind") == "standby" or job.get("status") not in ("working", "queued"):
        raise HTTPException(status_code=404, detail="That job isn't running any more.")
    if not ctx.get("is_host") and job.get("profile_id") != (ctx.get("profile_id") or GUEST_PROFILE_ID):
        raise HTTPException(status_code=403, detail="Only the person who asked for it (or the Host) can cancel it.")
    if job.get("kind") != "movie":
        if not job_tracker.cancel(job_id):
            raise HTTPException(status_code=409, detail="It can't be cancelled right now (it's just finishing).")
        return {"ok": True}
    from .movie import is_rendering, request_stop
    from .video import video_engine

    request_stop(job_id)
    if is_rendering(job_id):  # never someone else's clip that runs between two of the movie's shots
        video_engine.cancel()
    job_tracker.update(job_id, stage="Stopping · stitching the finished shots")
    return {"ok": True}


@app.get("/api/v1/videos")
async def api_list_videos(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    is_host = bool(ctx.get("is_host"))
    model_id = get_settings()["models"].get("video", {}).get("model_id", "ltx-2.3-mlx-q4")
    return {
        "videos": list_videos(ctx.get("profile_id") or GUEST_PROFILE_ID, is_host),
        "can_delete": bool(is_host or ctx.get("can_access_admin")),
        "installed": video_mod.installed(),
        "ready": video_mod.ready(model_id),
    }


@app.delete("/api/v1/videos/{video_id}")
async def api_delete_video(request: Request, video_id: str) -> Dict[str, Any]:
    ctx = require_admin_or_host(request)
    video = get_video(video_id)
    if not can_view_video(video, *_viewer(ctx)):
        raise HTTPException(status_code=404, detail="Video not found.")
    try:
        (GENERATED_VIDEO_DIR / video_id).unlink(missing_ok=True)
        (GENERATED_VIDEO_DIR / re.sub(r"\.mp4$", ".jpg", video_id)).unlink(missing_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not delete video file: {exc}")
    touched = delete_video_record(video_id)
    await ws_hub.broadcast("videos_updated", {"deleted_video_id": video_id, "chat_ids": touched})
    return {"ok": True, "deleted_video_id": video_id}


# ==================== FILE LIBRARY: uploads and documents PixelBro writes ====================
def _visible_file_or_404(ctx: Dict[str, Any], file_id: str) -> Dict[str, Any]:
    f = library.get_file(file_id)
    if not library.can_view(f, *_viewer(ctx)):
        raise HTTPException(status_code=404, detail="File not found.")
    return f  # type: ignore[return-value]


async def _process_and_announce(file_id: str) -> None:
    await library.process_upload(file_id, runtime_manager, get_settings()["models"]["main"])
    await ws_hub.broadcast("library_updated", {"file_id": file_id})


@app.post("/api/v1/uploads")
async def api_upload_file(request: Request, file: UploadFile = File(...), chat_id: str = Form("")) -> Dict[str, Any]:
    """Adds a picture, video, document or script to the person's library. Text is pulled out (or the picture or
    video described) in the background, then the file is searchable and can be attached to chat messages."""
    ctx = require_authenticated_device(request)
    fd, tmp = tempfile.mkstemp(prefix="pixelbro-upload-")
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > library.UPLOAD_MAX_BYTES:
                    raise HTTPException(status_code=413, detail="That file is too big (limit 500 MB).")
                out.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="That file is empty.")
        try:
            f = library.store_upload(Path(tmp), file.filename or "upload", size, chat_id[:64], ctx.get("profile_id") or GUEST_PROFILE_ID)
        except ValueError as exc:
            raise HTTPException(status_code=415, detail=str(exc))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    _spawn(_process_and_announce(f["file_id"]))
    await ws_hub.broadcast("library_updated", {"file_id": f["file_id"]})
    return {"ok": True, "file": f}


@app.get("/api/v1/library")
async def api_list_library(request: Request, source: str = "") -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    src = source if source in ("upload", "pixelbro") else None
    return {"files": library.list_files(*_viewer(ctx), src)}


@app.get("/api/v1/library/{file_id}")
async def api_get_library_file(request: Request, file_id: str) -> Dict[str, Any]:
    """Details plus a text preview (documents and scripts) for the viewer."""
    ctx = require_authenticated_device(request)
    f = _visible_file_or_404(ctx, file_id)
    preview = ""
    if f["media"] in ("document", "script"):
        preview = await asyncio.to_thread(library.file_text, f, 200_000)
    return {"file": f, "text": preview}


@app.get("/api/v1/library/{file_id}/content")
async def api_library_content(request: Request, file_id: str, download: int = 0) -> FileResponse:
    ctx = require_authenticated_device(request)
    f = _visible_file_or_404(ctx, file_id)
    path = library.file_path(f)
    if not path.exists():
        raise HTTPException(status_code=404, detail="File not found.")
    # Scripts and web pages are sent as plain text so a browser never runs them from this origin
    media_type = f.get("mime") or "application/octet-stream"
    if f["media"] in ("script", "document") and (media_type.startswith("text/") or media_type in ("application/javascript", "application/json", "application/xml")):
        media_type = "text/plain; charset=utf-8"
    return FileResponse(
        path, media_type=media_type, filename=f["filename"],
        content_disposition_type="attachment" if download or media_type == "application/octet-stream" else "inline",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"},
    )


@app.get("/api/v1/library/{file_id}/poster")
async def api_library_poster(request: Request, file_id: str) -> FileResponse:
    ctx = require_authenticated_device(request)
    f = _visible_file_or_404(ctx, file_id)
    path = library.poster_path(f)
    if not path.exists():
        raise HTTPException(status_code=404, detail="No preview yet.")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.delete("/api/v1/library/{file_id}")
async def api_delete_library_file(request: Request, file_id: str) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    _visible_file_or_404(ctx, file_id)
    library.delete_file(file_id)
    await ws_hub.broadcast("library_updated", {"deleted_file_id": file_id})
    return {"ok": True, "deleted_file_id": file_id}


# ==================== ELEVATION PROTOCOL & MINDSCAPE (Host and admins) ====================
class ElevationSettingsRequest(BaseModel):
    enabled: Optional[bool] = None
    mode: Optional[str] = Field(default=None, max_length=20)
    topics: Optional[List[str]] = Field(default=None, max_length=25)
    times: Optional[List[str]] = Field(default=None, max_length=2)
    model: Optional[str] = Field(default=None, max_length=120)
    share: Optional[str] = Field(default=None, max_length=20)
    contact: Optional[str] = Field(default=None, max_length=120)
    marginalia_key: Optional[str] = Field(default=None, max_length=100)


class ElevationRunRequest(BaseModel):
    mode: Optional[str] = Field(default=None, max_length=20)


@app.get("/api/v1/elevation")
async def api_elevation_overview(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    return await elevation.overview()


@app.put("/api/v1/elevation")
async def api_elevation_save(request: Request, req: ElevationSettingsRequest) -> Dict[str, Any]:
    require_admin_or_host(request)
    patch = req.model_dump(exclude_none=True)
    if any(len(t) > 160 for t in patch.get("topics", [])):
        raise HTTPException(status_code=422, detail="Keep each topic under 160 characters.")
    try:
        elevation.save_settings(patch)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    data = await elevation.overview()
    await ws_hub.broadcast_to_admins("elevation_status", data["status"])
    return data


@app.post("/api/v1/elevation/run")
async def api_elevation_run(request: Request, req: ElevationRunRequest) -> Dict[str, Any]:
    require_admin_or_host(request)
    mode = req.mode if req.mode in ("topics", "discovery") else None
    ok, message = elevation.start("manual", mode)
    if not ok:
        raise HTTPException(status_code=409, detail=message)
    return {"ok": True, "message": message, "status": elevation.status()}


@app.post("/api/v1/elevation/stop")
async def api_elevation_stop(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    return {"ok": elevation.stop()}


@app.get("/api/v1/mindscape")
async def api_mindscape_list(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    return {"entries": mindscape.list_entries(), "stats": mindscape.stats()}


@app.get("/api/v1/mindscape/sources")
async def api_mindscape_sources(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    return {"sources": mindscape.list_sources(500), "stats": mindscape.stats()}


@app.get("/api/v1/mindscape/{entry_id}")
async def api_mindscape_entry(request: Request, entry_id: str) -> Dict[str, Any]:
    require_admin_or_host(request)
    entry = mindscape.get_entry(entry_id)
    if not entry:
        raise HTTPException(status_code=404, detail="That note was forgotten or never existed.")
    return {"entry": entry}


@app.delete("/api/v1/mindscape/{entry_id}")
async def api_mindscape_delete(request: Request, entry_id: str) -> Dict[str, Any]:
    require_admin_or_host(request)
    if not mindscape.delete_entry(entry_id):
        raise HTTPException(status_code=404, detail="That note was already forgotten.")
    await ws_hub.broadcast_to_admins("mindscape_updated", {"deleted": entry_id})
    return {"ok": True}


@app.delete("/api/v1/mindscape")
async def api_mindscape_forget_all(request: Request, confirm: str = "") -> Dict[str, Any]:
    require_admin_or_host(request)
    if confirm != "forget-everything":
        raise HTTPException(status_code=400, detail="Confirmation missing.")
    n = mindscape.forget_all()
    await ws_hub.broadcast_to_admins("mindscape_updated", {"cleared": n})
    return {"ok": True, "forgotten": n}


@app.post("/api/v1/gallery/{image_id}/analyze")
async def api_analyze_gallery_image(request: Request, image_id: str) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    _visible_gallery_image_or_404(ctx, image_id)
    res = await orchestrator.analyze_gallery_image(image_id, silent_bus=False)
    if not res.get("ok"):
        raise HTTPException(status_code=409, detail=res.get("error", "Image analysis failed."))
    return {"ok": True, "image": res["image"]}


@app.post("/api/v1/sanity-check")
async def api_run_sanity_check(request: Request, req: SanityCheckRequest) -> Dict[str, Any]:
    require_admin_or_host(request)
    report = await orchestrator.run_all_models_sanity_check(slots=req.slots)
    await ws_hub.broadcast_to_admins("sanity_report", report)
    return report


@app.get("/api/v1/sanity-logs")
async def api_get_sanity_logs(request: Request) -> List[Dict[str, Any]]:
    require_admin_or_host(request)
    return list_sanity_logs(limit=25)


class ModelStoreRequest(BaseModel):
    kind: str = Field(..., pattern=r"^(ollama|diffusion|music)$")
    model_id: str = Field(..., max_length=200)


@app.get("/api/v1/models/storage")
async def api_models_storage(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    return await model_store.storage_status()


@app.post("/api/v1/models/download")
async def api_models_download(request: Request, req: ModelStoreRequest) -> StreamingResponse:
    """
    Start downloading a chat, image or music model now instead of on first use. The download runs on
    the server; this response just streams its progress, so closing the page doesn't cancel it.
    """
    ctx = require_admin_or_host(request)
    try:
        await model_store.start_download(
            req.kind,
            req.model_id.strip(),
            runtime_manager.pull_ollama_model_stream,
            on_done=lambda st: ws_hub.broadcast_to_admins("models_storage_changed", {"kind": st.get("kind"), "model_id": st.get("model_id")}),
        )
    except model_store.ModelStoreError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    add_security_audit_log(
        event_type="MODEL_DOWNLOAD_STARTED",
        client_ip=ctx.get("client_ip", ""),
        user_agent=request.headers.get("user-agent", ""),
        detail=f"Download of {req.kind} model '{req.model_id[:120]}' started.",
    )
    return StreamingResponse(_watch_download(request), media_type="text/event-stream")


async def _watch_download(request: Request):
    """Streams the background download's state until it finishes or the viewer leaves. A comment line goes out
    every 10 s when nothing changed, so a stalled-looking download doesn't leave the connection silent long
    enough for a phone or router to drop it without either side noticing."""
    last = None
    last_sent = 0.0
    while True:
        st = model_store.download_status()
        if st != last:
            last = st
            last_sent = time.time()
            yield f"data: {json.dumps(st)}\n\n"
        elif time.time() - last_sent > 10:
            last_sent = time.time()
            yield ": still working\n\n"
        if not st or st.get("done") or await request.is_disconnected():
            break
        await asyncio.sleep(0.8)


@app.get("/api/v1/models/download/status")
async def api_models_download_status(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    return model_store.download_status()


@app.get("/api/v1/models/download/watch")
async def api_models_download_watch(request: Request) -> StreamingResponse:
    """Re-attach to a running download (after a reload, or from another device)."""
    require_admin_or_host(request)
    return StreamingResponse(_watch_download(request), media_type="text/event-stream")


@app.post("/api/v1/models/remove")
async def api_models_remove(request: Request, req: ModelStoreRequest) -> Dict[str, Any]:
    """Delete a downloaded model. Refused while a job is set to use it."""
    ctx = require_admin_or_host(request)
    try:
        result = await model_store.remove(
            req.kind, req.model_id.strip(), get_settings()["memory_management"].get("ollama_host", "http://127.0.0.1:11434")
        )
    except model_store.ModelStoreError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    add_security_audit_log(
        event_type="MODEL_REMOVED",
        client_ip=ctx.get("client_ip", ""),
        user_agent=request.headers.get("user-agent", ""),
        detail=f"Removed {req.kind} model '{req.model_id[:120]}'.",
    )
    await ws_hub.broadcast_to_admins("models_storage_changed", {"kind": req.kind, "model_id": req.model_id})
    return result


# ==================== TASKS, MEMORIES & BRIEFING (SYNCED LIVE) ====================
@app.get("/api/v1/tasks")
async def api_list_tasks(request: Request) -> List[Dict[str, Any]]:
    require_authenticated_device(request)
    return list_tasks()


@app.post("/api/v1/tasks")
async def api_create_task(request: Request, req: TaskCreateRequest) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    created = add_task(req.title, req.category, req.priority, req.due_date, created_by=ctx.get("profile_id") or GUEST_PROFILE_ID)
    await ws_hub.broadcast("tasks_updated", list_tasks())
    return created


@app.patch("/api/v1/tasks/{task_id}")
async def api_toggle_task(request: Request, task_id: int) -> Dict[str, Any]:
    require_authenticated_device(request)
    updated = toggle_task(task_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Task not found")
    await ws_hub.broadcast("tasks_updated", list_tasks())
    return updated


@app.delete("/api/v1/tasks/{task_id}")
async def api_delete_task(request: Request, task_id: int) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    task = get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    if not may_delete_item(task.get("created_by") or "", *_viewer(ctx)):
        raise HTTPException(status_code=403, detail="Only the Host or whoever added this task can delete it.")
    delete_task(task_id)
    await ws_hub.broadcast("tasks_updated", list_tasks())
    return {"ok": True}


@app.get("/api/v1/memories")
async def api_list_memories(request: Request) -> List[Dict[str, Any]]:
    require_authenticated_device(request)
    return list_memories()


@app.post("/api/v1/memories")
async def api_create_memory(request: Request, req: MemoryCreateRequest) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    created = add_memory(req.content, req.tag, created_by=ctx.get("profile_id") or GUEST_PROFILE_ID)
    await ws_hub.broadcast("memories_updated", list_memories())
    return created


@app.delete("/api/v1/memories/{mem_id}")
async def api_delete_memory(request: Request, mem_id: int) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    mem = get_memory(mem_id)
    if not mem:
        raise HTTPException(status_code=404, detail="Memory not found.")
    if not may_delete_item(mem.get("created_by") or "", *_viewer(ctx)):
        raise HTTPException(status_code=403, detail="Only the Host or whoever added this memory can delete it.")
    delete_memory(mem_id)
    await ws_hub.broadcast("memories_updated", list_memories())
    return {"ok": True}


@app.get("/api/v1/briefing")
async def api_daily_briefing(request: Request) -> Dict[str, Any]:
    require_authenticated_device(request)
    return await orchestrator.generate_daily_briefing()


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    ws_ctx = _inspect_websocket_device(ws)
    if not ws_ctx.get("authenticated"):
        add_security_audit_log(
            event_type="CROSS_ORIGIN_WS_BLOCKED" if ws_ctx.get("cross_origin") else "UNAUTHORIZED_WS_BLOCKED",
            client_ip=ws_ctx.get("client_ip", ""),
            user_agent=ws.headers.get("user-agent", ""),
            detail=(
                f"Rejected cross-origin WebSocket handshake (Origin '{ws.headers.get('origin', '')[:120]}')."
                if ws_ctx.get("cross_origin")
                else "Rejected unauthenticated WebSocket handshake on /ws."
            ),
        )
        await ws.close(code=1008)
        return

    await ws_hub.connect(ws, ws_ctx)
    last_ping = 0.0
    try:
        await ws.send_text(
            json.dumps({"type": "server_boot", "data": {"server_boot_id": SERVER_BOOT_ID}})
        )
        initial = await runtime_manager.get_telemetry()
        initial["server_boot_id"] = SERVER_BOOT_ID
        await ws.send_text(json.dumps({"type": "telemetry", "data": initial}))
        while True:
            raw = await ws.receive_text()
            if len(raw) > WS_MAX_MESSAGE_CHARS:
                await ws.close(code=1009)
                break
            try:
                msg = json.loads(raw)
                if isinstance(msg, dict) and msg.get("action") == "ping":
                    now = time.monotonic()
                    if now - last_ping < WS_PING_MIN_INTERVAL_SEC:
                        continue  # throttle: each ping triggers a telemetry probe
                    last_ping = now
                    snap = await runtime_manager.get_telemetry()
                    snap["server_boot_id"] = SERVER_BOOT_ID
                    await ws.send_text(json.dumps({"type": "telemetry", "data": snap}))
            except (ValueError, TypeError):
                pass
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        ws_hub.disconnect(ws)


def render_trust_page(request: Request) -> HTMLResponse:
    """Public page with per-platform steps to install the PixelBro root certificate."""
    fp = tls.ca_fingerprint()
    host = (request.headers.get("host") or "").split(",")[0].strip()
    safe_host = html_lib.escape(host)
    html_content = f"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <meta name="robots" content="noindex, nofollow" />
  <title>PixelBro — Secure Connection</title>
  <script>
    (function () {{
      var p = "dark"; try {{ p = localStorage.getItem("pixelbro_theme") || "dark"; }} catch (e) {{}}
      var light = p === "light" || (p === "auto" && window.matchMedia && matchMedia("(prefers-color-scheme: light)").matches);
      document.documentElement.setAttribute("data-theme", light ? "light" : "dark");
    }})();
  </script>
  <style>
    :root {{ --bg:#060608; --card:#0f0f13; --line:rgba(255,255,255,.09); --text:#f3f3f5; --text-2:#a3a3ad; --muted:#6e6e7a;
      --accent:#e8203a; --accent-rgb:232,32,58; --grad:linear-gradient(180deg,#f0283f,#c8162d); --step:#15151a;
      --chrome:linear-gradient(180deg,#fff 0%,#d9dde4 38%,#8d939d 52%,#e7eaef 78%,#b5bac3 100%);
      --font:"Inter",-apple-system,BlinkMacSystemFont,"SF Pro Text",system-ui,sans-serif; --mono:"JetBrains Mono","SF Mono",ui-monospace,Menlo,monospace; }}
    html[data-theme="light"] {{ --bg:#e4e8ee; --card:#f7f8fa; --line:rgba(20,28,40,.12); --text:#141a23; --text-2:#46505f; --muted:#6b7482;
      --accent:#1e63d6; --accent-rgb:30,99,214; --grad:linear-gradient(180deg,#3a86f5,#1d5ccc); --step:#eceff3;
      --chrome:linear-gradient(180deg,#5d6878 0%,#2c3542 55%,#4a5463 100%); }}
    * {{ box-sizing:border-box; margin:0; padding:0; }}
    body {{ min-height:100dvh; background:var(--bg); color:var(--text); font-family:var(--font); -webkit-font-smoothing:antialiased; display:flex; justify-content:center; }}
    .wrap {{ width:100%; max-width:560px; padding:max(28px,env(safe-area-inset-top)) 16px 40px; }}
    .card {{ position:relative; padding:28px 22px; background:var(--card); border:1px solid var(--line); border-radius:22px; }}
    .card::before {{ content:""; position:absolute; top:-1px; left:28px; right:28px; height:1px; background:linear-gradient(90deg,transparent,var(--accent),transparent); }}
    h1 {{ font-size:20px; font-weight:700; letter-spacing:.18em; background:var(--chrome); -webkit-background-clip:text; background-clip:text; color:transparent; -webkit-text-fill-color:transparent; }}
    .eyebrow {{ margin-top:4px; font-family:var(--mono); font-size:11px; letter-spacing:.14em; color:var(--accent); }}
    p.lead {{ margin:14px 0 18px; font-size:14px; line-height:1.6; color:var(--text-2); }}
    .tabs {{ display:flex; gap:6px; margin-bottom:14px; flex-wrap:wrap; }}
    .tab {{ flex:1; min-width:90px; min-height:40px; border:1px solid var(--line); border-radius:12px; background:transparent; color:var(--text-2); font:600 13px var(--font); cursor:pointer; }}
    .tab.on {{ border-color:rgba(var(--accent-rgb),.55); background:rgba(var(--accent-rgb),.08); color:var(--text); }}
    .panel {{ display:none; }} .panel.on {{ display:block; }}
    ol {{ list-style:none; counter-reset:s; display:flex; flex-direction:column; gap:10px; }}
    ol li {{ counter-increment:s; position:relative; padding:12px 14px 12px 46px; background:var(--step); border-radius:14px; font-size:14px; line-height:1.55; color:var(--text-2); }}
    ol li::before {{ content:counter(s); position:absolute; left:14px; top:12px; width:22px; height:22px; border-radius:50%; display:grid; place-items:center; background:rgba(var(--accent-rgb),.14); color:var(--accent); font:700 12px var(--mono); }}
    ol li b {{ color:var(--text); font-weight:600; }}
    .btn {{ display:flex; align-items:center; justify-content:center; width:100%; min-height:50px; margin:14px 0 4px; border-radius:14px; background:var(--grad); color:#fff; font:600 15px var(--font); text-decoration:none; }}
    .btn.secondary {{ background:transparent; border:1px solid var(--line); color:var(--text); }}
    .fp {{ margin-top:18px; padding:12px 14px; border:1px dashed var(--line); border-radius:12px; }}
    .fp span {{ display:block; font-family:var(--mono); font-size:10.5px; letter-spacing:.1em; color:var(--muted); margin-bottom:6px; }}
    .fp code {{ font-family:var(--mono); font-size:11.5px; line-height:1.6; color:var(--text); word-break:break-all; }}
  </style>
</head>
<body>
  <main class="wrap">
    <section class="card">
      <h1>PixelBro</h1>
      <div class="eyebrow">SECURE CONNECTION SETUP</div>
      <p class="lead">PixelBro encrypts every connection with its own certificate. Install it once on this device so the connection is trusted and your login stays locked to this device.</p>
      <div class="tabs" role="tablist">
        <button class="tab" data-p="ios">iPhone / iPad</button>
        <button class="tab" data-p="android">Android</button>
        <button class="tab" data-p="desktop">Mac / PC</button>
      </div>
      <div class="panel" id="p-ios">
        <a class="btn" href="/trust/pixelbro-ca.mobileconfig">Download profile</a>
        <ol>
          <li>Tap <b>Download profile</b> above, then <b>Allow</b>.</li>
          <li>Open <b>Settings</b> and tap <b>Profile Downloaded</b> near the top, then <b>Install</b>.</li>
          <li>Go to <b>Settings › General › About › Certificate Trust Settings</b> and switch on <b>PixelBro Local Root CA</b>.</li>
          <li>Come back and open <b>https://{safe_host}</b>.</li>
        </ol>
      </div>
      <div class="panel" id="p-android">
        <a class="btn" href="/trust/pixelbro-ca.crt">Download certificate</a>
        <ol>
          <li>Tap <b>Download certificate</b> above.</li>
          <li>Open <b>Settings › Security › More security settings › Encryption &amp; credentials › Install a certificate › CA certificate</b> and choose the downloaded file.</li>
          <li>Reopen Chrome and go to <b>https://{safe_host}</b>.</li>
        </ol>
      </div>
      <div class="panel" id="p-desktop">
        <a class="btn" href="/trust/pixelbro-ca.crt">Download certificate</a>
        <ol>
          <li><b>Mac:</b> open the file in Keychain Access, double-click <b>PixelBro Local Root CA</b>, expand <b>Trust</b> and set it to <b>Always Trust</b>.</li>
          <li><b>Windows:</b> open the file, choose <b>Install Certificate › Local Machine</b>, and place it in <b>Trusted Root Certification Authorities</b>.</li>
          <li>Restart the browser and open <b>https://{safe_host}</b>.</li>
        </ol>
      </div>
      <a class="btn secondary" href="/">Continue to PixelBro</a>
      <div class="fp">
        <span>CERTIFICATE FINGERPRINT (SHA-256)</span>
        <code>{fp}</code>
        <span style="margin:8px 0 0">Compare with Devices › Host verification code on the PixelBro host before trusting.</span>
      </div>
    </section>
  </main>
  <script>
    (function () {{
      var ua = navigator.userAgent;
      var p = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1) ? 'ios' : /Android/.test(ua) ? 'android' : 'desktop';
      function pick(name) {{
        document.querySelectorAll('.tab').forEach(function (t) {{ t.classList.toggle('on', t.dataset.p === name); }});
        document.querySelectorAll('.panel').forEach(function (x) {{ x.classList.toggle('on', x.id === 'p-' + name); }});
      }}
      document.querySelectorAll('.tab').forEach(function (t) {{ t.addEventListener('click', function () {{ pick(t.dataset.p); }}); }});
      pick(p);
    }})();
  </script>
</body>
</html>"""
    return HTMLResponse(content=html_content)


def render_security_gate_page(request: Request, ctx: Dict[str, Any], gate_status: Dict[str, Any]) -> HTMLResponse:
    """
    Self-contained pairing page for unpaired devices (inline CSS/JS; no app files are served to them).
    It reveals nothing about attempt counts, lockout tiers or durations: only whether pairing is open.
    """
    is_locked = bool(gate_status.get("is_locked"))
    dev_name = html_lib.escape(str(ctx.get("device_name") or "Remote Device"))
    locked_attr = "true" if is_locked else "false"
    trust_link_html = (
        ""
        if public_cert.has_certificate()
        else '<a class="trust-link" href="/trust">First time on this device? Set up the secure connection</a>'
    )

    html_content = f"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover" />
  <meta name="theme-color" content="#060608" />
  <meta name="robots" content="noindex, nofollow" />
  <title>PixelBro — Secure Access</title>
  <script>
    (function () {{
      var pref = "dark";
      try {{ pref = localStorage.getItem("pixelbro_theme") || "dark"; }} catch (e) {{}}
      var light = pref === "light" || (pref === "auto" && window.matchMedia && matchMedia("(prefers-color-scheme: light)").matches);
      document.documentElement.setAttribute("data-theme", light ? "light" : "dark");
    }})();
  </script>
  <style>
    :root {{
      --bg: #0e1124; --card: #151a33; --input: #0f1328; --line: rgba(255,255,255,0.07); --line-strong: rgba(255,255,255,0.12);
      --text: #eef0fa; --text-2: #aab1d6; --muted: #7c84b0;
      --accent: #ff5a5f; --accent-rgb: 255,90,95; --lip: #c9373c; --yellow: #ffc93c; --blue: #4a8dff;
      --ok: #34d399; --warn-rgb: 255,201,60; --warn: #ffc93c; --danger-text: #ff9da0;
      --grid: rgba(74,141,255,0.12); --shadow: 0 20px 50px rgba(0,0,0,0.45);
      --font: ui-rounded, "SF Pro Rounded", -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif;
      --mono: ui-monospace, "SF Mono", Menlo, monospace;
      --pixel: "Press Start 2P", ui-monospace, monospace;
    }}
    html[data-theme="light"] {{
      --bg: #e4e1d8; --card: #efece5; --input: #f3f1eb; --line: rgba(27,32,68,0.08); --line-strong: rgba(27,32,68,0.14);
      --text: #1b2044; --text-2: #4b5280; --muted: #757ba3;
      --accent: #ef4b50; --accent-rgb: 239,75,80; --lip: #c23439; --yellow: #f5b400; --blue: #2f6fed;
      --ok: #16a571; --warn-rgb: 245,180,0; --warn: #9a7300; --danger-text: #c0353a;
      --grid: rgba(47,111,237,0.12); --shadow: 0 18px 44px rgba(27,32,68,0.14);
    }}
    @font-face {{ font-family: "Press Start 2P"; font-display: swap; src: url("/static/fonts/press-start-2p-latin.woff2") format("woff2"); }}
    *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
    html, body {{ background: var(--bg); color: var(--text); font-family: var(--font); -webkit-font-smoothing: antialiased; -webkit-tap-highlight-color: transparent; }}
    /* Centre with auto margins, not align-items: a card taller than the screen (small phone, keyboard up) must stay scrollable end to end */
    body {{ display: flex; flex-direction: column; min-height: 100vh; min-height: 100dvh; overflow-x: hidden; }}
    body::before {{
      content: ""; position: fixed; inset: 0; pointer-events: none;
      background-image: radial-gradient(var(--grid) 1px, transparent 1.4px); background-size: 22px 22px;
      -webkit-mask-image: linear-gradient(to bottom, #000, rgba(0,0,0,0.35)); mask-image: linear-gradient(to bottom, #000, rgba(0,0,0,0.35));
    }}
    .wrap {{ position: relative; width: 100%; max-width: 400px; margin: auto; padding: max(24px, env(safe-area-inset-top)) 16px calc(24px + env(safe-area-inset-bottom)); }}
    .card {{
      position: relative; overflow: hidden; padding: 32px 24px 26px; text-align: center;
      background: var(--card); border: 1px solid var(--line-strong); border-radius: 20px; box-shadow: var(--shadow);
      animation: enter .4s cubic-bezier(.16,1,.3,1);
    }}
    .card::before {{ content: ""; position: absolute; top: 0; left: 0; right: 0; height: 4px; background: linear-gradient(90deg, var(--yellow), var(--accent), var(--blue), var(--ok)); }}
    @keyframes enter {{ from {{ opacity: 0; transform: translateY(10px); }} to {{ opacity: 1; transform: none; }} }}
    .emblem {{ width: 72px; height: 72px; margin: 0 auto 18px; display: grid; place-items: center; }}
    .emblem svg {{ width: 64px; height: 64px; shape-rendering: crispEdges; image-rendering: pixelated; }}
    .title {{ font-family: var(--pixel); font-size: 16px; font-weight: 700; letter-spacing: .04em; line-height: 1.5; color: var(--yellow); text-shadow: 0 2px 0 rgba(0,0,0,.35); }}
    html[data-theme="light"] .title {{ color: var(--text); text-shadow: 0 2px 0 rgba(242,183,5,.6); }}
    .eyebrow {{ margin-top: 6px; font-family: var(--mono); font-size: 11px; letter-spacing: .16em; color: var(--blue); }}
    .lead {{ margin: 16px auto 22px; max-width: 300px; font-size: 14px; line-height: 1.6; color: var(--text-2); }}
    .field {{ margin-bottom: 14px; text-align: left; }}
    .field label {{ display: block; margin-bottom: 6px; font-size: 12.5px; font-weight: 500; color: var(--text-2); }}
    .input {{
      width: 100%; height: 48px; padding: 0 14px; border: 1px solid var(--line-strong); border-radius: 12px; outline: none;
      background: var(--input); color: var(--text); font: 16px var(--font); transition: border-color .15s, box-shadow .15s;
    }}
    .input:focus {{ border-color: var(--blue); box-shadow: 0 0 0 3px rgba(74,141,255,.22); }}
    .code {{ height: 68px; text-align: center; font: 600 26px var(--mono); letter-spacing: .2em; text-indent: .2em; font-variant-numeric: tabular-nums; }}
    .code::placeholder {{ color: var(--line-strong); }}
    .btn {{
      width: 100%; height: 52px; margin-top: 6px; border: 0; border-radius: 12px; cursor: pointer;
      background: var(--accent); color: #fff; font: 600 15px var(--font); letter-spacing: .01em;
      box-shadow: 0 3px 0 var(--lip); transition: filter .15s, transform .1s;
    }}
    .btn:hover:not(:disabled) {{ filter: brightness(1.08); }}
    .btn:active:not(:disabled) {{ transform: translateY(2px); box-shadow: 0 1px 0 var(--lip); }}
    .btn:disabled {{ opacity: .5; cursor: not-allowed; }}
    .notice {{ display: none; margin-bottom: 14px; padding: 11px 13px; border-radius: 12px; font-size: 13px; line-height: 1.5; text-align: left; }}
    .notice.show {{ display: block; }}
    .notice.error {{ border: 1px solid rgba(var(--accent-rgb),.4); background: rgba(var(--accent-rgb),.07); color: var(--danger-text); }}
    .notice.locked {{ border: 1px solid rgba(var(--warn-rgb),.35); background: rgba(var(--warn-rgb),.07); color: var(--warn); }}
    .notice.ok {{ border: 1px solid rgba(47,209,124,.35); background: rgba(47,209,124,.08); color: var(--ok); }}
    .foot {{ margin-top: 20px; display: flex; align-items: center; justify-content: center; gap: 8px; font-family: var(--mono); font-size: 10.5px; letter-spacing: .08em; color: var(--muted); }}
    .foot svg {{ flex-shrink: 0; }}
    form.is-locked .field, form.is-locked .btn {{ opacity: .5; pointer-events: none; }}
    .trust-link {{ display: inline-block; margin-top: 16px; font-size: 12.5px; color: var(--text-2); text-decoration: underline; text-underline-offset: 3px; }}
    .trust-link:hover {{ color: var(--text); }}
    body.signing-in .card form, body.signing-in .lead, body.signing-in .trust-link {{ display: none; }}
  </style>
</head>
<body>
  <main class="wrap">
    <section class="card" aria-labelledby="gate-title">
      <div class="emblem" aria-hidden="true">
        <svg viewBox="0 0 16 16" aria-hidden="true"><rect x="6" y="0" width="1" height="1" fill="#1b1f3b"/><rect x="7" y="0" width="1" height="1" fill="#ffffff"/><rect x="8" y="0" width="1" height="1" fill="#ffd23f"/><rect x="9" y="0" width="1" height="1" fill="#1b1f3b"/><rect x="6" y="1" width="1" height="1" fill="#1b1f3b"/><rect x="7" y="1" width="2" height="1" fill="#ffd23f"/><rect x="9" y="1" width="1" height="1" fill="#1b1f3b"/><rect x="7" y="2" width="2" height="1" fill="#1b1f3b"/><rect x="3" y="3" width="10" height="1" fill="#1b1f3b"/><rect x="2" y="4" width="1" height="1" fill="#1b1f3b"/><rect x="3" y="4" width="3" height="1" fill="#ffffff"/><rect x="6" y="4" width="4" height="1" fill="#ff8080"/><rect x="10" y="4" width="2" height="1" fill="#ff4d4d"/><rect x="12" y="4" width="1" height="1" fill="#3ddc84"/><rect x="13" y="4" width="1" height="1" fill="#1b1f3b"/><rect x="2" y="5" width="1" height="1" fill="#1b1f3b"/><rect x="3" y="5" width="1" height="1" fill="#ffffff"/><rect x="4" y="5" width="8" height="1" fill="#ff4d4d"/><rect x="12" y="5" width="1" height="1" fill="#c92f43"/><rect x="13" y="5" width="1" height="1" fill="#1b1f3b"/><rect x="1" y="6" width="2" height="1" fill="#1b1f3b"/><rect x="3" y="6" width="1" height="1" fill="#ff4d4d"/><rect x="4" y="6" width="8" height="1" fill="#1b1f3b"/><rect x="12" y="6" width="1" height="1" fill="#c92f43"/><rect x="13" y="6" width="2" height="1" fill="#1b1f3b"/><rect x="0" y="7" width="1" height="1" fill="#1b1f3b"/><rect x="1" y="7" width="1" height="1" fill="#3a86ff"/><rect x="2" y="7" width="1" height="1" fill="#1b1f3b"/><rect x="3" y="7" width="1" height="1" fill="#ff4d4d"/><rect x="4" y="7" width="1" height="1" fill="#1b1f3b"/><rect x="5" y="7" width="1" height="1" fill="#3a5bd1"/><rect x="6" y="7" width="1" height="1" fill="#16204a"/><rect x="7" y="7" width="1" height="1" fill="#3a5bd1"/><rect x="8" y="7" width="3" height="1" fill="#16204a"/><rect x="11" y="7" width="1" height="1" fill="#1b1f3b"/><rect x="12" y="7" width="1" height="1" fill="#c92f43"/><rect x="13" y="7" width="1" height="1" fill="#1b1f3b"/><rect x="14" y="7" width="1" height="1" fill="#3a86ff"/><rect x="15" y="7" width="1" height="1" fill="#1b1f3b"/><rect x="0" y="8" width="1" height="1" fill="#1b1f3b"/><rect x="1" y="8" width="1" height="1" fill="#3a86ff"/><rect x="2" y="8" width="1" height="1" fill="#1b1f3b"/><rect x="3" y="8" width="1" height="1" fill="#ff4d4d"/><rect x="4" y="8" width="1" height="1" fill="#1b1f3b"/><rect x="5" y="8" width="1" height="1" fill="#16204a"/><rect x="6" y="8" width="1" height="1" fill="#ffffff"/><rect x="7" y="8" width="2" height="1" fill="#16204a"/><rect x="9" y="8" width="1" height="1" fill="#ffffff"/><rect x="10" y="8" width="1" height="1" fill="#16204a"/><rect x="11" y="8" width="1" height="1" fill="#1b1f3b"/><rect x="12" y="8" width="1" height="1" fill="#c92f43"/><rect x="13" y="8" width="1" height="1" fill="#1b1f3b"/><rect x="14" y="8" width="1" height="1" fill="#3a86ff"/><rect x="15" y="8" width="1" height="1" fill="#1b1f3b"/><rect x="0" y="9" width="1" height="1" fill="#1b1f3b"/><rect x="1" y="9" width="1" height="1" fill="#3a86ff"/><rect x="2" y="9" width="1" height="1" fill="#1b1f3b"/><rect x="3" y="9" width="1" height="1" fill="#ff4d4d"/><rect x="4" y="9" width="1" height="1" fill="#1b1f3b"/><rect x="5" y="9" width="1" height="1" fill="#16204a"/><rect x="6" y="9" width="1" height="1" fill="#3ae0ff"/><rect x="7" y="9" width="2" height="1" fill="#16204a"/><rect x="9" y="9" width="1" height="1" fill="#3ae0ff"/><rect x="10" y="9" width="1" height="1" fill="#16204a"/><rect x="11" y="9" width="1" height="1" fill="#1b1f3b"/><rect x="12" y="9" width="1" height="1" fill="#c92f43"/><rect x="13" y="9" width="1" height="1" fill="#1b1f3b"/><rect x="14" y="9" width="1" height="1" fill="#3a86ff"/><rect x="15" y="9" width="1" height="1" fill="#1b1f3b"/><rect x="1" y="10" width="2" height="1" fill="#1b1f3b"/><rect x="3" y="10" width="1" height="1" fill="#ff4d4d"/><rect x="4" y="10" width="8" height="1" fill="#1b1f3b"/><rect x="12" y="10" width="1" height="1" fill="#c92f43"/><rect x="13" y="10" width="2" height="1" fill="#1b1f3b"/><rect x="2" y="11" width="1" height="1" fill="#1b1f3b"/><rect x="3" y="11" width="1" height="1" fill="#ff4d4d"/><rect x="4" y="11" width="1" height="1" fill="#ff9fb2"/><rect x="5" y="11" width="1" height="1" fill="#ff4d4d"/><rect x="6" y="11" width="1" height="1" fill="#1b1f3b"/><rect x="7" y="11" width="2" height="1" fill="#ff4d4d"/><rect x="9" y="11" width="1" height="1" fill="#1b1f3b"/><rect x="10" y="11" width="1" height="1" fill="#ff4d4d"/><rect x="11" y="11" width="1" height="1" fill="#ff9fb2"/><rect x="12" y="11" width="1" height="1" fill="#c92f43"/><rect x="13" y="11" width="1" height="1" fill="#1b1f3b"/><rect x="2" y="12" width="1" height="1" fill="#1b1f3b"/><rect x="3" y="12" width="1" height="1" fill="#ff4d4d"/><rect x="4" y="12" width="3" height="1" fill="#c92f43"/><rect x="7" y="12" width="2" height="1" fill="#1b1f3b"/><rect x="9" y="12" width="3" height="1" fill="#c92f43"/><rect x="12" y="12" width="1" height="1" fill="#ff4d4d"/><rect x="13" y="12" width="1" height="1" fill="#1b1f3b"/><rect x="3" y="13" width="10" height="1" fill="#1b1f3b"/></svg>
      </div>
      <h1 class="title" id="gate-title">PixelBro</h1>
      <div class="eyebrow">SECURE ACCESS</div>
      <p class="lead">This device isn't paired yet. Enter the 8-character pairing code shown on the PixelBro host, or a one-time guest code you were given. Letters are case-sensitive.</p>

      <div id="gate-notice" class="notice" role="status" aria-live="polite"></div>

      <form id="gate-form" autocomplete="off" novalidate>
        <div class="field">
          <label for="gate-dev-name">Device name</label>
          <input type="text" id="gate-dev-name" class="input" value="{dev_name}" maxlength="80" required />
        </div>
        <div class="field">
          <label for="gate-code">Pairing or guest code</label>
          <input type="text" id="gate-code" class="input code" placeholder="•••• ••••" maxlength="9" inputmode="text" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" pattern="[0-9A-Za-z ]*" required autofocus />
        </div>
        <button type="submit" id="gate-submit-btn" class="btn">Pair this device</button>
      </form>

      {trust_link_html}

      <div class="foot">
        <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
        <span>PAIRED DEVICES ONLY · ATTEMPTS ARE MONITORED</span>
      </div>
    </section>
  </main>

  <script>
    (function () {{
      var form = document.getElementById('gate-form');
      var codeEl = document.getElementById('gate-code');
      var nameEl = document.getElementById('gate-dev-name');
      var btn = document.getElementById('gate-submit-btn');
      var notice = document.getElementById('gate-notice');
      var locked = {locked_attr};
      var pollTimer = null;
      var LOCKED_TEXT = 'Pairing is temporarily unavailable. Please try again later.';
      var CAN_KEY = window.isSecureContext && window.crypto && crypto.subtle && window.indexedDB;

      // ---- Device key store: an unexportable ECDSA key kept in IndexedDB on this device only ----
      function idb(mode, fn) {{
        return new Promise(function (resolve, reject) {{
          var open = indexedDB.open('pixelbro-device', 1);
          open.onupgradeneeded = function () {{ open.result.createObjectStore('keys'); }};
          open.onerror = function () {{ reject(open.error); }};
          open.onsuccess = function () {{
            var tx = open.result.transaction('keys', mode);
            var req = fn(tx.objectStore('keys'));
            tx.oncomplete = function () {{ resolve(req && req.result); }};
            tx.onerror = function () {{ reject(tx.error); }};
          }};
        }});
      }}
      function loadKey() {{ return idb('readonly', function (st) {{ return st.get('device'); }}); }}
      function saveKey(rec) {{ return idb('readwrite', function (st) {{ return st.put(rec, 'device'); }}); }}
      function clearKey() {{ return idb('readwrite', function (st) {{ return st.delete('device'); }}); }}
      function b64(buf) {{ return btoa(String.fromCharCode.apply(null, new Uint8Array(buf))); }}
      function post(url, body) {{
        return fetch(url, {{ method: 'POST', credentials: 'same-origin', headers: {{ 'Content-Type': 'application/json' }}, body: JSON.stringify(body) }});
      }}
      function keyLogin(rec) {{
        return post('/api/v1/auth/challenge', {{ device_id: rec.device_id }})
          .then(function (r) {{ return r.json(); }})
          .then(function (c) {{
            return crypto.subtle.sign({{ name: 'ECDSA', hash: 'SHA-256' }}, rec.privateKey, new TextEncoder().encode(c.nonce))
              .then(function (sig) {{ return post('/api/v1/auth/key-login', {{ device_id: rec.device_id, nonce: c.nonce, signature: b64(sig) }}); }});
          }})
          .then(function (r) {{ return r.ok; }});
      }}

      function show(kind, text) {{
        notice.className = 'notice show ' + kind;
        notice.textContent = text;
      }}
      function hide() {{ notice.className = 'notice'; notice.textContent = ''; }}

      function setLocked(on) {{
        locked = on;
        form.classList.toggle('is-locked', on);
        btn.disabled = on;
        codeEl.disabled = on;
        if (on) {{
          show('locked', LOCKED_TEXT);
          if (!pollTimer) pollTimer = setInterval(checkStatus, 20000);
        }} else {{
          if (pollTimer) {{ clearInterval(pollTimer); pollTimer = null; }}
          if (notice.classList.contains('locked')) hide();
        }}
      }}

      function checkStatus() {{
        fetch('/api/v1/session-context', {{ credentials: 'same-origin', cache: 'no-store' }})
          .then(function (r) {{ return r.json(); }})
          .then(function (d) {{
            if (d.authenticated) {{ location.replace('/'); return; }}
            setLocked(Boolean(d.security_gate && d.security_gate.is_locked));
          }})
          .catch(function () {{}});
      }}

      codeEl.addEventListener('input', function () {{
        var d = codeEl.value.replace(/[^0-9A-Za-z]/g, '').slice(0, 8);
        codeEl.value = d.length > 4 ? d.slice(0, 4) + ' ' + d.slice(4) : d;
        if (notice.classList.contains('error')) hide();
      }});

      form.addEventListener('submit', function (e) {{
        e.preventDefault();
        if (locked) return;
        var code = codeEl.value.replace(/[^0-9A-Za-z]/g, '');
        if (code.length !== 8) {{ show('error', 'Enter all 8 characters of the code.'); codeEl.focus(); return; }}
        btn.disabled = true;
        btn.textContent = 'Verifying…';
        hide();
        // Over HTTPS, create this device's key first; its private half can never leave the browser.
        var keyPair = null;
        var prep = CAN_KEY
          ? crypto.subtle.generateKey({{ name: 'ECDSA', namedCurve: 'P-256' }}, false, ['sign', 'verify'])
              .then(function (kp) {{ keyPair = kp; return crypto.subtle.exportKey('spki', kp.publicKey); }})
              .then(function (spki) {{ return b64(spki); }})
              .catch(function () {{ return null; }})
          : Promise.resolve(null);
        prep
          .then(function (pub) {{
            return post('/api/v1/auth/pair', {{ code: code, device_name: nameEl.value.trim(), public_key: pub }});
          }})
          .then(function (r) {{ return r.json().then(function (d) {{ return {{ ok: r.ok, status: r.status, data: d }}; }}); }})
          .then(function (res) {{
            if (res.ok) {{
              var done = function () {{
                show('ok', 'Paired. Opening PixelBro…');
                btn.textContent = 'Paired';
                setTimeout(function () {{ location.replace('/'); }}, 600);
              }};
              if (keyPair && res.data.device && res.data.device.key_bound) {{
                saveKey({{ device_id: res.data.device.device_id, privateKey: keyPair.privateKey, publicKey: keyPair.publicKey }})
                  .then(done, done);
              }} else {{
                done();
              }}
              return;
            }}
            btn.textContent = 'Pair this device';
            btn.disabled = false;
            codeEl.value = '';
            if (res.status === 429 || (res.data.security_gate && res.data.security_gate.is_locked)) {{
              setLocked(true);
            }} else {{
              show('error', res.data.detail || "That code didn't work.");
              codeEl.focus();
            }}
          }})
          .catch(function () {{
            btn.textContent = 'Pair this device';
            btn.disabled = false;
            show('error', "Couldn't reach PixelBro. Check your connection and try again.");
          }});
      }});

      // A previously paired device whose short session expired signs itself back in with its key.
      if (CAN_KEY) {{
        loadKey().then(function (rec) {{
          if (!rec || !rec.device_id || !rec.privateKey) {{ setLocked(locked); return; }}
          document.body.classList.add('signing-in');
          show('ok', 'Signing in securely…');
          keyLogin(rec).then(function (ok) {{
            if (ok) {{ location.replace('/'); return; }}
            clearKey();
            document.body.classList.remove('signing-in');
            hide();
            setLocked(locked);
          }}, function () {{
            document.body.classList.remove('signing-in');
            hide();
            setLocked(locked);
          }});
        }}, function () {{ setLocked(locked); }});
      }} else {{
        setLocked(locked);
      }}
    }})();
  </script>
</body>
</html>"""
    return HTMLResponse(content=html_content)


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def root_index(request: Request) -> Response:
    ctx = getattr(request.state, "device_ctx", None) or inspect_client_device(request)
    seal_id = getattr(request.state, "gate_seal_id", None)
    if not ctx.get("authenticated"):
        gate_status = get_security_gate_status(seal_id)
        return render_security_gate_page(request, ctx, gate_status)
    return FileResponse(str(STATIC_DIR / "index.html"))
