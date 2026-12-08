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
import urllib.parse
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
from . import db_maintenance, elevation, library, mindscape, studio
from .database import (
    GUEST_PROFILE_ID,
    get_conn,
    PROTECTED_PROFILE_IDS,
    hard_delete_device,
    hard_delete_profile,
    raw_table_rows,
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
    memories_visible_to,
    task_visible,
    tasks_visible_to,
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
    merge_user_profiles,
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
from . import chat_guard, facts, model_store, public_cert, sentinel, tls
from .music import music_engine
from .jobs import job_tracker
from . import video as video_mod

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = PROJECT_ROOT / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)

SERVER_PORT = int(os.environ.get("PIXELBRO_PORT", "6969"))  # same source as backend/serve.py
COOKIE_NAME = "pixelbro_device_token"
COOKIE_MAX_AGE = DEVICE_COOKIE_MAX_AGE  # rolling 30 days, renewed on every token rotation
# Static files are ONLY served to authenticated/paired devices and the Host — ZERO static assets
# (including manifest, icons, fonts, JS, CSS, media) are exposed prior to verifying a security code.
_STATIC_ALLOWED_RE = re.compile(
    r"^/static/(app\.js|styles\.css|glass\.css|desktop\.css|index\.html|generated/(?:jarvis|pixelbro)_gen_[A-Za-z0-9_\-]{1,80}\.png"
    r"|generated_audio/(?:jarvis|pixelbro)_song_[A-Za-z0-9_\-]{1,80}\.(m4a|mp3)"
    r"|generated_video/pixelbro_vid_[A-Za-z0-9_\-]{1,80}\.(mp4|jpg)|generated_video/pixelbro_vid_[A-Za-z0-9_\-]{1,80}_draft\.webp"
    r"|generated/pixelbro_gen_[A-Za-z0-9_\-]{1,80}_draft\.jpg"
    r"|generated_ai/pixelbro_ai_[A-Za-z0-9_\-]{1,80}\.(gif|png|html|m4a)|generated_ai/pixelbro_ai_[A-Za-z0-9_\-]{1,80}_poster\.jpg"
    r"|fonts/[a-z0-9-]{1,40}\.woff2|icons/pixelbro-(?:[0-9]{2,3}|maskable-512)\.png|manifest\.webmanifest)$"
)
_ROBOTS_HEADER = "noindex, nofollow, noarchive, nosnippet, noimageindex, noai, noimageai"
_ROBOTS_TXT = (
    "User-agent: *\n"
    "Disallow: /\n"
)
_PREAUTH_SEAL_PATHS = frozenset({"/", "/api/v1/session-context", "/api/v1/auth/pair"})
_AUTH_CHALLENGE_LIMIT_PER_IP = 10
_AUTH_CHALLENGE_LIMIT_GLOBAL = 60
_AUTH_KEY_LOGIN_LIMIT_PER_IP = 8
_AUTH_SESSION_CTX_LIMIT_PER_IP = 8
_AUTH_KEY_WINDOW_SEC = 60
_PREAUTH_MAX_BODY_BYTES = 4096  # /api/v1/auth/* payloads are tiny (< 512 bytes)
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


def _home_lan_trusted() -> bool:
    """Whether this server sits on the home network, so its own LAN address means "the Mac itself" and devices on the
    LAN may address it by IP. False for the brain on a VPS: there the "LAN address" is the server's public IP, which
    must never carry host trust (only loopback and the paired Mac node's signed requests do)."""
    from . import cluster

    return not cluster.is_brain()


def _lan_request_for_lan_ip(request: Request, host_name: str) -> bool:
    """The PixelBro iPhone app at home talks to the Mac by its local address (found over Bonjour, still checking the
    real certificate for the public name). Allowed only from a device on the home network: a connection forwarded in
    from the internet carries the outside client's public address, so scanners still get a 421."""
    if not _home_lan_trusted():
        return False
    peer = (request.client.host if request.client else "") or ""
    try:
        import ipaddress

        addr = ipaddress.ip_address(peer)
        return bool(host_name) and host_name == get_lan_ip() and addr.is_private and not addr.is_loopback
    except ValueError:
        return False


def _on_tailnet_listener(request: Request) -> bool:
    """The request came in on the brain's Tailscale listener (only the owner's own machines can reach it)."""
    from . import cluster, legion

    local = ((request.scope.get("server") or ("", 0))[0] or "")
    return cluster.is_brain() and legion.is_tailnet(local)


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
    if hostname in ("localhost", "127.0.0.1", "::1", "0.0.0.0") or (_home_lan_trusted() and hostname == get_lan_ip()):
        return True
    if hostname.endswith(".local") or hostname.endswith(".localhost"):
        return True
    try:
        return hostname == socket.gethostname().strip().lower()
    except Exception:
        return False


def _is_physical_host(raw_socket_ip: str, headers: Any, is_mobile_ua: bool, scope: Optional[Dict[str, Any]] = None) -> bool:
    """
    Physical Host MacBook Pro check. Requires ALL of:
    - direct TCP peer is loopback or this Mac's own LAN IP — or, when this server is the brain on a VPS, a request
      the paired Mac node forwarded from the Mac's own browser over the tailnet with a valid host-link signature
      (backend/cluster.py; the node applies these same checks on the Mac before signing),
    - no reverse-proxy / tunnel forwarding headers,
    - a desktop (non-mobile) user agent,
    - a local `Host:` header (see `_host_header_is_local`).
    """
    if is_mobile_ua or _has_proxy_headers(headers):
        return False
    if raw_socket_ip not in _LOOPBACK_PEERS and not (_home_lan_trusted() and raw_socket_ip == get_lan_ip()):
        from . import cluster

        # The node already required a local Host header on the Mac before signing (a WebSocket it opens carries
        # this server's tailnet address as Host, which it can't override, so that check isn't repeated here)
        return scope is not None and cluster.host_link_ok(scope, headers)
    return _host_header_is_local(headers)


def _is_same_origin(headers: Any) -> bool:
    """True when Fetch metadata and Origin (if present) confirm a same-origin or direct non-browser request."""
    sfs = (headers.get("sec-fetch-site") or "").strip().lower()
    if sfs and sfs not in ("same-origin", "none"):
        return False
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
    is_host = _is_physical_host(raw_socket_ip, request.headers, is_mobile_ua, request.scope)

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
        "can_op": bool(dev_record.get("allow_op")),
        "profile_id": prof_id,
        "device_id": dev_record.get("device_id"),
        "can_access_admin": bool(dev_record.get("allow_admin")) or op_active,
        "can_show_code": bool(dev_record.get("allow_show_code")) or op_active,
        "client_ip": effective_ip,
        "key_bound": bool(dev_record.get("key_bound")),
        "device_name": dev_record.get("device_name") or "",
    }


def _inspect_websocket_device(ws: WebSocket) -> Dict[str, Any]:
    raw_socket_ip = (ws.client.host if ws.client else "") or ""
    effective_ip = _get_true_client_ip(raw_socket_ip, ws.headers)
    ua = ws.headers.get("user-agent", "")
    is_mobile_ua = bool(_MOBILE_UA_RE.search(ua))
    # Browsers always send Origin on WebSocket handshakes: a cross-origin page must never ride the
    # Host's loopback trust or a paired device's cookie (Cross-Site WebSocket Hijacking).
    if _is_same_origin(ws.headers) and _is_physical_host(raw_socket_ip, ws.headers, is_mobile_ua, ws.scope):
        return {
            "authenticated": True,
            "is_host": True,
            "profile_id": "usr-host",
            "device_id": "host-m1pro",
            "is_physical_host": True,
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
_MAX_REQUESTS_PER_WINDOW = 12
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


def _preauth_headers(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    h = {
        "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        "X-Robots-Tag": _ROBOTS_HEADER,
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Connection": "close",
    }
    if extra:
        h.update(extra)
    return h


def _is_preauth_route_allowed(request: Request, path: str, has_public_cert: bool) -> bool:
    """Strict zero-trust allowlist of the ONLY routes reachable before verifying a security code.
    Every other route (API, static, docs, unknown paths, wrong methods) is blocked at the middleware wall
    with a uniform bare 401 so outsiders gain zero knowledge about endpoints or existence."""
    method = request.method.upper()
    if path == "/" and method in ("GET", "HEAD"):
        return True
    if path == "/robots.txt" and method in ("GET", "HEAD"):
        return True
    if path == "/api/v1/session-context" and method == "GET":
        return True
    if path == "/api/v1/auth/pair" and method == "POST":
        return True
    if path in ("/api/v1/auth/challenge", "/api/v1/auth/key-login") and method == "POST":
        return True
    if path == "/api/v1/network/join" and method == "POST" and _on_tailnet_listener(request):
        return True
    # Sandboxed PixelOS iframes have opaque null origins (no cookies) and authenticate via an HMAC-signed
    # short-lived token issued only to an already-authenticated user. Reject invalid tokens right at the wall.
    if path.startswith("/api/v1/pixelos/net/"):
        rest = path[len("/api/v1/pixelos/net/"):]
        token = rest.split("/", 1)[0]
        if token:
            from . import pixelnet

            if pixelnet.check_token(token):
                return True
        return False
    if not has_public_cert and method in ("GET", "HEAD") and path in (
        "/trust",
        "/trust/pixelbro-ca.crt",
        "/trust/pixelbro-ca.mobileconfig",
    ):
        return True
    return False


@app.middleware("http")
async def security_and_rolling_cookie_middleware(request: Request, call_next):
    """
    Every request: identify the device, rate-limit, answer only our own domain, enforce the strict zero-trust
    pre-auth route wall (blocking ALL non-allowlisted routes prior to security-code verification), gate static
    files by viewer, cap body size, block cross-origin writes, then add anti-crawling & security headers.
    """
    ctx = inspect_client_device(request)
    seal_id, signed_seal = _extract_or_issue_gate_seal(request)
    # A fresh nonce per response: only inline scripts carrying it run (see with_script_nonce)
    request.state.csp_nonce = secrets.token_urlsafe(18)
    request.state.device_ctx = ctx
    request.state.gate_seal_id = seal_id
    request.state.signed_gate_seal = signed_seal
    request.state.preauth_blocked = False
    request.state.sentinel_wrong_host = False

    # Rate limiting on rapid client refreshes / flooding
    if ctx.get("authenticated") and ctx.get("device_id"):
        allowed = _check_ip_rate_limit(f"device:{ctx['device_id']}", _MAX_REQUESTS_PER_WINDOW_PAIRED)
    else:
        allowed = _check_ip_rate_limit(ctx.get("client_ip", ""))
    if not allowed:
        return Response(
            status_code=429,
            content=b"" if not ctx.get("authenticated") else b'{"detail":"Too many requests. Please slow down."}',
            media_type=None if not ctx.get("authenticated") else "application/json",
            headers=_preauth_headers({"Retry-After": "2"}),
        )

    # Copied cookie caught: tell the Host right away and clear the cookie on this client.
    if ctx.get("auth_status") == "clone_detected":
        flagged = ctx.get("flagged_device") or {}
        sentinel.note("cookie_clone", ctx.get("client_ip", ""),
                      f"a copied login cookie for '{flagged.get('device_name', 'a device')}' was used; that device was revoked", "high")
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
    # scan IP addresses, or anything replaying requests with another Host, get a bare zero-info 421.
    has_pub_cert = public_cert.has_certificate()
    domain = public_cert.configured_domain() if has_pub_cert else ""
    if domain and not ctx.get("is_host"):
        host_name = (request.headers.get("host") or "").split(":")[0].strip().lower()
        if host_name in public_cert.configured_aliases():
            # An old name (e.g. from before the PixelBro rebrand): send browsers to the current root only.
            return Response(
                status_code=301 if request.method in ("GET", "HEAD") else 308,
                headers=_preauth_headers({"Location": f"https://{domain}:{SERVER_PORT}/"}),
            )
        if host_name != domain and not _lan_request_for_lan_ip(request, host_name) and not _on_tailnet_listener(request):
            request.state.sentinel_wrong_host = True
            return Response(status_code=421, content=b"", headers=_preauth_headers())

    path = request.url.path

    # ZERO-TRUST PRE-AUTH ROUTE WALL:
    # Any device that has NOT verified a security code (or proven a valid paired device session / PixelOS token)
    # is blocked BEFORE FastAPI routing on EVERY route outside the minimal verification allowlist.
    # Returning a uniform bare 401 prevents endpoint enumeration (no 401 vs 404 vs 405 vs 422 oracle) while
    # keeping automatic key-login refresh working on paired native apps & browsers whose rolling cookie lapsed.
    if not ctx.get("authenticated") and not ctx.get("is_host"):
        if not _is_preauth_route_allowed(request, path, has_pub_cert):
            request.state.preauth_blocked = True
            resp = Response(status_code=401, content=b"", headers=_preauth_headers())
            if ctx.get("auth_status") in ("clone_detected", "invalid") and request.cookies.get(COOKIE_NAME):
                resp.delete_cookie(COOKIE_NAME, path="/")
            return resp
        if path == "/robots.txt":
            return Response(
                status_code=200,
                content=b"" if request.method == "HEAD" else _ROBOTS_TXT.encode("ascii"),
                media_type="text/plain; charset=utf-8",
                headers=_preauth_headers(),
            )

    # The local-CA install page is only meaningful while no trusted certificate exists
    if domain and path.startswith("/trust"):
        return JSONResponse(status_code=404, content={"detail": "Not found."})

    # Static files: paired devices / Host only, and only the files the app actually uses
    if path in ("/index.html", "/static/index.html"):
        # The app page is only served at "/", where its inline scripts get this response's CSP nonce
        return Response(status_code=302, headers={"Location": "/", "Cache-Control": "no-store", "X-Robots-Tag": _ROBOTS_HEADER})
    if path == "/index.html" or path.startswith("/static"):
        if not ctx.get("authenticated") or not _STATIC_ALLOWED_RE.fullmatch(path):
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
                if not ctx.get("authenticated") and path.startswith("/api/v1/auth/"):
                    limit = _PREAUTH_MAX_BODY_BYTES
                else:
                    limit = (library.UPLOAD_MAX_BYTES + 1_000_000 if path == "/api/v1/uploads"
                             else 17_000_000 if path.startswith("/api/v1/phone/jobs/") and path.endswith("/result")
                             else 210_000_000 if path == "/api/v1/app-packages"
                             else 12_000_000 if path == "/api/v1/pixelos/apps"  # an HTML/JS app (and its code files) as JSON text
                             else 6_000_000 if path == "/api/v1/assistant/turn"  # live Legion Vision camera/screen snapshots (base64 JPEG)
                             else 1_500_000 if path.startswith("/api/v1/pixelos/net/")  # an app's request (1 MB body, base64)
                             else MAX_REQUEST_BODY_BYTES)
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
        if ctx.get("authenticated"):
            sentinel.note("cross_site", ctx.get("client_ip", ""),
                          f"a web page ({origin[:60] or 'another site'}) tried to send requests to PixelBro through "
                          f"'{ctx.get('device_name') or 'a paired browser'}'; it was blocked", "medium")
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

    # Security & Anti-Crawling Headers (every single response)
    response.headers["X-Robots-Tag"] = _ROBOTS_HEADER
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    if is_https:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    # WebSockets only back to this same host (was any ws:/wss: address: an injected script couldn't run anyway,
    # but data could have been sent anywhere over a socket)
    ws_host = re.sub(r"[^A-Za-z0-9.:\[\]-]", "", request.headers.get("host", ""))[:120]
    # Plain ws:// only where the page itself is plain HTTP (the Host's loopback / tailnet address)
    ws_src = (f"wss://{ws_host}" if is_https else f"wss://{ws_host} ws://{ws_host}") if ws_host else "wss:"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        f"script-src 'self' 'nonce-{request.state.csp_nonce}'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        f"connect-src 'self' {ws_src}; "
        "object-src 'none'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )
    if ctx.get("authenticated") or ctx.get("is_host"):
        # When the server last started is for the household's apps (they reload on a new boot), not for visitors
        response.headers["X-PixelBro-Boot-Id"] = SERVER_BOOT_ID
    if (
        request.url.path == "/"
        or request.url.path.startswith("/api/")
        or request.url.path.startswith("/static/generated/")
        or request.url.path.endswith("_draft.webp")  # live drafts change at the same URL
        or request.url.path in ("/static/app.js", "/static/styles.css", "/static/glass.css", "/static/desktop.css", "/static/index.html")
    ):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    if request.url.path.startswith("/api/v1/pixelos/net/") and request.url.path.endswith("/page"):
        # A web page an app linked to, rebuilt by backend/linkreader.py: no scripts, nothing but PixelBro's filtered paths
        from . import linkreader as _lr, pixelos as _pixelos

        own = f"{request.url.scheme}://{request.headers.get('host', '')}"
        response.headers["Content-Security-Policy"] = "sandbox; " + _lr.page_csp(_pixelos.net_sources(own))
        response.headers["Cross-Origin-Resource-Policy"] = "cross-origin"
        if "X-Frame-Options" in response.headers:
            del response.headers["X-Frame-Options"]
    elif request.url.path.startswith("/api/v1/pixelos/net/"):
        # A website's answer fetched for a PixelOS app (backend/pixelnet.py): never a live page on PixelBro's address
        response.headers["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"
        # Apps run in sandboxed frames with their own blank origin: their pictures, scripts and files load from here
        # cross-origin, which a same-origin resource policy would block (Chrome and Android's WebView enforce it)
        response.headers["Cross-Origin-Resource-Policy"] = "cross-origin"
        if "X-Frame-Options" in response.headers:
            del response.headers["X-Frame-Options"]
    if request.url.path.startswith(("/api/v1/pixelos/apps/", "/api/v1/pixelos/creations/")) and request.url.path.endswith("/run"):
        # An imported PixelOS app (backend/pixelos.py): sandboxed, blank origin; its only network is PixelBro's filtered
        # connection (backend/pixelnet.py). PixelBro's own games get no network at all.
        from . import pixelos as _pixelos

        own = f"{request.url.scheme}://{request.headers.get('host', '')}"
        response.headers["Content-Security-Policy"] = (_pixelos.header_csp(own, net=True) if request.url.path.startswith("/api/v1/pixelos/apps/")
                                                       else _pixelos.HEADER_CSP)
        if "X-Frame-Options" in response.headers:
            del response.headers["X-Frame-Options"]
    if request.url.path.startswith("/static/generated_ai/") and request.url.path.endswith(".html"):
        # PixelBro's own games: an opaque, sandboxed origin with no network, so they can't touch PixelBro or anything else
        # Framed only by PixelBro's own page at the address it was loaded from (the Gallery viewer), never by others
        own = f"{request.url.scheme}://{request.headers.get('host', '')}".replace("'", "")
        response.headers["Content-Security-Policy"] = (
            "sandbox allow-scripts allow-pointer-lock; default-src 'none'; script-src 'unsafe-inline'; "
            "style-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; font-src data:; connect-src 'none'; "
            f"frame-ancestors {own}")
        if "X-Frame-Options" in response.headers:
            del response.headers["X-Frame-Options"]  # frame-ancestors above is the stricter, exact rule
        response.headers["X-Content-Type-Options"] = "nosniff"

    # Only bind the signed Gate Seal cookie on authenticated requests or the pairing gate itself
    # (never hand cookies to unauthenticated probes or scrapers).
    if ctx.get("authenticated") or path in _PREAUTH_SEAL_PATHS:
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


@app.middleware("http")
async def sentinel_middleware(request: Request, call_next):
    """The security sentinel (backend/sentinel.py): outermost middleware.
    1. Already-blocked IPs/subnets get an immediate zero-info 403 (unless presenting a real household cookie).
    2. Pre-routing anti-crawler/scraper/scanner/exploit wall (`inspect_inbound`) immediately blocks external
       crawlers, AI scrapers, headless browsers, automated scripts, exploit probes, and prompt injections BEFORE
       serving any page or API response.
    3. Every answer (including pre-auth route-wall denials and wrong-Host probes) is fed to Sentinel's behavioral
       risk scorer and Server LLM intrusion analyst."""
    peer = (request.client.host if request.client else "") or ""
    ip = _get_true_client_ip(peer, request.headers)
    ua = request.headers.get("user-agent", "")
    raw_cookie = request.cookies.get(COOKIE_NAME, "")
    has_valid_cookie = _household_cookie(raw_cookie, ua) if raw_cookie else False

    if sentinel.blocked(ip, request.method, request.url.path, ua):
        if not has_valid_cookie:
            return Response(status_code=403, content=b"", headers=_preauth_headers())
        sentinel.release_for_household(ip)  # a paired device on a new network: let it in, its address is the household's

    inbound = sentinel.inspect_inbound(
        ip, request.method, request.url.path, ua, headers=request.headers,
        listener="app", authenticated=has_valid_cookie, has_cookie=has_valid_cookie,
    )
    if inbound and inbound.get("block"):
        return Response(status_code=403, content=b"", headers=_preauth_headers())

    response = await call_next(request)
    try:
        ctx = getattr(request.state, "device_ctx", None) or {}
        sentinel.observe(
            ctx.get("client_ip") or ip, response.status_code, request.method, request.url.path,
            ua, authenticated=bool(ctx.get("authenticated")),
            has_cookie=has_valid_cookie, listener="app", device_id=ctx.get("device_id") or "",
            headers=request.headers,
            preauth_blocked=bool(getattr(request.state, "preauth_blocked", False)),
            wrong_host=bool(getattr(request.state, "sentinel_wrong_host", False)),
        )
    except Exception:
        pass
    return response


def _household_cookie(raw: str, user_agent: str = "") -> bool:
    """A blocked address presenting a real paired device's cookie (read-only check, no rotation)."""
    raw = (raw or "").strip()
    if not raw:
        return False
    try:
        from .database import device_cookie_known

        return device_cookie_known(raw, user_agent=user_agent)
    except Exception:
        return False


def with_script_nonce(request: Request, html_text: str) -> str:
    """Stamps this response's CSP nonce on every inline <script> of a page we serve, so they run while any script
    injected into the page (which can't know the nonce) doesn't."""
    nonce = getattr(request.state, "csp_nonce", "")
    return html_text.replace("<script>", f'<script nonce="{nonce}">') if nonce else html_text


_INDEX_CACHE: Dict[str, Any] = {"mtime": 0.0, "text": ""}


def index_html_response(request: Request) -> HTMLResponse:
    path = STATIC_DIR / "index.html"
    mtime = path.stat().st_mtime
    if mtime != _INDEX_CACHE["mtime"]:
        _INDEX_CACHE.update(mtime=mtime, text=path.read_text(encoding="utf-8"))
    return HTMLResponse(with_script_nonce(request, _INDEX_CACHE["text"]))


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
    ctx = require_authenticated_device(request)  # unpaired callers get the same 401 as everywhere (no endpoint map)
    if not ctx.get("is_physical_host"):
        raise HTTPException(status_code=403, detail="Only the host Mac itself can do this.")
    return ctx


def require_strict_host_device(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    if not ctx["is_host"]:
        raise HTTPException(status_code=403, detail="Only the Host can do this.")
    return ctx


_PUBLIC_PROFILE_FIELDS = ("profile_id", "display_name", "avatar_color", "honorific", "role_relation", "public_summary")
_IP_IN_LABEL_RE = re.compile(r"\s*\((?:\d{1,3}(?:\.\d{1,3}){3}|[0-9a-fA-F:]{3,39})\)")


def _sees_full_profile(profile_id: str, ctx: Dict[str, Any]) -> bool:
    """Full dossiers are for the person themself and the Host only (2026-11-29, user's rule): the Host Mac, a device
    signed in as the Host, or a device with OP mode switched on (acting as the Host). A device merely allowed OP mode
    no longer counts while it's switched off."""
    return bool(ctx.get("is_host") or ctx.get("is_physical_host") or ctx.get("profile_id") == "usr-host"
                or (profile_id and profile_id == ctx.get("profile_id")))


def profile_for_viewer(profile: Optional[Dict[str, Any]], ctx: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Shared household, private dossiers: the person and the Host see a profile in full (_sees_full_profile). Everyone
    else gets the name, how PixelBro addresses them, their role and the summary the server's brain writes for other
    people from shared chats only (dossier_keeper.refresh_public_summary): never the dossier, humour notes, response
    strategy, requests, facts or traits.
    """
    if profile is None:
        return None
    if _sees_full_profile(profile.get("profile_id") or "", ctx):
        return profile
    # IP addresses never leave in shared fields (old auto-written text sometimes named one)
    return {**{k: _scrub_ips(profile.get(k)) for k in _PUBLIC_PROFILE_FIELDS}, "limited": True}


def profiles_for_viewer(ctx: Dict[str, Any], profiles: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    return [profile_for_viewer(p, ctx) for p in (profiles if profiles is not None else list_user_profiles())]


def strip_ip_from_label(label: Any) -> Any:
    """'iPhone (203.0.113.10)' -> 'iPhone'. Other people's IP addresses are never shown to non-host devices."""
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
        if base.get("is_physical_host"):
            return base  # the physical Mac; an OP-mode device is re-checked so leaving OP drops host access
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

    async def broadcast_tasks(self) -> None:
        """The task list each viewer may see: the household list plus their own personal tasks (Host: all)."""
        tasks = list_tasks()
        await self._send_filtered("tasks_updated", lambda ctx: tasks_visible_to(*_viewer(ctx), tasks))

    async def broadcast_memories(self) -> None:
        mems = list_memories()
        await self._send_filtered("memories_updated", lambda ctx: memories_visible_to(*_viewer(ctx), mems))

    async def broadcast_facts(self, profile_id: str) -> None:
        """Someone's facts changed: their own devices and the Host reload them."""
        payload = {"profile_id": profile_id, "count": facts.count_for(profile_id)}
        await self._send_filtered("facts_updated", lambda ctx: payload if _sees_full_profile(profile_id, ctx) else None)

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
        if event_type == "chat_message" and isinstance(payload, dict):
            from . import notify

            asyncio.get_running_loop().create_task(notify.on_message(payload, chat_thread))  # phone notifications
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
    from . import clock as _clock

    _clock.startup()  # the household's time zone before any scheduler starts (the brain's server sits in another zone)
    from . import keyvault as _keyvault

    for _name, _what in (await asyncio.to_thread(_keyvault.maintain)).items():
        print(f"[keyvault] {_name}: {_what}", flush=True)
    job_tracker.set_listener(_publish_jobs)
    from .eta import eta_runner as _eta_runner
    _eta_runner.start(job_tracker)   # the time-left runner: re-estimates every running job once a second
    orchestrator.on_replying_change = _publish_jobs  # replies in progress travel with the job list
    _loop = asyncio.get_running_loop()
    set_audit_listener(lambda: _schedule_audit_push(_loop))
    from . import legion as _legion

    _spawn(_legion.host_stats_loop())  # the Mac's load, for the PC's dashboard
    from . import scheduler as _scheduler

    _scheduler.set_publisher(_scheduler_publish)
    from . import notify as _notify
    from . import studio as _studio_mod

    _notify.set_ws_sender(lambda ev, data, accept: ws_hub._send_filtered(ev, lambda ctx: data if accept(ctx) else None))
    _studio_mod.add_listener(lambda ev, data: _notify.on_creation(data) if ev == "ai_creation" else None)
    _scheduler.start()  # reminders and morning check-ins (household time)

    async def _sentinel_alert(severity: str, message: str, push: bool) -> None:
        await ws_hub.broadcast_to_host("security_alert", {"kind": "sentinel", "severity": severity, "message": message})
        if push:
            await _notify.deliver("usr-host", {"kind": "security", "title": "PixelBro security", "body": message[:180],
                                              "collapse": "pixelbro-security"})

    sentinel.set_alert_sender(_sentinel_alert)
    sentinel.start_background()  # the server model watches for attacks (backend/sentinel.py)
    from . import legion_update as _legion_update

    asyncio.create_task(_legion_update.send_when_online_loop())  # a worker release that waits for the Legion
    from . import optimizer as _optimizer, server_llm as _server_llm, dossier_keeper as _dossier_keeper

    if _server_llm.available():
        # The server's own model stays loaded: dossiers, chat summaries and the reply optimizer run on it (never replies)
        asyncio.create_task(_server_llm.keep_alive_loop())

        async def _dossier_updated(profile: Dict[str, Any], chat_id: str) -> None:
            await ws_hub.broadcast_profiles({"profiles": list_user_profiles(), "updated_profile": profile})
            orchestrator._schedule_warmup(chat_id, delay=0.5)  # the dossier is in the main model's prompt: re-read it

        _dossier_keeper.on_updated = _dossier_updated
        _dossier_keeper.start_background()
        _optimizer.start_background()
    from . import verify as _verify

    async def _verify_push() -> None:
        await ws_hub.broadcast_to_admins("verify_update", await _verify.state())

    _verify.on_change = _verify_push  # per-device model checks push their progress
    _start_bonjour()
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

    # PixelBro's studio: his own creations in his free time (Gallery > AI-Gen)
    studio.configure(runtime_manager, lambda: bool(orchestrator._inflight))

    async def on_studio(event: str, payload: Dict[str, Any]) -> None:
        await ws_hub.broadcast(event, payload)

    studio.add_listener(on_studio)
    studio.start_scheduler()
    from . import pixelos as _pixelos

    _pixelos.set_publisher(_pixelos_publish)
    _pixelos.start_background(_pixelos_scanned)  # imported PixelOS apps the server model couldn't scan yet
    db_maintenance.start()  # integrity check now, then a daily backup (backups/db, last 7 kept)


_BONJOUR: Dict[str, Any] = {"proc": None}


def _start_bonjour() -> None:
    """Advertises PixelBro on the home network (_pixelbro._tcp) so the iPhone app finds the Mac without an address.
    It only says a PixelBro is at this Mac's port; everything still needs a paired device and HTTPS."""
    try:
        _BONJOUR["proc"] = subprocess.Popen(
            ["/usr/bin/dns-sd", "-R", "PixelBro", "_pixelbro._tcp", "local", str(SERVER_PORT), "v=1"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        print(f"[bonjour] couldn't advertise: {exc}", flush=True)


async def on_shutdown() -> None:
    proc = _BONJOUR.get("proc")
    if proc is not None and proc.poll() is None:
        proc.terminate()
    # music_engine.stop: don't leave ACE-Step (several GB) running behind us
    for step in (elevation.shutdown, studio.shutdown, db_maintenance.shutdown, music_engine.stop):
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
    public_summary: Optional[str] = Field(default=None, max_length=600)  # what other household members see
    learned_traits: Optional[List[str]] = None
    avatar_color: Optional[str] = Field(default=None, max_length=20)
    style_requests: Optional[List[str]] = Field(default=None, max_length=8)  # their own "talk to me like..." requests


class ChatRequest(BaseModel):
    prompt: str = Field(..., max_length=12000)
    route_override: str = Field(default="auto", max_length=32)
    profile_id: Optional[str] = Field(default=None, max_length=64)
    chat_id: str = Field(default="chat-main", max_length=64)
    attachments: List[str] = Field(default_factory=list, max_length=8)  # library file IDs
    # The web app sets this: when the prompt becomes a background job (image, song, video...), answer right away
    # instead of holding the request open for the whole render. Older clients (the iOS Shortcut) wait as before.
    detach_heavy: bool = False
    # The phone's "Ask AI" bubble: what's on the screen (title and visible text) and, in PixelOS, the app in front
    screen: Optional[Dict[str, Any]] = None


class VisionFrame(BaseModel):
    """A single live camera or screen snapshot sent from the Legion Vision Module (base64 JPEG/PNG/WebP)."""
    label: str = Field(default="camera", max_length=32)  # camera | screen
    data: str = Field(..., max_length=3_000_000)


class AssistantTurnRequest(BaseModel):
    """Unified assistant turn for voice/vision nodes (Lenovo Legion), iOS/Android apps, and desktop clients."""
    text: str = Field(..., max_length=12000)
    source: str = Field(default="lenovo_voice", max_length=32)  # lenovo_voice | legion_vision | ios_app | desktop
    mode: str = Field(default="voice", max_length=16)           # voice | text
    context_ref: Optional[str] = Field(default=None, max_length=64)  # chat_id, "voice", or "chat-main"
    route_override: str = Field(default="auto", max_length=32)
    detach_heavy: bool = True
    stream: bool = True
    screen: Optional[Dict[str, Any]] = None
    images: List[VisionFrame] = Field(default_factory=list, max_length=2)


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
    remind_at: str = Field(default="", max_length=32)  # "YYYY-MM-DD HH:MM" household time (backend/scheduler.py)
    repeat: str = Field(default="", max_length=16)     # daily | weekdays | weekly | monthly
    personal: bool = False  # only the creator (and the Host) sees it


class MemoryCreateRequest(BaseModel):
    content: str = Field(..., max_length=1000)
    tag: str = Field(default="preference", max_length=40)


class SanityCheckRequest(BaseModel):
    slots: Optional[List[str]] = None


# ==================== AUTH, PAIRING & REMOTE DEVICES ENDPOINTS ====================
@app.get("/api/v1/session-context")
async def api_session_context(request: Request) -> Response:
    ctx = getattr(request.state, "device_ctx", None) or inspect_client_device(request)
    seal_id = getattr(request.state, "gate_seal_id", None)
    signed_seal = getattr(request.state, "signed_gate_seal", None)
    if not seal_id or not signed_seal:
        seal_id, signed_seal = _extract_or_issue_gate_seal(request)

    gate = get_security_gate_status(seal_id, ctx.get("client_ip") or None)
    if not ctx.get("authenticated") and not ctx["is_host"]:
        effective_ip = ctx.get("client_ip") or ""
        ua = request.headers.get("user-agent", "")
        has_valid_seal = bool(_verify_signed_gate_seal(request.cookies.get(GATE_SEAL_COOKIE_NAME, "").strip()))
        has_known_cookie = _household_cookie(request.cookies.get(COOKIE_NAME, ""), ua)
        is_native_app = sentinel._is_pixelbro_app(ua)
        # Cold unauthenticated direct probes (never loaded the gate page, no known cookie, not a native client)
        # get the same zero-info bare 401 as every other protected route so attackers cannot fingerprint or poll it.
        if not (has_valid_seal or has_known_cookie or is_native_app):
            request.state.preauth_blocked = True
            return Response(status_code=401, content=b"", headers=_preauth_headers())
        if pair_rate_counters.incr(f"sctx:ip:{effective_ip}", _AUTH_KEY_WINDOW_SEC) > _AUTH_SESSION_CTX_LIMIT_PER_IP:
            sentinel.auth_failure(effective_ip, "session_probe")
            return Response(status_code=429, content=b"", headers=_preauth_headers({"Retry-After": "10"}))
        return JSONResponse({
            "authenticated": False,
            "security_gate": public_gate_status(gate),
        })

    safe_ctx = _public_ctx(ctx)
    safe_ctx.pop("flagged_device", None)
    safe_ctx["server_boot_id"] = SERVER_BOOT_ID
    from . import cluster

    safe_ctx["server_role"] = cluster.ROLE  # "brain" when PixelBro runs on a server with the devices as its tools
    safe_ctx["security_gate"] = gate if (ctx["is_host"] or ctx.get("can_access_admin")) else public_gate_status(gate)

    # Include the live 8-character verification code if this request is on the Host MacBook Pro OR a permitted device!
    if ctx["is_host"] or ctx.get("can_show_code"):
        safe_ctx["host_verification"] = code_manager.get_current_code_info()
    return JSONResponse(safe_ctx)


def _device_cookie(resp: Response, token: str, request: Request) -> None:
    resp.set_cookie(
        key=COOKIE_NAME, value=token, max_age=COOKIE_MAX_AGE, path="/",
        httponly=True, samesite="strict", secure=request.url.scheme == "https",
    )


# One pairing attempt at a time: the lockout check, the code check and recording a failure must be a
# single step, or a burst of parallel requests could all slip past the "is locked?" check.
_PAIR_LOCK = asyncio.Lock()

# Deliberately vague & brand-free: unpaired visitors learn nothing about attempt counts, tiers or lockout lengths.
_PAIR_MSG_WRONG = "Invalid verification code."
_PAIR_MSG_LOCKED = "Verification is temporarily unavailable. Try again later."


@app.post("/api/v1/auth/pair")
async def api_pair_remote_device(request: Request, req: PairDeviceRequest) -> Response:
    """
    Validates the 8-character Host Verification Code submitted by a remote device.
    Failed attempts escalate a server-side lockout on the guessing client's address and browser (see
    GATE_COOLDOWN_TIERS_SEC), plus a brief shared backstop against guessing from many addresses. Details are only visible to the Host / admin devices.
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
        sentinel.pair_failure(effective_ip)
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
                content={"detail": "Secure device key required."},
            )
        pubkey = req.public_key

    async with _PAIR_LOCK:
        if get_security_gate_status(seal_id, effective_ip or None)["is_locked"]:
            sentinel.pair_failure(effective_ip)
            gate = record_security_gate_failure(seal_id, effective_ip, ua)
            await ws_hub.broadcast_to_admins("security_gate_updated", gate)
            return JSONResponse(status_code=429, content={"detail": _PAIR_MSG_LOCKED, "security_gate": {"is_locked": True}})

        # Either the rotating code or one of the Host's one-time guest codes
        provisional_name = re.sub(r"[\x00-\x1f\x7f<>]", "", (req.device_name or "")).strip()[:80] or _guess_friendly_device_name(ua, effective_ip)
        # 3. Check the code. A match is invalidated on the spot (scrypt runs off the event loop).
        rotating_ok = await asyncio.to_thread(code_manager.verify_and_consume, req.code)
        guest_code_id = None if rotating_ok else await asyncio.to_thread(consume_guest_code, req.code, provisional_name)
        if not rotating_ok and guest_code_id is None:
            sentinel.pair_failure(effective_ip)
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
        sentinel.household_changed()  # the new device's address is the household's from now on
        if guest_code_id is not None:
            set_guest_code_device(guest_code_id, created.get("device_id", ""))
        reset_gate = reset_security_gate_state(
            seal_id, reason=f"Device '{friendly_name}' ({effective_ip}) paired successfully.", client_ip=effective_ip or None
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
_KEY_NONCES: Dict[str, tuple] = {}  # nonce -> (device_id, client_ip, expires_at)
_NONCE_TTL_SEC = 60
_MAX_PENDING_NONCES = 2000
_MAX_NONCES_PER_IP = 3


def _prune_nonces(client_ip: str = "") -> None:
    now = time.time()
    for n in [n for n, entry in _KEY_NONCES.items() if entry[2] < now]:
        _KEY_NONCES.pop(n, None)
    if client_ip:
        ip_nonces = [n for n, entry in _KEY_NONCES.items() if entry[1] == client_ip]
        while len(ip_nonces) >= _MAX_NONCES_PER_IP:
            _KEY_NONCES.pop(ip_nonces.pop(0), None)
    while len(_KEY_NONCES) > _MAX_PENDING_NONCES:
        _KEY_NONCES.pop(next(iter(_KEY_NONCES)))


def _require_secure_transport(request: Request) -> None:
    peer = (request.client.host if request.client else "") or ""
    if request.url.scheme != "https" and peer not in _LOOPBACK_PEERS:
        raise HTTPException(status_code=400, detail="HTTPS required.")


@app.post("/api/v1/auth/challenge")
async def api_key_challenge(request: Request, req: ChallengeRequest) -> Dict[str, Any]:
    """One-time nonce for a key login. Always returns a random nonce (no device_id oracle), but ONLY stores it
    in memory when device_id belongs to an active key-bound device — preventing cache-eviction DoS."""
    _require_secure_transport(request)
    ctx = getattr(request.state, "device_ctx", None) or {}
    effective_ip = ctx.get("client_ip") or ""
    if (
        pair_rate_counters.incr(f"challenge:ip:{effective_ip}", _AUTH_KEY_WINDOW_SEC) > _AUTH_CHALLENGE_LIMIT_PER_IP
        or pair_rate_counters.incr("challenge:global", _AUTH_KEY_WINDOW_SEC) > _AUTH_CHALLENGE_LIMIT_GLOBAL
    ):
        sentinel.auth_failure(effective_ip, "challenge_flood")
        raise HTTPException(status_code=429, detail="Too many requests.")
    nonce = secrets.token_urlsafe(32)
    # Only allocate nonce storage for real active key-bound devices so unauthenticated attackers cannot
    # evict legitimate paired devices' pending challenges.
    if get_device_pubkey(req.device_id):
        _prune_nonces(effective_ip)
        _KEY_NONCES[nonce] = (req.device_id, effective_ip, time.time() + _NONCE_TTL_SEC)
    else:
        sentinel.auth_failure(effective_ip, "bogus_challenge")
    return {"nonce": nonce}


@app.post("/api/v1/auth/key-login")
async def api_key_login(request: Request, req: KeyLoginRequest) -> Response:
    _require_secure_transport(request)
    ctx = getattr(request.state, "device_ctx", None) or {}
    effective_ip = ctx.get("client_ip") or ""
    if pair_rate_counters.incr(f"keylogin:ip:{effective_ip}", _AUTH_KEY_WINDOW_SEC) > _AUTH_KEY_LOGIN_LIMIT_PER_IP:
        sentinel.auth_failure(effective_ip, "key_login")
        return JSONResponse(status_code=429, content={"detail": "Too many requests."})
    entry = _KEY_NONCES.pop(req.nonce, None)
    fail = JSONResponse(status_code=401, content={"detail": "Authentication failed."})
    if not entry or entry[0] != req.device_id or entry[1] != effective_ip or entry[2] < time.time():
        sentinel.auth_failure(effective_ip, "key_login")
        return fail
    pub_b64 = get_device_pubkey(req.device_id)
    spki = tls.parse_device_public_key(pub_b64) if pub_b64 else None
    try:
        sig = base64.b64decode(req.signature, validate=True)
    except Exception:
        sig = b""
    ok = bool(spki) and await asyncio.to_thread(tls.verify_device_signature, spki, req.nonce.encode(), sig)
    if not ok:
        sentinel.auth_failure(effective_ip, "key_login")
        add_security_audit_log(
            event_type="DEVICE_KEY_LOGIN_FAILED",
            client_ip=effective_ip,
            user_agent=request.headers.get("user-agent", ""),
            detail=f"Signed login for device id '{req.device_id[:40]}' failed verification.",
        )
        return fail
    token = issue_device_session(req.device_id)
    if not token:
        sentinel.auth_failure(effective_ip, "key_login")
        return fail
    sentinel.household_changed()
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


_HOST_ACTION_LOG: Dict[str, List[float]] = {}


def _require_host_action_rate_limit(action: str, limit: int, window_sec: float = 60.0) -> None:
    """Rate-limits high-privilege Host endpoints (pairing code reads, profile reassignment, DB deletion, restarts)."""
    now = time.time()
    cutoff = now - window_sec
    hist = [t for t in _HOST_ACTION_LOG.get(action, []) if t > cutoff]
    if len(hist) >= limit:
        _HOST_ACTION_LOG[action] = hist
        raise HTTPException(status_code=429, detail=f"Too many '{action}' requests. Please wait a moment.")
    hist.append(now)
    _HOST_ACTION_LOG[action] = hist


@app.get("/api/v1/host/verification-code")
async def api_host_get_verification_code(request: Request) -> Dict[str, Any]:
    require_show_code_or_host(request)
    _require_host_action_rate_limit("verification_code_read", limit=30, window_sec=60.0)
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
    ctx = require_show_code_or_host(request)
    _require_host_action_rate_limit("verification_code_rotate", limit=10, window_sec=60.0)
    add_security_audit_log(
        event_type="PAIRING_CODE_ROTATED",
        client_ip=ctx.get("client_ip", ""),
        user_agent=request.headers.get("user-agent", ""),
        detail=f"{ctx.get('device_name') or 'Host'} manually rotated the pairing code.",
    )
    return code_manager.rotate_now()


@app.get("/api/v1/devices")
async def api_list_remote_devices(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    return {"devices": list_remote_devices(), "profiles": list_user_profiles()}


class DeviceSelfRenameRequest(BaseModel):
    device_name: str = Field(..., min_length=1, max_length=80)


@app.patch("/api/v1/devices/me")
async def api_rename_own_device(request: Request, req: DeviceSelfRenameRequest) -> Dict[str, Any]:
    """A paired device renames itself (permissions and profile stay as the Host set them)."""
    ctx = require_authenticated_device(request)
    if ctx.get("is_physical_host") or not ctx.get("device_id"):
        raise HTTPException(status_code=400, detail="The host Mac's name isn't set here.")
    name = re.sub(r"\s+", " ", req.device_name).strip()[:80]
    if not name:
        raise HTTPException(status_code=422, detail="Give the device a name.")
    updated = update_remote_device_permissions(device_id=ctx["device_id"], device_name=name)
    if not updated:
        raise HTTPException(status_code=404, detail="Device not found")
    await ws_hub.broadcast_to_host("devices_updated", {"event": "renamed", "devices": list_remote_devices()})
    return {"ok": True, "device_name": updated["device_name"]}


@app.patch("/api/v1/devices/{device_id}")
async def api_update_remote_device(
    request: Request, device_id: str, req: DevicePermissionUpdateRequest
) -> Dict[str, Any]:
    # Only the physical Host MacBook Pro can grant/revoke Admin Settings or Verification Code visibility for remote devices
    host_ctx = require_strict_host_device(request)
    _require_host_action_rate_limit("device_update", limit=20, window_sec=60.0)
    if req.allow_op is not None and not host_ctx.get("is_physical_host"):
        raise HTTPException(status_code=403, detail="Only the host Mac itself can grant or remove OP mode.")
    if req.profile_id is not None and req.profile_id.strip():
        if not host_ctx.get("is_physical_host"):
            raise HTTPException(status_code=403, detail="Only the host Mac itself can reassign a device to another user's profile.")
        if not get_user_profile(req.profile_id.strip()):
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
    # What this device may see just changed (hidden chats, full dossiers): resend the filtered lists
    await ws_hub.broadcast_profiles({"profiles": list_user_profiles()})
    await ws_hub.broadcast_chats_updated()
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
    body = req.model_dump()
    before = get_user_profile(profile_id) or {}
    new_name = (body.get("display_name") or "").strip()
    if new_name and new_name != before.get("display_name") and (body.get("honorific") or "").strip() in ("", before.get("honorific") or ""):
        # Renamed in settings: PixelBro calls them by the new name (unless they also chose a different form of address)
        body["honorific"] = new_name
    # A text field sent empty was cleared by the person: really empty it (the database keeps the old value for an
    # empty string otherwise, which is what background writers rely on)
    clear = [f for f in ("role_relation", "humor_and_tone", "bio_summary", "public_summary")
             if body.get(f) is not None and not str(body[f]).strip()]
    updated = update_user_profile(profile_id=profile_id, clear_fields=clear, **body)
    if not updated:
        raise HTTPException(status_code=404, detail="User profile not found")
    # Hand edits (clearing included) are pinned so the server's dossier keeper never rewrites them; "Hand back to
    # the server" (POST /profiles/{id}/unpin) lets it keep them up to date again (database.PINNABLE_FIELDS)
    from .database import PINNABLE_FIELDS, set_dossier_pins

    pin = []
    for f in PINNABLE_FIELDS:
        if body.get(f) is None:
            continue
        if f == "learned_traits":
            new, old = list(updated.get(f) or []), list(before.get(f) or [])
        else:
            new, old = (updated.get(f) or "").strip(), (before.get(f) or "").strip()
        if new != old:
            pin.append(f)  # changed or cleared: stays exactly so (empty included) until handed back to the server
    if pin:
        set_dossier_pins(profile_id, pin, [])
    await ws_hub.broadcast_profiles({"profiles": list_user_profiles(), "updated_profile": updated})
    return {"ok": True, "profile": updated, "profiles": profiles_for_viewer(ctx)}


@app.get("/api/v1/profiles/{profile_id}/pins")
async def api_profile_pins(request: Request, profile_id: str) -> Dict[str, Any]:
    """Which dossier fields were written by hand (the server's dossier keeper leaves those alone)."""
    ctx = require_authenticated_device(request)
    if not (ctx["is_host"] or profile_id == ctx.get("profile_id")):
        raise HTTPException(status_code=403, detail="You can only see your own profile's details.")
    from .database import dossier_pins

    return {"ok": True, "pinned": sorted(dossier_pins(profile_id))}


@app.post("/api/v1/profiles/{profile_id}/unpin")
async def api_profile_unpin(request: Request, profile_id: str) -> Dict[str, Any]:
    """Hands every hand-written dossier field back to the server's dossier keeper, which updates them again from
    the person's chats (starting with their next conversation)."""
    ctx = require_authenticated_device(request)
    if not (ctx["is_host"] or profile_id == ctx.get("profile_id")):
        raise HTTPException(status_code=403, detail="You can only change your own profile.")
    from .database import PINNABLE_FIELDS, set_dossier_pins

    set_dossier_pins(profile_id, [], list(PINNABLE_FIELDS))
    return {"ok": True, "pinned": []}


# ==================== FACTS: what PixelBro knows about a person (backend/facts.py) ====================
class FactRequest(BaseModel):
    fact: Optional[str] = Field(default=None, max_length=facts.FACT_MAX_CHARS)
    category: Optional[str] = Field(default=None, max_length=24)
    scope: Optional[str] = Field(default=None, max_length=10)  # shared | private


def _facts_owner_or_403(ctx: Dict[str, Any], profile_id: str, edit: bool) -> None:
    """Reading and changing: the Host or the person (the same rule as the full dossier)."""
    ok = _sees_full_profile(profile_id, ctx)
    if not ok:
        raise HTTPException(status_code=403, detail="Only the Host or the person themself can do this.")
    if not get_user_profile(profile_id):
        raise HTTPException(status_code=404, detail="User profile not found")


@app.get("/api/v1/profiles/{profile_id}/facts")
async def api_profile_facts(request: Request, profile_id: str) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    _facts_owner_or_403(ctx, profile_id, edit=False)
    return {"ok": True, "facts": [facts.public(f) for f in facts.list_for(profile_id)],
            "categories": [{"id": c, "label": l} for c, l in facts.CATEGORIES]}


@app.post("/api/v1/profiles/{profile_id}/facts")
async def api_add_profile_fact(request: Request, profile_id: str, req: FactRequest) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    _facts_owner_or_403(ctx, profile_id, edit=True)
    if not (req.fact or "").strip():
        raise HTTPException(status_code=400, detail="Write the fact first.")
    row = facts.add(profile_id, req.fact or "", req.category or None, "hand", "shared" if req.scope == "shared" else "private")
    if not row:
        raise HTTPException(status_code=400, detail="That's too short to save.")
    await ws_hub.broadcast_facts(profile_id)
    return {"ok": True, "fact": facts.public(row), "created": row.get("created", True)}


@app.patch("/api/v1/profiles/{profile_id}/facts/{fact_id}")
async def api_update_profile_fact(request: Request, profile_id: str, fact_id: int, req: FactRequest) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    _facts_owner_or_403(ctx, profile_id, edit=True)
    cur = facts.get(fact_id)
    if not cur or cur["profile_id"] != profile_id:
        raise HTTPException(status_code=404, detail="That fact isn't saved any more.")
    row = facts.update(fact_id, fact=req.fact, category=req.category, scope=req.scope, pinned=True)
    if not row:
        raise HTTPException(status_code=400, detail="That's too short to save.")
    await ws_hub.broadcast_facts(profile_id)
    return {"ok": True, "fact": facts.public(row)}


@app.delete("/api/v1/profiles/{profile_id}/facts/{fact_id}")
async def api_delete_profile_fact(request: Request, profile_id: str, fact_id: int) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    _facts_owner_or_403(ctx, profile_id, edit=True)
    cur = facts.get(fact_id)
    if not cur or cur["profile_id"] != profile_id:
        raise HTTPException(status_code=404, detail="That fact isn't saved any more.")
    facts.delete(fact_id)
    await ws_hub.broadcast_facts(profile_id)
    return {"ok": True}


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
    from . import dossier_keeper

    if dossier_keeper.enabled():
        # Retired: the server keeps dossiers up to date from every chat by itself. Older apps still call this.
        prof = get_user_profile(profile_id)
        if not prof:
            raise HTTPException(status_code=404, detail="User profile not found")
        dossier_keeper.nudge(profile_id, "")
        return {"ok": True, "profile": profile_for_viewer(prof, ctx), "profiles": profiles_for_viewer(ctx), "live": True}
    analyzed = await orchestrator.analyze_and_rebuild_profile_from_history(profile_id)
    if not analyzed:
        raise HTTPException(status_code=404, detail="User profile not found")
    await ws_hub.broadcast_profiles({"profiles": list_user_profiles(), "updated_profile": analyzed})
    return {"ok": True, "profile": analyzed, "profiles": profiles_for_viewer(ctx)}


class ProfileMergeRequest(BaseModel):
    target_profile_id: str = Field(..., max_length=64)
    source_profile_ids: List[str] = Field(default_factory=list, max_length=20)
    device_ids: List[str] = Field(default_factory=list, max_length=50)


@app.post("/api/v1/profiles/merge")
async def api_merge_profiles(request: Request, req: ProfileMergeRequest) -> Dict[str, Any]:
    """Host controls: puts the chosen devices on one profile and folds the other profiles (chats, pictures,
    ratings...) into it, so one person with several devices is one user to PixelBro."""
    ctx = require_strict_host_device(request)
    target = req.target_profile_id.strip()
    if not get_user_profile(target):
        raise HTTPException(status_code=400, detail="Unknown target profile.")
    sources = [p.strip()[:64] for p in req.source_profile_ids if p.strip() and p.strip() != target]
    if any(p in ("usr-host", GUEST_PROFILE_ID) for p in sources):
        raise HTTPException(status_code=400, detail="The Host and Guest profiles can't be merged away.")
    # Every device that ends up on the target: the chosen ones and any still signed in to a merged profile
    moved = {d[:64] for d in req.device_ids} | {d["device_id"] for d in list_remote_devices() if d.get("profile_id") in sources}
    for dev_id in req.device_ids:
        update_remote_device_permissions(device_id=dev_id[:64], profile_id=target)
    merged = merge_user_profiles(target, sources)
    for src in sources:
        facts.move_all(src, target)
    add_security_audit_log(
        event_type="PROFILES_MERGED",
        client_ip=ctx.get("client_ip", ""),
        user_agent=request.headers.get("user-agent", ""),
        detail=f"Merged {len(sources)} profile(s) and {len(req.device_ids)} device(s) into {target}.",
    )
    await ws_hub.broadcast_profiles({"profiles": list_user_profiles(), "updated_profile": merged})
    await ws_hub.broadcast_to_host("devices_updated", {"event": "merge", "devices": list_remote_devices()})
    await _tell_devices_profile_changed(moved)
    await ws_hub.broadcast_chats_updated()
    return {"ok": True, "profile": merged, "devices": list_remote_devices(), "profiles": list_user_profiles()}


async def _tell_devices_profile_changed(device_ids: Any) -> None:
    """Each device that now belongs to another person reloads who it is (its app would otherwise keep showing a
    profile that a merge just removed)."""
    for dev in list_remote_devices():
        if dev["device_id"] not in device_ids:
            continue
        pid = dev.get("profile_id") or GUEST_PROFILE_ID
        await ws_hub.broadcast_device_event("device_permissions_changed", {"device_id": dev["device_id"], "profile_id": pid},
                                            dev["device_id"], {"device_id": dev["device_id"], "profile_id": pid,
                                                               "active_profile": get_user_profile(pid)})


class DeviceSignInRequest(BaseModel):
    profile_id: str = Field(..., max_length=64)
    merge: bool = True


@app.post("/api/v1/devices/{device_id}/sign-in")
async def api_device_sign_in(request: Request, device_id: str, req: DeviceSignInRequest) -> Dict[str, Any]:
    """OP controls: signs a device in as an existing person. With `merge` (the default), what PixelBro had for the
    device's previous profile (chats, pictures, songs, memories, reminders, dossier notes) is folded into that
    person, so one person can use several devices as a single profile. The Host and Guest profiles are never
    merged away, and a profile another device still uses keeps existing (the device just switches)."""
    ctx = require_strict_host_device(request)
    target = req.profile_id.strip()
    if not get_user_profile(target):
        raise HTTPException(status_code=400, detail="Unknown profile.")
    devices = list_remote_devices()
    dev = next((d for d in devices if d["device_id"] == device_id[:64]), None)
    if not dev:
        raise HTTPException(status_code=404, detail="Unknown device.")
    old = dev.get("profile_id") or GUEST_PROFILE_ID
    if old == target:
        return {"ok": True, "merged": False, "profile": get_user_profile(target), "devices": devices}
    shared = any(d["device_id"] != dev["device_id"] and (d.get("profile_id") or GUEST_PROFILE_ID) == old
                 and not d.get("revoked") for d in devices)
    fold = req.merge and old not in ("usr-host", GUEST_PROFILE_ID) and not shared
    update_remote_device_permissions(device_id=dev["device_id"], profile_id=target)
    merged = merge_user_profiles(target, [old]) if fold else get_user_profile(target)
    if fold:
        facts.move_all(old, target)
    add_security_audit_log(
        event_type="DEVICE_SIGNED_IN_AS",
        client_ip=ctx.get("client_ip", ""),
        user_agent=request.headers.get("user-agent", ""),
        detail=f"Device {dev['device_id'][:40]} signed in as {target}" + (f", merged {old} into it." if fold else "."),
    )
    await ws_hub.broadcast_profiles({"profiles": list_user_profiles(), "updated_profile": merged})
    await ws_hub.broadcast_to_host("devices_updated", {"event": "sign_in", "devices": list_remote_devices()})
    await _tell_devices_profile_changed({dev["device_id"]})
    await ws_hub.broadcast_chats_updated()
    return {"ok": True, "merged": fold, "kept_shared_profile": bool(req.merge and shared), "profile": merged,
            "devices": list_remote_devices(), "profiles": list_user_profiles()}


@app.delete("/api/v1/profiles/{profile_id}")
async def api_delete_profile(request: Request, profile_id: str) -> Dict[str, Any]:
    require_strict_host_device(request)
    if profile_id == "usr-host":
        raise HTTPException(status_code=400, detail="Cannot delete the primary Host Creator profile.")
    if profile_id == GUEST_PROFILE_ID:
        raise HTTPException(status_code=400, detail="Cannot delete the built-in Guest profile.")
    delete_user_profile(profile_id)
    facts.delete_all(profile_id)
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


# ==================== HOST > ADVANCED > DATABASE ====================
class RawDeleteRequest(BaseModel):
    kind: str  # "devices" | "profiles"
    ids: List[str]


@app.get("/api/v1/admin/db/{kind}")
async def api_raw_rows(request: Request, kind: str) -> Dict[str, Any]:
    """Every stored device or person row (all columns; token hashes and device keys masked). Host Mac only."""
    require_physical_host(request)
    if kind not in ("devices", "profiles"):
        raise HTTPException(status_code=404, detail="Unknown table.")
    out = raw_table_rows(kind)
    out["protected"] = list(PROTECTED_PROFILE_IDS) if kind == "profiles" else []
    return out


@app.post("/api/v1/admin/db/delete")
async def api_raw_delete(request: Request, req: RawDeleteRequest) -> Dict[str, Any]:
    """Deletes device or person rows from the database outright. Cannot be undone. Host Mac only."""
    ctx = require_physical_host(request)
    _require_host_action_rate_limit("admin_db_delete", limit=10, window_sec=60.0)
    if req.kind not in ("devices", "profiles"):
        raise HTTPException(status_code=400, detail="Unknown table.")
    ids = list(dict.fromkeys(str(i).strip()[:80] for i in req.ids if str(i).strip()))[:500]
    deleted, skipped = [], []
    for rid in ids:
        if req.kind == "devices":
            ok = hard_delete_device(rid)
            if ok:
                await ws_hub.drop_device(rid)  # its live sessions end now, not at their next request
        else:
            ok = hard_delete_profile(rid)
        (deleted if ok else skipped).append(rid)
    if deleted:
        add_security_audit_log(
            event_type="DB_ROWS_DELETED",
            client_ip=ctx.get("client_ip", ""),
            user_agent=request.headers.get("user-agent", ""),
            detail=f"Host deleted {len(deleted)} {req.kind} row(s) from the database: {', '.join(d[:24] for d in deleted)[:900]}",
        )
        if req.kind == "devices":
            await ws_hub.broadcast_device_event("device_revoked", {"device_id": "", "devices": list_remote_devices()}, "", {})
        else:
            await ws_hub.broadcast_profiles({"profiles": list_user_profiles()})
    return {"ok": True, "deleted": deleted, "skipped": skipped}


# ==================== HOST-ONLY SERVER RESTART & SHUTDOWN ====================
POWEROFF_FLAG_FILE = PROJECT_ROOT / ".pixelbro_poweroff"


@app.post("/api/v1/system/restart")
async def api_system_restart(request: Request) -> Dict[str, Any]:
    host_ctx = require_strict_host_device(request)
    _require_host_action_rate_limit("system_restart", limit=5, window_sec=60.0)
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
    _require_host_action_rate_limit("system_shutdown", limit=5, window_sec=60.0)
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

    tasks = tasks_visible_to(active_prof_id, is_host)
    memories = memories_visible_to(active_prof_id, is_host)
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

    owns = is_host or existing.get("owner_profile_id") == active_prof_id
    # If the chat is already locked, only the profile that locked it or the Host computer can unlock/edit it
    if existing.get("is_locked") and not owns:
        raise HTTPException(
            status_code=403,
            detail="Access Denied: Only the profile owner can modify a locked chat.",
        )
    # Locking a shared chat or making it private takes it away from everyone else, and making it private erases its
    # history on the spot: only the person who made it (or the Host) may do that (security audit 2026-11-29: any paired
    # device, one-time guests included, could wipe or take over someone else's shared chat). Renaming stays open.
    lock_change = req.is_locked is not None and bool(req.is_locked) != bool(existing.get("is_locked"))
    private_change = req.is_ephemeral is not None and bool(req.is_ephemeral) != bool(existing.get("is_ephemeral"))
    if (lock_change or private_change) and not owns:
        raise HTTPException(
            status_code=403,
            detail="Only the person who made this chat (or the Host) can lock it or make it private.",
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
async def api_list_messages(request: Request, chat_id: str = "chat-main", around: int = 0) -> List[Dict[str, Any]]:
    ctx = require_authenticated_device(request)
    resolved_chat_id = (chat_id or "").strip() or "chat-main"
    _accessible_thread_or_403(ctx, resolved_chat_id)
    limit = 80
    if around > 0:
        # "Find in chat": load far enough back to include that message (and a few before it)
        conn = get_conn()
        n = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ? AND id >= ?", (resolved_chat_id, around)).fetchone()[0]
        conn.close()
        limit = min(600, max(80, n + 6))
    msgs = list_messages(limit=limit, chat_id=resolved_chat_id)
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
    # Clearing deletes everyone's messages for good: the chat's owner or the Host only, shared chats included
    if not (is_host or thread.get("owner_profile_id") == active_prof_id):
        raise HTTPException(status_code=403, detail="Only the person who made this chat (or the Host) can clear it.")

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
    from .orchestrator import FRONT_APP

    FRONT_APP.set(str((req.screen or {}).get("app_id") or "")[:40] if isinstance(req.screen, dict) else "")
    return await _run_chat_prompt(ctx, prompt, req.route_override, req.chat_id, attachments=attachments,
                                  detach_heavy=req.detach_heavy, screen=_screen_context(ctx, req.screen))


def _screen_context(ctx: Dict[str, Any], screen: Optional[Dict[str, Any]]) -> str:
    """The text the model gets about the asker's screen (Ask AI bubble). For a PixelOS app window the server adds the app's
    name and code itself (only an app this person may see). Capped, and plainly marked as something to look at."""
    if not isinstance(screen, dict):
        return ""
    from . import pixelos

    parts = []
    title = re.sub(r"\s+", " ", str(screen.get("title") or "")).strip()[:120]
    where = re.sub(r"\s+", " ", str(screen.get("where") or "")).strip()[:60]
    if title or where:
        parts.append(f"Screen: {title}" + (f" ({where})" if where else ""))
    text = re.sub(r"[ \t]+", " ", str(screen.get("text") or "")).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)[:5000]
    if text:
        parts.append(f"Visible text:\n{text}")
    app_id = str(screen.get("app_id") or "")[:40]
    if app_id:
        a = pixelos.get(app_id)
        if pixelos.can_view(a, *_viewer(ctx)):
            code = pixelos.source(app_id)
            parts.append(f"The PixelOS app in front: \"{a['name']}\" ({a['filename']}, status {a['status']}). Its code"
                         + (" (start of it)" if len(code) > 7000 else "") + f":\n{code[:7000]}")
    return "\n".join(parts)[:12000]


@app.get("/api/v1/quickchat")
async def api_quickchat(request: Request) -> Dict[str, Any]:
    """The asker's own locked "Quick Chats" channel for the floating Ask AI bubble (made when it doesn't exist any more)."""
    ctx = require_authenticated_device(request)
    pid = ctx.get("profile_id") or GUEST_PROFILE_ID
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key = 'quick_chats'").fetchone()
    conn.close()
    try:
        chats = json.loads(row["value"]) if row else {}
    except ValueError:
        chats = {}
    t = get_chat_thread(chats.get(pid, ""))
    if not (t and not t.get("is_archived") and not t.get("is_ephemeral") and t.get("owner_profile_id") == pid):
        t = create_chat_thread(title="Quick Chats", owner_profile_id=pid, is_locked=True, icon="⚡", is_ephemeral=False)
        chats[pid] = t["chat_id"]
        conn = get_conn()
        # Everyone's own channel is just "Quick Chats" (titles are made unique across the household otherwise: "(2)")
        conn.execute("UPDATE chat_threads SET title = 'Quick Chats' WHERE chat_id = ?", (t["chat_id"],))
        t["title"] = "Quick Chats"
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('quick_chats', ?)", (json.dumps(chats),))
        conn.commit()
        conn.close()
        await ws_hub.broadcast_chats_updated(updated_chat=t)
    return {"chat_id": t["chat_id"], "chat": t}


_VOICE_HEAVY_SPOKEN = {
    "diffusion": "On it. I'm generating that image now and I'll drop it in PixelBro when it's ready.",
    "music": "On it. I'm composing that song now and I'll drop it in PixelBro when it's ready.",
    "video": "On it. I'm rendering that video now and I'll drop it in PixelBro when it's ready.",
    "coding": "On it. I'm working on that code now and I'll post it in PixelBro when it's ready.",
    "reasoning": "On it. I'm thinking through that in the background and I'll post the answer in PixelBro.",
    "studio": "On it. I'm building that in PixelBro Studio now.",
}


async def _resolve_voice_chat_id(ctx: Dict[str, Any], context_ref: Optional[str], source: str) -> str:
    """Resolves `context_ref` for `/api/v1/assistant/turn`:
    - Explicit accessible chat_id (e.g. 'chat-main') -> use it directly.
    - 'voice' or omitted on a voice source -> get or create this profile's dedicated locked 'Voice' channel.
    - Otherwise -> 'chat-main'.
    """
    ref = (context_ref or "").strip()
    active_profile_id, is_host = _viewer(ctx)
    if ref and ref.lower() not in ("voice", "default"):
        thread = get_chat_thread(ref)
        if thread and can_access_chat_thread(thread, active_profile_id, is_host):
            return thread["chat_id"]
        if thread:
            raise HTTPException(status_code=403, detail="Access Denied: This chat is locked to another profile.")
    if ref.lower() == "voice" or (not ref and source in ("lenovo_voice", "legion_vision")):
        pid = active_profile_id or GUEST_PROFILE_ID
        conn = get_conn()
        row = conn.execute("SELECT value FROM settings WHERE key = 'voice_chats'").fetchone()
        conn.close()
        try:
            chats = json.loads(row["value"]) if row else {}
        except ValueError:
            chats = {}
        t = get_chat_thread(chats.get(pid, ""))
        if not (t and not t.get("is_archived") and not t.get("is_ephemeral") and t.get("owner_profile_id") == pid):
            t = create_chat_thread(title="Voice", owner_profile_id=pid, is_locked=True, icon="🎙️", is_ephemeral=False)
            chats[pid] = t["chat_id"]
            conn = get_conn()
            conn.execute("UPDATE chat_threads SET title = 'Voice' WHERE chat_id = ?", (t["chat_id"],))
            t["title"] = "Voice"
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('voice_chats', ?)", (json.dumps(chats),))
            conn.commit()
            conn.close()
            await ws_hub.broadcast_chats_updated(updated_chat=t)
        return t["chat_id"]
    return "chat-main"


@app.post("/api/v1/assistant/warm")
async def api_assistant_warm(request: Request, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Pre-warms the Ollama model and KV prompt cache for this caller's voice thread so the first
    spoken turn responds immediately."""
    ctx = require_authenticated_device(request)
    payload = body if isinstance(body, dict) else {}
    source = str(payload.get("source") or "lenovo_voice").strip().lower()
    context_ref = payload.get("context_ref")
    chat_id = await _resolve_voice_chat_id(ctx, context_ref, source)
    active_profile_id, _is_host = _viewer(ctx)
    orchestrator.prewarm_chat(chat_id, active_profile_id, ctx.get("device_name") or "Lenovo Voice Node")
    return {"ok": True, "chat_id": chat_id}


@app.post("/api/v1/assistant/turn")
async def api_assistant_turn(request: Request, req: AssistantTurnRequest):
    """Unified input endpoint for voice nodes (Lenovo Legion), iOS/Android, and desktop clients.
    Routes through the exact same orchestrator, memory/facts, tasks, and WebSocket hub as `/api/v1/chat`.
    When `stream=True` (default), returns NDJSON events (`started`, `sentence`, `accepted`, `abort`, `done`, `error`)
    so the Lenovo voice node can stream Kokoro TTS sentence-by-sentence while the LLM is still generating.
    """
    from . import reply_policy
    from .orchestrator import FRONT_APP

    ctx = require_authenticated_device(request)
    prompt = (req.text or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Text cannot be empty")
    source = (req.source or "lenovo_voice").strip().lower()
    if source not in ("lenovo_voice", "legion_vision", "ios_app", "desktop"):
        source = "lenovo_voice"
    mode = (req.mode or "voice").strip().lower()
    if mode not in ("voice", "text"):
        mode = "voice"
    is_voice = mode == "voice"

    # Validate any attached live Vision frames (JPEG / PNG / WebP)
    vision_images: List[tuple[str, str]] = []
    for frame in (req.images or [])[:2]:
        raw_b64 = (frame.data or "").strip()
        if raw_b64.startswith("data:") and "," in raw_b64:
            raw_b64 = raw_b64.split(",", 1)[1].strip()
        raw_b64 = re.sub(r"\s+", "", raw_b64)
        if not raw_b64:
            continue
        try:
            decoded = base64.b64decode(raw_b64, validate=True)
        except Exception:
            continue
        if len(decoded) < 16 or len(decoded) > 2_200_000:
            continue
        is_img = (
            decoded.startswith(b"\xff\xd8\xff")
            or decoded.startswith(b"\x89PNG\r\n\x1a\n")
            or (decoded.startswith(b"RIFF") and decoded[8:12] == b"WEBP")
        )
        if not is_img:
            continue
        lbl = re.sub(r"[^a-z0-9_-]", "", (frame.label or "camera").lower())[:24] or "camera"
        vision_images.append((lbl, raw_b64))

    chat_id = await _resolve_voice_chat_id(ctx, req.context_ref, source)
    source_labels = {
        "lenovo_voice": ctx.get("device_name") or "Lenovo Voice Node",
        "legion_vision": ctx.get("device_name") or "Legion Vision Module",
        "ios_app": ctx.get("device_name") or "iOS App",
        "desktop": ctx.get("device_name") or "Desktop",
    }
    source_override = source_labels.get(source, "")
    FRONT_APP.set(str((req.screen or {}).get("app_id") or "")[:40] if isinstance(req.screen, dict) else "")
    screen_ctx = _screen_context(ctx, req.screen)

    def _heavy_spoken(res: Dict[str, Any]) -> str:
        kind = str(res.get("kind") or "")
        base = _VOICE_HEAVY_SPOKEN.get(kind, "On it. I'm working on that in the background and I'll drop it in PixelBro when it's ready.")
        notice = reply_policy.spoken_text(str(res.get("notice") or ""))
        return f"{base} {notice}".strip() if notice else base

    if not req.stream:
        res = await _run_chat_prompt(
            ctx,
            prompt,
            req.route_override,
            chat_id,
            detach_heavy=req.detach_heavy,
            screen=screen_ctx,
            voice_mode=is_voice,
            source_override=source_override,
            vision_images=vision_images,
        )
        if res.get("accepted"):
            spoken = _heavy_spoken(res)
            return {
                "ok": True,
                "accepted": True,
                "chat_id": chat_id,
                "source": source,
                "mode": mode,
                "job_id": res.get("job_id"),
                "kind": res.get("kind"),
                "reply": spoken,
                "spoken": spoken,
            }
        raw_reply = str(res.get("content") or "")
        spoken = reply_policy.spoken_text(raw_reply) if is_voice else raw_reply
        return {
            "ok": True,
            "accepted": False,
            "chat_id": chat_id,
            "source": source,
            "mode": mode,
            "message_id": res.get("id"),
            "target_slot": (res.get("metadata") or {}).get("target_slot", "main"),
            "reply": raw_reply,
            "spoken": spoken,
            "message": res,
        }

    # Streaming NDJSON path for low-latency sentence-by-sentence voice playback
    queue: asyncio.Queue = asyncio.Queue(maxsize=256)
    sent_buf = reply_policy.VoiceSentenceBuffer()
    stream_closed = False

    async def _push(item: Optional[Dict[str, Any]]) -> None:
        if stream_closed and item is not None:
            return
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            # Drop stale backpressure only if consumer stopped draining
            if item is None:
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                with contextlib.suppress(asyncio.QueueFull):
                    queue.put_nowait(None)

    async def on_turn_stream(evt: Dict[str, Any]) -> None:
        if stream_closed:
            return
        kind = evt.get("kind", "delta")
        if kind == "abort":
            sent_buf.reset()
            await _push({"type": "abort"})
            return
        if kind != "delta":
            return
        delta = str(evt.get("text") or "")
        if not delta:
            return
        if is_voice:
            for sentence in sent_buf.push(delta):
                await _push({"type": "sentence", "text": sentence})
        else:
            await _push({"type": "delta", "text": delta})

    async def driver() -> None:
        try:
            await _push({"type": "started", "chat_id": chat_id, "source": source, "mode": mode})
            res = await _run_chat_prompt(
                ctx,
                prompt,
                req.route_override,
                chat_id,
                detach_heavy=req.detach_heavy,
                screen=screen_ctx,
                voice_mode=is_voice,
                extra_stream_cb=on_turn_stream,
                source_override=source_override,
                vision_images=vision_images,
            )
            if res.get("accepted"):
                spoken = _heavy_spoken(res)
                await _push({
                    "type": "accepted",
                    "chat_id": chat_id,
                    "job_id": res.get("job_id"),
                    "kind": res.get("kind"),
                    "spoken": spoken,
                })
                await _push({
                    "type": "done",
                    "chat_id": chat_id,
                    "accepted": True,
                    "reply": spoken,
                    "spoken": spoken,
                })
                return

            raw_reply = str(res.get("content") or "")
            spoken = reply_policy.spoken_text(raw_reply) if is_voice else raw_reply
            if is_voice:
                for tail in sent_buf.flush():
                    await _push({"type": "sentence", "text": tail})
                if not sent_buf.emitted_any and spoken:
                    await _push({"type": "sentence", "text": spoken})
            await _push({
                "type": "done",
                "chat_id": chat_id,
                "accepted": False,
                "message_id": res.get("id"),
                "target_slot": (res.get("metadata") or {}).get("target_slot", "main"),
                "reply": raw_reply,
                "spoken": spoken,
            })
        except HTTPException as exc:
            await _push({"type": "error", "status": exc.status_code, "detail": str(exc.detail)})
        except Exception as exc:
            await _push({"type": "error", "detail": str(exc)[:300]})
        finally:
            await _push(None)

    _spawn(driver())

    async def ndjson_stream():
        nonlocal stream_closed
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield (json.dumps(item, ensure_ascii=False) + "\n").encode("utf-8")
        finally:
            stream_closed = True

    return StreamingResponse(ndjson_stream(), media_type="application/x-ndjson")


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
    """Everyone sees every running job and its progress; the title and chat only if they can open that chat, or it's
    their own job (2026-11-30: PixelOS builds and changes belong to no chat, so even their owner saw no title)."""
    out = []
    me = ctx.get("profile_id") or ""
    for job in job_tracker.snapshot():
        visible = _can_open_chat(job.get("chat_id") or "", ctx) or (bool(me) and job.get("profile_id") == me)
        if not visible:
            # The live draft is for everyone (except from private chats); the title and chat link stay private
            shareable = _draft_shareable(job)
            job = {**job, "title": "", "chat_id": ""}
            if not shareable:
                job["preview_url"] = ""
        out.append(job)
    return out


def replying_for_viewer(ctx: Dict[str, Any]) -> List[str]:
    """Chats this viewer can open where PixelBro is writing a reply right now."""
    return [c for c in orchestrator.replying_chats() if _can_open_chat(c, ctx)]


async def _publish_jobs() -> None:
    await ws_hub._send_filtered("jobs_updated", lambda ctx: {"jobs": jobs_for_viewer(ctx), "replying": replying_for_viewer(ctx)})


async def _run_chat_prompt(
    ctx: Dict[str, Any],
    prompt: str,
    route_override: str,
    chat_id: str,
    capture: Optional[Dict[str, Any]] = None,
    attachments: Optional[List[Dict[str, Any]]] = None,
    detach_heavy: bool = False,
    screen: str = "",
    voice_mode: bool = False,
    extra_stream_cb: Optional[Callable[[Dict[str, Any]], Any]] = None,
    source_override: str = "",
    vision_images: Optional[List[tuple[str, str]]] = None,
) -> Dict[str, Any]:
    """
    Runs one prompt through the orchestrator with live broadcasts (shared by send and edit-and-resend).
    `detach_heavy`: return {"accepted": ...} as soon as the prompt becomes a background job (the reply is pushed later).
    `attachments`: library files the person attached (already checked as theirs to see).
    If `capture` is given, the stored user message is placed in `capture["user_message"]`.
    """
    source_label = source_override or ctx.get("device_name") or ("Host MacBook Pro" if ctx["is_host"] else f"Remote ({ctx['client_ip']})")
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
        await ws_hub.broadcast_for_chat("swap_step", {**step_entry, "chat_id": resolved_chat_id}, latest_thread)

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
        if extra_stream_cb is not None:
            try:
                res = extra_stream_cb(evt)
                if hasattr(res, "__await__"):
                    await res
            except Exception:
                pass

    accepted: asyncio.Future = asyncio.get_running_loop().create_future()

    def on_accepted(info: Dict[str, Any]) -> None:
        if not accepted.done():
            accepted.set_result(info)

    async def run_and_publish() -> Dict[str, Any]:
        from .orchestrator import SCREEN_CONTEXT, VISION_IMAGES, VOICE_MODE

        SCREEN_CONTEXT.set(screen)  # this task's own context only (the Ask AI bubble's view of the screen)
        VOICE_MODE.set(bool(voice_mode))  # this task's own context only (concise spoken-friendly replies)
        VISION_IMAGES.set(tuple(vision_images or ()))  # live camera/screen snapshots for this single turn only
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
        acts = response_msg.get("metadata", {}).get("life_actions") or []
        if any(str(a.get("type", "")).startswith("task_") for a in acts):
            await ws_hub.broadcast_tasks()
        if any(str(a.get("type", "")).startswith("fact_") for a in acts):
            await ws_hub.broadcast_facts(ctx.get("profile_id") or GUEST_PROFILE_ID)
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
    base = os.path.abspath(str(GENERATED_DIR))
    img_path = os.path.normpath(os.path.join(base, image_id))
    if not img_path.startswith(base + os.sep):
        raise HTTPException(status_code=400, detail="Invalid image ID.")
    try:
        Path(img_path).unlink(missing_ok=True)
    except OSError as exc:
        print(f"[main] Could not delete image file {image_id!r}: {exc}", flush=True)
        raise HTTPException(status_code=500, detail="Could not delete image file.")
    touched_chats = delete_gallery_image_record(image_id)
    await ws_hub.broadcast("gallery_updated", {"deleted_image_id": image_id, "chat_ids": touched_chats})
    return {"ok": True, "deleted_image_id": image_id}


_FIND_TABLES = {"image": ("images", "image_id"), "music": ("tracks", "track_id"), "video": ("videos", "video_id")}


def _find_request_message(kind: str, item_id: str) -> Optional[Dict[str, Any]]:
    """The chat message a picture, song or video was asked for in: {chat_id, message_id, result_id}. New results
    remember it (request_message_id); for older ones, the person's message before the result that best shares the
    item's words (else the one just before it)."""
    table, key = _FIND_TABLES[kind]
    conn = get_conn()
    try:
        row = conn.execute(f"SELECT * FROM {table} WHERE {key} = ?", (item_id,)).fetchone()
        if not row or not row["chat_id"]:
            return None
        item = dict(row)
        chat_id = item["chat_id"]
        res = conn.execute("SELECT id, metadata, created_at FROM messages WHERE chat_id = ? AND role = 'assistant' "
                           "AND instr(metadata, ?) > 0 ORDER BY id LIMIT 1", (chat_id, item_id)).fetchone()
        result_id = int(res["id"]) if res else 0
        if res:
            try:
                req = int(json.loads(res["metadata"] or "{}").get("request_message_id") or 0)
            except (TypeError, ValueError):
                req = 0
            if req:
                return {"chat_id": chat_id, "message_id": req, "result_id": result_id}
            before = conn.execute("SELECT id, content FROM messages WHERE chat_id = ? AND role = 'user' AND id < ? "
                                  "ORDER BY id DESC LIMIT 25", (chat_id, result_id)).fetchall()
        else:
            before = conn.execute("SELECT id, content FROM messages WHERE chat_id = ? AND role = 'user' AND created_at <= ? "
                                  "ORDER BY id DESC LIMIT 25", (chat_id, float(item.get("created_at") or 0) + 5)).fetchall()
    finally:
        conn.close()
    if not before:
        return {"chat_id": chat_id, "message_id": result_id, "result_id": result_id} if result_id else None
    words = " ".join(str(item.get(c) or "") for c in ("prompt", "caption", "title", "lyrics"))[:4000].lower()
    item_words = {w for w in re.findall(r"[a-z]{4,}", words)}

    def score(m: Any) -> float:
        mw = {w for w in re.findall(r"[a-z]{4,}", (m["content"] or "").lower())}
        return len(mw & item_words) / (1 + len(mw) ** 0.5) if mw else 0.0

    best = max(before[:12], key=score)
    pick = best if score(best) > 0.3 else before[0]
    return {"chat_id": chat_id, "message_id": int(pick["id"]), "result_id": result_id}


@app.get("/api/v1/gallery/find_in_chat")
async def api_find_in_chat(request: Request, kind: str, item_id: str) -> Dict[str, Any]:
    """Where in which chat a gallery picture, song or video was asked for."""
    ctx = require_authenticated_device(request)
    if kind not in _FIND_TABLES:
        raise HTTPException(status_code=400, detail="Unknown kind")
    found = _find_request_message(kind, item_id[:200])
    if not found or not _can_open_chat(found["chat_id"], ctx):
        raise HTTPException(status_code=404, detail="Couldn't find the chat this was made in")
    return found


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
    base = os.path.abspath(str(GENERATED_AUDIO_DIR))
    track_path = os.path.normpath(os.path.join(base, track_id))
    if not track_path.startswith(base + os.sep):
        raise HTTPException(status_code=400, detail="Invalid track ID.")
    try:
        Path(track_path).unlink(missing_ok=True)
    except OSError as exc:
        print(f"[main] Could not delete song file {track_id!r}: {exc}", flush=True)
        raise HTTPException(status_code=500, detail="Could not delete song file.")
    touched = delete_track_record(track_id)
    await ws_hub.broadcast("music_updated", {"deleted_track_id": track_id, "chat_ids": touched})
    return {"ok": True, "deleted_track_id": track_id}


@app.get("/api/v1/jobs")
async def api_list_jobs(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    return {"jobs": jobs_for_viewer(ctx), "replying": replying_for_viewer(ctx)}


@app.get("/api/v1/jobs/estimates")
async def api_job_estimates(request: Request) -> Dict[str, Any]:
    """Host only: what the time-left runner has learned per kind of job and how far off it has been."""
    require_strict_host_device(request)
    from .eta import eta_runner

    return {"kinds": eta_runner.stats()}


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


@app.get("/api/v1/legion/update")
async def api_legion_update_status(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    from . import legion, legion_update

    await legion.status_snapshot(refresh=request.query_params.get("refresh") == "1")
    return legion_update.status()


@app.post("/api/v1/legion/update/key")
async def api_legion_update_key(request: Request) -> Dict[str, Any]:
    """Update keys and their passphrases are made and kept by the server (backend/keyvault.py) since 2026-11-19."""
    require_strict_host_device(request)
    raise HTTPException(status_code=410, detail="Update keys and their passphrases are managed by the server automatically: there's nothing to set.")


@app.get("/api/v1/legion/logs")
async def api_legion_logs(request: Request) -> Dict[str, Any]:
    """The end of the Legion worker's logs (no prompts in them), for diagnosing problems."""
    require_strict_host_device(request)
    from . import legion

    try:
        return await legion.fetch_logs()
    except (legion.LegionError, httpx.HTTPError) as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.post("/api/v1/legion/update/remember")
async def api_legion_update_remember(request: Request) -> Dict[str, Any]:
    """Update keys and their passphrases are made and kept by the server (backend/keyvault.py) since 2026-11-19."""
    require_strict_host_device(request)
    raise HTTPException(status_code=410, detail="Update keys and their passphrases are managed by the server automatically: there's nothing to set.")


@app.delete("/api/v1/legion/update/remember")
async def api_legion_update_forget(request: Request) -> Dict[str, Any]:
    """Update keys and their passphrases are made and kept by the server (backend/keyvault.py) since 2026-11-19."""
    require_strict_host_device(request)
    raise HTTPException(status_code=410, detail="Update keys and their passphrases are managed by the server automatically: there's nothing to set.")


@app.post("/api/v1/legion/update")
async def api_legion_update_push(request: Request) -> Dict[str, Any]:
    """Signs the Mac's worker code with the passphrase-locked key and installs it on the Legion."""
    require_strict_host_device(request)
    from . import legion_update

    body = await request.json()
    ctx = require_strict_host_device(request)
    print(f"[legion-update] update requested from {ctx.get('client_ip')}", flush=True)
    try:
        res = await legion_update.push(str(body.get("passphrase") or ""))
    except legion_update.UpdateError as exc:
        print(f"[legion-update] not sent: {exc}", flush=True)
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        print(f"[legion-update] failed: {type(exc).__name__}: {exc}", flush=True)
        raise
    print(f"[legion-update] installed build {res.get('build')} ({res.get('version')})", flush=True)
    return res


@app.get("/api/v1/hardware")
async def api_hardware(request: Request) -> Dict[str, Any]:
    """Detailed hardware status of the Mac (and the Legion's, from its last health check), for the host or OP mode."""
    require_strict_host_device(request)
    from . import hardware

    snap = await asyncio.to_thread(hardware.snapshot)
    tele = await runtime_manager.get_telemetry()
    snap["chip"] = tele.get("chip")
    snap["metal_wired_limit_gb"] = (tele.get("unified_memory") or {}).get("metal_wired_limit_gb")
    snap["resident_models"] = tele.get("resident_models") or []
    snap["bus_state"] = tele.get("bus_state")
    snap["heavy_task"] = tele.get("heavy_task")
    snap["legion"] = tele.get("legion")
    snap["role"] = tele.get("role")
    snap["devices"] = await _hardware_devices(snap, tele)
    return snap


async def _hardware_devices(local: Dict[str, Any], tele: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Each machine's own hardware, in the order the iPhone's Hardware tabs show them. On the brain the local
    snapshot is the server's; each Mac's comes from its node (refreshed when older than a few seconds)."""
    from . import cluster, legion, network

    out: List[Dict[str, Any]] = []
    if cluster.is_brain():
        sv = tele.get("server") or {}
        out.append({"id": "server", "kind": "server", "name": sv.get("hostname") or "Server", "online": True,
                    "os": sv.get("os", ""), "hardware": {k: v for k, v in local.items() if k not in ("legion", "devices", "resident_models", "chip", "metal_wired_limit_gb")}})
        for m in network.macs():
            stale = time.time() - (cluster._health["at"] if m["id"] == "mac" else (network._extra_health.get(m["id"]) or {}).get("at", 0)) > 2.5
            h = await network.health(m, refresh=stale) or {}
            mt = h.get("telemetry") or {}
            out.append({"id": m["id"], "kind": "mac", "name": m.get("name") or "Mac", "online": bool(h),
                        "error": "" if h else network.error_for(m["id"]), "hardware": h.get("hardware") or {},
                        "chip": mt.get("chip"), "metal_wired_limit_gb": (mt.get("unified_memory") or {}).get("metal_wired_limit_gb"),
                        "resident_models": mt.get("resident_models") or [], "bus_state": mt.get("bus_state"),
                        "busy": h.get("busy") or ""})
    else:
        out.append({"id": "mac", "kind": "mac", "name": "This Mac", "online": True,
                    "hardware": {k: v for k, v in local.items() if k not in ("legion", "devices")},
                    "chip": local.get("chip"), "metal_wired_limit_gb": local.get("metal_wired_limit_gb"),
                    "resident_models": local.get("resident_models") or [], "bus_state": local.get("bus_state"),
                    "busy": local.get("heavy_task") or ""})
    lg = tele.get("legion") or {}
    if lg.get("paired"):
        out.append({"id": "legion", "kind": "worker", **lg})
    for d in tele.get("devices") or []:
        if d.get("kind") == "worker":
            h = network.cached_health(d["id"]) or {}
            out.append({**d, "loaded": {"image": (h.get("image") or {}).get("model", ""), "music": bool((h.get("music") or {}).get("running")),
                                        "ollama": (h.get("ollama") or {}).get("loaded") or []}})
        elif d.get("kind") == "mac" and not cluster.is_brain():
            out.append(d)
    return out


# ---- Signed updates for the iPhone app's web bundle (backend/ios_update.py, Xcode/PixelBro/Shell)
@app.get("/api/v1/ios-app/release")
async def api_ios_app_release(request: Request) -> Dict[str, Any]:
    """The latest signed iPhone app bundle. `have` = the build the phone runs: only newer ones come back whole."""
    require_authenticated_device(request)
    from . import ios_update

    rel = ios_update.release()
    if not rel:
        return {"available": False}
    info = ios_update.release_info()
    try:
        have = int(request.query_params.get("have") or 0)
    except ValueError:
        have = 0
    if have >= info["build"]:
        return {"available": True, "up_to_date": True, "build": info["build"], "version": info["version"]}
    return {"available": True, "up_to_date": False, **info, "manifest": rel["manifest"],
            "signature": rel["signature"], "files": rel["files"]}


# ---- Signed self-updates for the Android app's native part (backend/android_update.py, Android/)
@app.get("/api/v1/android-app/release")
async def api_android_app_release(request: Request) -> Dict[str, Any]:
    """The latest signed Android APK's manifest. `have` = the version code the phone runs."""
    require_authenticated_device(request)
    from . import android_update

    rel = android_update.release()
    if not rel:
        return {"available": False}
    info = android_update.release_info()
    try:
        have = int(request.query_params.get("have") or 0)
    except ValueError:
        have = 0
    if have >= int(info["version_code"]):
        return {"available": True, "up_to_date": True, **info}
    return {"available": True, "up_to_date": False, **info, "manifest": rel["manifest"], "signature": rel["signature"]}


@app.get("/api/v1/android-app/apk/{version_code}")
async def api_android_app_apk(request: Request, version_code: int):
    """The published APK itself (the phone checks it against the signed manifest before installing)."""
    require_authenticated_device(request)
    from . import android_update

    path = android_update.apk_path(version_code)
    if not path:
        raise HTTPException(status_code=404, detail="That version isn't published.")
    return FileResponse(path, media_type="application/vnd.android.package-archive", filename=f"PixelBro-{version_code}.apk",
                        headers={"Cache-Control": "no-store"})


@app.post("/api/v1/app-releases/announce")
async def api_app_releases_announce(request: Request) -> Dict[str, Any]:
    """Tells every connected app about the current releases (after they were published on the Mac and copied here)."""
    require_strict_host_device(request)
    from . import android_update, ios_update

    out: Dict[str, Any] = {}
    info = ios_update.release_info()
    if info:
        await ws_hub.broadcast("ios_app_release", {"build": info["build"], "version": info["version"]})
        out["bundle"] = info["build"]
    ainfo = android_update.release_info()
    if ainfo:
        await ws_hub.broadcast("android_app_release", {"version_code": ainfo["version_code"], "version_name": ainfo["version_name"]})
        out["apk"] = ainfo["version_code"]
    return {"ok": True, **out}


# ---- Update packages: uploaded to and kept on this server, signed here when deployed (backend/app_packages.py)
@app.get("/api/v1/app-packages")
async def api_app_packages(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    from . import app_packages

    return app_packages.state()


@app.post("/api/v1/app-packages")
async def api_app_packages_upload(request: Request, file: UploadFile = File(...), kind: str = Form(...),
                                  version_code: int = Form(0), version_name: str = Form(""), build: int = Form(0),
                                  notes: str = Form("")) -> Dict[str, Any]:
    """Stores an update package (screens zip or Android APK). It reaches phones only once it's deployed."""
    ctx = require_strict_host_device(request)
    from . import app_packages

    data = await file.read(app_packages.MAX_APK_BYTES + 1)
    try:
        rec = await asyncio.to_thread(app_packages.upload, kind, data, ctx.get("device_name") or "the host",
                                      version_code, version_name, build, notes[:500])
    except app_packages.PackageError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    add_security_audit_log(event_type="APP_PACKAGE_UPLOADED", client_ip=ctx.get("client_ip", ""),
                           user_agent=request.headers.get("user-agent", ""),
                           detail=f"{kind} package {rec['id']} ({rec.get('version_name') or rec.get('version', '')}, {rec['size']} bytes) uploaded by '{ctx.get('device_name', 'the host')}'.")
    await ws_hub.broadcast_to_admins("app_packages_updated", {"id": rec["id"]})
    return rec


@app.get("/api/v1/app-packages/{package_id}/file")
async def api_app_packages_file(request: Request, package_id: str):
    """Downloads a release from the archive (the unsigned package as it was uploaded)."""
    require_strict_host_device(request)
    from . import app_packages

    path = app_packages.file_path(package_id)
    rec = app_packages.get(package_id) if path else None
    if not path or not rec:
        raise HTTPException(status_code=404, detail="That release isn't in the archive.")
    name = (f"PixelBro-{rec.get('version_code')}.apk" if rec["kind"] == "android"
            else f"PixelBro-worker-{rec.get('version', 'x')}-{rec['id']}.zip" if rec["kind"] == "legion"
            else f"PixelBro-screens-{rec.get('version', 'x')}-{rec.get('build') or rec.get('build_hint') or rec['id']}.zip")
    return FileResponse(path, filename=name, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


@app.post("/api/v1/app-packages/{package_id}/deploy")
async def api_app_packages_deploy(request: Request, package_id: str) -> Dict[str, Any]:
    """Signs the package on this server and offers it to every phone."""
    ctx = require_strict_host_device(request)
    from . import app_packages

    try:
        res = await app_packages.deploy(package_id, ctx.get("device_name") or "the host")
    except app_packages.PackageError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    rec = res["package"]
    add_security_audit_log(event_type="APP_PACKAGE_DEPLOYED", client_ip=ctx.get("client_ip", ""),
                           user_agent=request.headers.get("user-agent", ""),
                           detail=f"{rec['kind']} package {rec['id']} signed and deployed by '{ctx.get('device_name', 'the host')}'.")
    if rec["kind"] == "screens":
        await ws_hub.broadcast("ios_app_release", {"build": res["build"], "version": res["version"]})
    elif rec["kind"] == "android":
        await ws_hub.broadcast("android_app_release", {"version_code": res["version_code"], "version_name": res["version_name"]})
    await ws_hub.broadcast_to_admins("app_packages_updated", {"id": rec["id"]})
    return res


@app.delete("/api/v1/app-packages/{package_id}")
async def api_app_packages_delete(request: Request, package_id: str) -> Dict[str, Any]:
    require_strict_host_device(request)
    from . import app_packages

    if not app_packages.delete(package_id):
        raise HTTPException(status_code=400, detail="That package is live or doesn't exist.")
    return {"ok": True}


@app.post("/api/v1/ios-app/report")
async def api_ios_app_report(request: Request) -> Dict[str, Any]:
    """A phone says which bundle it runs (or that one failed and it went back)."""
    ctx = require_authenticated_device(request)
    from . import ios_update

    body = await request.json()
    ios_update.note_report(ctx, body if isinstance(body, dict) else {})
    if str((body or {}).get("state")) in ("rolled back", "rejected"):
        add_security_audit_log(
            event_type="IOS_APP_UPDATE_FAILED", client_ip=ctx.get("client_ip", ""),
            user_agent=request.headers.get("user-agent", ""),
            detail=f"'{ctx.get('device_name', '')}' {body.get('state')} iPhone app build {body.get('build')}: {str(body.get('why') or '')[:200]}",
        )
    return {"ok": True}


@app.get("/api/v1/ios-app/update")
async def api_ios_app_update_status(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    from . import android_update, ios_update

    return {**ios_update.status(), "android": android_update.status()}


@app.post("/api/v1/ios-app/update/key")
async def api_ios_app_update_key(request: Request) -> Dict[str, Any]:
    """Update keys and their passphrases are made and kept by the server (backend/keyvault.py) since 2026-11-19."""
    require_strict_host_device(request)
    raise HTTPException(status_code=410, detail="Update keys and their passphrases are managed by the server automatically: there's nothing to set.")


@app.post("/api/v1/ios-app/update/remember")
async def api_ios_app_update_remember(request: Request) -> Dict[str, Any]:
    """Update keys and their passphrases are made and kept by the server (backend/keyvault.py) since 2026-11-19."""
    require_strict_host_device(request)
    raise HTTPException(status_code=410, detail="Update keys and their passphrases are managed by the server automatically: there's nothing to set.")


@app.delete("/api/v1/ios-app/update/remember")
async def api_ios_app_update_forget(request: Request) -> Dict[str, Any]:
    """Update keys and their passphrases are made and kept by the server (backend/keyvault.py) since 2026-11-19."""
    require_strict_host_device(request)
    raise HTTPException(status_code=410, detail="Update keys and their passphrases are managed by the server automatically: there's nothing to set.")


@app.post("/api/v1/ios-app/update")
async def api_ios_app_publish(request: Request) -> Dict[str, Any]:
    """Signs ios_app/web with the passphrase-locked key and offers it to every iPhone."""
    ctx = require_strict_host_device(request)
    from . import ios_update

    body = await request.json()
    try:
        res = await ios_update.publish(str(body.get("passphrase") or ""))
    except ios_update.UpdateError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    add_security_audit_log(event_type="IOS_APP_UPDATE_PUBLISHED", client_ip=ctx.get("client_ip", ""),
                           user_agent=request.headers.get("user-agent", ""),
                           detail=f"iPhone app build {res['build']} ({res['version']}) published by '{ctx.get('device_name', 'the Mac')}'.")
    await ws_hub.broadcast("ios_app_release", {"build": res["build"], "version": res["version"]})
    return res


# ---- The Mac node: when this server is the brain on a VPS, the Mac runs the models (backend/cluster.py)
@app.get("/api/v1/mac-node")
async def api_mac_node(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    from . import cluster

    snap = await cluster.status_snapshot(refresh=request.query_params.get("refresh") == "1")
    snap.pop("token", None)
    return {**snap, "tailnet_ip": await asyncio.to_thread(cluster.tailnet_ip) if cluster.is_brain() else ""}


@app.post("/api/v1/mac-node/pair")
async def api_mac_node_pair(request: Request) -> Dict[str, Any]:
    # Pairing hands the Mac the host-link secret, so only the Host itself (never a device in OP mode) can do it
    require_physical_host(request)
    from . import cluster

    if not cluster.is_brain():
        raise HTTPException(status_code=400, detail="This server runs the models itself (it isn't in brain mode).")
    body = await request.json()
    try:
        snap = await cluster.pair(str(body.get("address") or ""), str(body.get("code") or ""))
    except (cluster.ClusterError, legion_mod_error()) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    add_security_audit_log(event_type="MAC_NODE_PAIRED", client_ip="Host", user_agent=request.headers.get("user-agent", ""),
                           detail=f"Paired the Mac node '{snap.get('name')}' at {snap.get('url')}; it is now the Host's link.")
    return snap


@app.post("/api/v1/mac-node/unpair")
async def api_mac_node_unpair(request: Request) -> Dict[str, Any]:
    require_physical_host(request)
    from . import cluster

    cluster.unpair()
    add_security_audit_log(event_type="MAC_NODE_UNPAIRED", client_ip="Host", user_agent=request.headers.get("user-agent", ""),
                           detail="Unpaired the Mac node and revoked its host link.")
    return await cluster.status_snapshot()


# ---- The Pixel Network: every device PixelBro can use (backend/network.py)
@app.get("/api/v1/network")
async def api_network(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    from . import cluster, network

    return {"role": cluster.ROLE, "devices": await network.snapshot(), "pending_invites": network.pending_tokens(),
            "tailnet_ip": await asyncio.to_thread(cluster.tailnet_ip) if cluster.is_brain() else ""}


def _brain_join_url() -> str:
    from . import cluster

    ts = cluster.tailnet_ip()
    if not ts:
        raise HTTPException(status_code=400, detail="This server isn't on Tailscale, so new devices couldn't reach it.")
    return f"http://{ts}:{SERVER_PORT}"


@app.post("/api/v1/network/invite")
async def api_network_invite(request: Request) -> Dict[str, Any]:
    """A one-time join token (24 h) plus the command that joins a Mac with it."""
    require_physical_host(request)
    from . import network

    body = await request.json()
    kind = str(body.get("kind") or "")
    tok = network.new_join_token(kind, str(body.get("label") or ""))
    url = await asyncio.to_thread(_brain_join_url)
    add_security_audit_log(event_type="NETWORK_INVITE_CREATED", client_ip="Host", user_agent=request.headers.get("user-agent", ""),
                           detail=f"Made a one-time Pixel Network join token ({kind or 'any device'}, 24 h).")
    return {**tok, "brain_url": url,
            "mac_command": f".venv/bin/python -m backend.node_server join --brain {url} --token {tok['token']}"}


@app.post("/api/v1/network/installer")
async def api_network_installer(request: Request) -> Response:
    """An installer with a one-time join token inside (join.json): run it on the device and it joins by itself.
    platform "windows" (zip: double-click "Install PixelBro Worker"), "linux" (tar.gz: ./install_linux.sh) or "mac"
    (tar.gz: the node's code, pinned packages and engine patches; double-click "Install PixelBro Node.command").
    Each installer profiles its machine first and downloads only the models its hardware tier gets (tiers.py)."""
    require_physical_host(request)
    import io
    import tarfile
    import zipfile

    from . import network

    body = await request.json()
    platform = body.get("platform") if body.get("platform") in ("linux", "mac") else "windows"
    label = str(body.get("label") or "")[:40]
    authkey = str(body.get("tailscale_authkey") or "").strip()
    if authkey and not re.fullmatch(r"tskey-[A-Za-z0-9_-]{10,200}", authkey):
        raise HTTPException(status_code=400, detail="That doesn't look like a Tailscale auth key (tskey-...).")
    url = await asyncio.to_thread(_brain_join_url)
    if platform == "mac":
        return await _mac_installer(request, url, label, authkey)
    src = PROJECT_ROOT / "legion_worker"
    if not src.is_dir() or (platform == "linux" and not (src / "install_linux.sh").is_file()):
        raise HTTPException(status_code=500, detail="The worker installer files aren't on this server.")
    tok = network.new_join_token("worker", label)
    join = {"brain_url": url, "token": tok["token"], "name": label}
    if authkey:
        join["tailscale_authkey"] = authkey  # only in this download, never stored on the server

    def wanted(rel: Path) -> bool:
        if "__pycache__" in rel.parts or rel.name.startswith("."):
            return False
        if platform == "linux":  # the Windows scripts aren't needed there (and the other way round)
            return rel.suffix not in (".ps1", ".cmd") and rel.parts[0] != "lib"
        return rel.name != "install_linux.sh"

    def build() -> bytes:
        files = [f for f in sorted(src.rglob("*")) if f.is_file() and wanted(f.relative_to(src))]
        buf = io.BytesIO()
        if platform == "windows":
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for f in files:
                    z.write(f, f"PixelBroWorker/{f.relative_to(src).as_posix()}")
                z.writestr("PixelBroWorker/join.json", json.dumps(join, indent=1))
            return buf.getvalue()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            for f in files:
                info = t.gettarinfo(str(f), f"PixelBroWorker/{f.relative_to(src).as_posix()}")
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                info.mode = 0o755 if f.name.endswith(".sh") else 0o644
                with open(f, "rb") as fh:
                    t.addfile(info, fh)
            data = json.dumps(join, indent=1).encode()
            info = tarfile.TarInfo("PixelBroWorker/join.json")
            info.size, info.mode, info.mtime = len(data), 0o600, int(time.time())
            t.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    data = await asyncio.to_thread(build)
    add_security_audit_log(event_type="NETWORK_INSTALLER_CREATED", client_ip="Host", user_agent=request.headers.get("user-agent", ""),
                           detail=f"Made a {platform.title()} worker installer with a one-time join token{' and a Tailscale key' if authkey else ''}.")
    name, mime = (("PixelBroWorker.zip", "application/zip") if platform == "windows"
                  else ("PixelBroWorker-linux.tar.gz", "application/gzip"))
    return Response(content=data, media_type=mime,
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


async def _mac_installer(request: Request, url: str, label: str, authkey: str) -> Response:
    """The Mac node installer (PixelBroNode-mac.tar.gz): everything a Mac needs except what it downloads itself
    (Python, packages, engines and models, all chosen by its hardware tier), plus a one-time join token."""
    import io
    import tarfile

    from . import network

    inst = PROJECT_ROOT / "deploy" / "mac" / "installer"
    need = [inst / "install_mac.sh", inst / "requirements-node.txt", PROJECT_ROOT / "start_node.sh",
            PROJECT_ROOT / "legion_worker" / "worker" / "pixelbro_worker" / "tiers.py"]
    if not all(p.is_file() for p in need):
        raise HTTPException(status_code=500, detail="The Mac installer files aren't on this server.")
    tok = network.new_join_token("mac", label)
    join = {"brain_url": url, "token": tok["token"], "name": label}
    if authkey:
        join["tailscale_authkey"] = authkey  # only in this download, never stored on the server

    def build() -> bytes:
        buf = io.BytesIO()
        top = "PixelBroNode-installer"

        def add_file(path: Path, arc: str, mode: int = 0o644) -> None:
            info = t.gettarinfo(str(path), f"{top}/{arc}")
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mode = mode
            with open(path, "rb") as fh:
                t.addfile(info, fh)

        def add_bytes(data: bytes, arc: str, mode: int) -> None:
            info = tarfile.TarInfo(f"{top}/{arc}")
            info.size, info.mode, info.mtime = len(data), mode, int(time.time())
            t.addfile(info, io.BytesIO(data))

        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            add_file(inst / "install_mac.sh", "install_mac.sh", 0o755)
            add_file(inst / "Install PixelBro Node.command", "Install PixelBro Node.command", 0o755)
            add_file(PROJECT_ROOT / "start_node.sh", "start_node.sh", 0o755)
            for f in sorted(inst.iterdir()):
                if f.is_file() and not f.name.startswith("."):
                    add_file(f, f"deploy/mac/installer/{f.name}", 0o755 if f.suffix in (".sh", ".command") else 0o644)
            for f in sorted((PROJECT_ROOT / "backend").rglob("*.py")):
                if "__pycache__" not in f.parts:
                    add_file(f, f"backend/{f.relative_to(PROJECT_ROOT / 'backend').as_posix()}")
            wpkg = PROJECT_ROOT / "legion_worker" / "worker" / "pixelbro_worker"
            add_file(wpkg / "tiers.py", "legion_worker/worker/pixelbro_worker/tiers.py")
            add_file(wpkg / "__init__.py", "legion_worker/worker/pixelbro_worker/__init__.py")
            add_bytes(json.dumps(join, indent=1).encode(), "join.json", 0o600)
        return buf.getvalue()

    data = await asyncio.to_thread(build)
    add_security_audit_log(event_type="NETWORK_INSTALLER_CREATED", client_ip="Host", user_agent=request.headers.get("user-agent", ""),
                           detail=f"Made a Mac node installer with a one-time join token{' and a Tailscale key' if authkey else ''}.")
    return Response(content=data, media_type="application/gzip",
                    headers={"Content-Disposition": 'attachment; filename="PixelBroNode-mac.tar.gz"', "Cache-Control": "no-store"})


@app.get("/api/v1/network/install-info")
async def api_network_install_info(request: Request) -> Dict[str, Any]:
    """What a new device gets today, for the Add a device page (Windows PC, Linux PC, Mac)."""
    require_strict_host_device(request)
    from . import cluster, legion_update

    try:
        models = json.loads((PROJECT_ROOT / "legion_worker" / "worker" / "pixelbro_worker" / "models.json").read_text())
    except (OSError, ValueError):
        models = {}
    ts = cluster.tailnet_ip()
    return {"worker_version": legion_update.local_version(), "server_tailscale": ts,
            "join_url": f"http://{ts}:{SERVER_PORT}" if ts else "",
            "worker_models": {"image": models.get("image") or [], "controlnet": bool(models.get("controlnet")),
                              "text": models.get("ollama") or [], "music": ["ACE-Step 1.5 (turbo + SFT, 0.6B planner)"]},
            "worker_jobs": ["Pictures", "Songs", "Coding", "Deep reasoning", "Backup chat"],
            "mac_jobs": ["Chat", "Picture reading", "Pictures", "Songs", "Video"],
            "signed_by": "server", "tiers": _tier_table()}


def _tier_table() -> List[Dict[str, Any]]:
    """The hardware tiers for the Add a device page: what each kind of machine gets (tiers.py)."""
    from . import device_tiers

    t = device_tiers.tiers()
    out = []
    for tid, d in t.TIERS.items():
        jobs = [t.JOB_NAMES[j] for j, c in d["caps"].items() if c.get("ok") and j in t.JOB_NAMES]
        out.append({"id": tid, "kind": d["kind"], "label": d["label"], "summary": d["summary"], "jobs": jobs,
                    "image": d["image"], "music": d["music"], "text": sorted(set(d["text"].values())),
                    "video": bool(d.get("video")),
                    "download_gb": round(t.estimate_gb({**d, "gpu_torch": "cuda" if tid.startswith("nv-") else "cpu"}), 0)})
    return out


@app.post("/api/v1/network/join")
async def api_network_join(request: Request) -> Dict[str, Any]:
    """A device's installer asks to join, over the tailnet, with a one-time token the Host made. The server then pairs
    with it the usual way (the device must prove it knows its own pairing code). Not reachable from the internet:
    only on this server's Tailscale listener (or this machine itself)."""
    from . import legion, network

    local = ((request.scope.get("server") or ("", 0))[0] or "")
    peer = (request.client.host if request.client else "") or ""
    if not (legion.is_tailnet(local) or local in ("127.0.0.1", "::1")):
        raise HTTPException(status_code=404, detail="Not found")
    if pair_rate_counters.incr(f"join:{peer}", 60) > 6:
        raise HTTPException(status_code=429, detail="Too many attempts. Wait a minute.")
    body = await request.json()
    tok = network.take_join_token(str(body.get("token") or ""))
    if not tok:
        add_security_audit_log(event_type="NETWORK_JOIN_REFUSED", client_ip=peer, user_agent=request.headers.get("user-agent", ""),
                               detail="A device tried to join the Pixel Network with an unknown, used or expired token.")
        raise HTTPException(status_code=403, detail="That join token is unknown, used or expired. Make a new installer on the server.")
    kind = str(body.get("kind") or "")
    if tok.get("kind") and tok["kind"] != kind:
        raise HTTPException(status_code=400, detail="That token was made for a different kind of device.")
    address = str(body.get("address") or "")
    if not legion.is_tailnet(address.rsplit(":", 1)[0].strip("[]")):
        raise HTTPException(status_code=400, detail="Join with this device's Tailscale address (100.x.y.z).")
    try:
        res = await network.join(kind, address, str(body.get("code") or ""), str(body.get("name") or tok.get("label") or ""))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:300])
    add_security_audit_log(event_type="NETWORK_DEVICE_JOINED", client_ip=peer, user_agent=request.headers.get("user-agent", ""),
                           detail=f"'{res.get('name')}' ({kind}) joined the Pixel Network at {address}.")
    await ws_hub.broadcast_to_admins("network_updated", {})
    return {"ok": True, **res}


@app.post("/api/v1/network/devices/{node_id}/preferences")
async def api_network_device_prefs(node_id: str, request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    from . import legion, network

    body = await request.json()
    if node_id == "legion":
        legion.update_preferences(body.get("roles") or {}, body.get("models") or {},
                                  body.get("allow_private") if isinstance(body.get("allow_private"), bool) else None)
        return {"ok": True}
    cfg = network.extras().get(node_id)
    if not cfg or cfg.get("kind") != "worker":
        raise HTTPException(status_code=404, detail="No such helper device.")
    cfg = network._normalize_worker(cfg)
    for r, v in (body.get("roles") or {}).items():
        if r in cfg["roles"]:
            cfg["roles"][r] = bool(v)
    for r, m in (body.get("models") or {}).items():
        if r in cfg["models"] and legion._MODEL_RE.fullmatch(str(m or "")):
            cfg["models"][r] = str(m)
    if isinstance(body.get("allow_private"), bool):
        cfg["allow_private"] = body["allow_private"]
    network.save_extra(node_id, cfg)
    return {"ok": True}


@app.delete("/api/v1/network/devices/{node_id}")
async def api_network_device_remove(node_id: str, request: Request) -> Dict[str, Any]:
    require_physical_host(request)
    from . import cluster, legion, network

    if node_id == "legion":
        legion.unpair()
    elif node_id == "mac":
        cluster.unpair()
    elif not network.remove_extra(node_id):
        raise HTTPException(status_code=404, detail="No such device.")
    add_security_audit_log(event_type="NETWORK_DEVICE_REMOVED", client_ip="Host", user_agent=request.headers.get("user-agent", ""),
                           detail=f"Removed device '{node_id}' from the Pixel Network.")
    return {"ok": True, "devices": await network.snapshot()}


def legion_mod_error() -> type:
    from . import legion

    return legion.LegionError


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
        from . import cluster

        if cluster.is_brain():
            await cluster.cancel_video()
        else:
            video_engine.cancel()
    job_tracker.update(job_id, stage="Stopping · stitching the finished shots")
    return {"ok": True}


# ==================== AI-GEN: PIXELBRO'S OWN CREATIONS ====================
@app.get("/api/v1/ai-gen")
async def api_ai_gen_list(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    return {"creations": studio.list_creations(120), "can_delete": bool(ctx.get("is_host") or ctx.get("can_access_admin")),
            "running": studio.is_running()}


@app.get("/api/v1/ai-gen/{cid}")
async def api_ai_gen_get(cid: str, request: Request) -> Dict[str, Any]:
    require_authenticated_device(request)
    c = studio.get_creation(cid[:80])
    if not c:
        raise HTTPException(status_code=404, detail="That creation doesn't exist any more.")
    return {"creation": c}


@app.delete("/api/v1/ai-gen/{cid}")
async def api_ai_gen_delete(cid: str, request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    if not studio.delete_creation(cid[:80]):
        raise HTTPException(status_code=404, detail="That creation doesn't exist any more.")
    await ws_hub.broadcast("ai_creation", {"deleted": cid})
    return {"ok": True}


@app.get("/api/v1/optimizer")
async def api_optimizer_status(request: Request) -> Dict[str, Any]:
    """The background reply optimizer: whether it runs, and what it has learned for each person (host only: the
    notes are drawn from people's chats)."""
    require_strict_host_device(request)
    from . import optimizer, server_llm, dossier_keeper

    return {**optimizer.status(), "server_model": server_llm.status(), "dossiers": dossier_keeper.status()}


@app.post("/api/v1/optimizer")
async def api_optimizer_settings(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    from . import optimizer

    body = await request.json()
    if "enabled" in body:
        optimizer.set_enabled(bool(body["enabled"]))
    if body.get("run_now") and optimizer.enabled():
        asyncio.create_task(optimizer.run_pass())
    if body.get("reset_profile_id"):
        from . import reply_policy

        pol = reply_policy.load()
        pol["profiles"].pop(str(body["reset_profile_id"])[:64], None)
        reply_policy.save(pol)
    from . import server_llm, dossier_keeper

    return {**optimizer.status(), "server_model": server_llm.status(), "dossiers": dossier_keeper.status()}


@app.get("/api/v1/studio")
async def api_studio_status(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    return studio.status()


@app.post("/api/v1/studio/settings")
async def api_studio_settings(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    body = await request.json()
    studio.save_settings({k: body[k] for k in ("enabled", "every_hours", "kinds") if k in body})
    return studio.status()


@app.post("/api/v1/studio/create")
async def api_studio_create(request: Request) -> Dict[str, Any]:
    """'Create something now': a creation in the background (it appears in AI-Gen when done)."""
    ctx = require_admin_or_host(request)
    body = await request.json()
    kind = body.get("kind") if body.get("kind") in studio.KINDS else None
    idea = re.sub(r"\s+", " ", str(body.get("idea") or "")).strip()[:300]
    who = (get_user_profile(ctx.get("profile_id") or "") or {}).get("display_name", "") if ctx.get("profile_id") else "Host"
    if not studio.start(kind=kind, request=idea, trigger="request" if idea else "manual", requested_by=who or "Host"):
        raise HTTPException(status_code=409, detail="PixelBro is already making something. Give him a minute.")
    return studio.status()


@app.post("/api/v1/studio/self")
async def api_studio_self(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    body = await request.json()
    if body.get("reset"):
        studio.reset_self()
    else:
        studio.edit_self(str(body.get("summary") or ""))
    return studio.status()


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
    base = os.path.abspath(str(GENERATED_VIDEO_DIR))
    vid_path = os.path.normpath(os.path.join(base, video_id))
    poster_name = re.sub(r"\.mp4$", ".jpg", video_id)
    poster_path = os.path.normpath(os.path.join(base, poster_name))
    if not vid_path.startswith(base + os.sep) or not poster_path.startswith(base + os.sep):
        raise HTTPException(status_code=400, detail="Invalid video ID.")
    try:
        Path(vid_path).unlink(missing_ok=True)
        Path(poster_path).unlink(missing_ok=True)
    except OSError as exc:
        print(f"[main] Could not delete video file {video_id!r}: {exc}", flush=True)
        raise HTTPException(status_code=500, detail="Could not delete video file.")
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


class PhoneResultRequest(BaseModel):
    ok: bool = True
    text: str = Field(default="", max_length=20000)
    error: str = Field(default="", max_length=300)
    image: str = Field(default="", max_length=16 * 1024 * 1024)  # base64 PNG (image jobs)
    model: str = Field(default="", max_length=80)
    elapsed_sec: float = 0.0


@app.get("/api/v1/phone/jobs/{job_id}/input")
async def api_phone_job_input(job_id: str, request: Request) -> Response:
    """A picture (or other input) for a job the Mac gave this phone; only that phone can fetch it."""
    ctx = require_authenticated_device(request)
    from . import phone

    item = phone.job_input(job_id[:40], ctx.get("device_id") or "")
    if not item or not item["data"]:
        raise HTTPException(status_code=404, detail="No such job.")
    return Response(content=item["data"], media_type=item["type"], headers={"Cache-Control": "no-store"})


@app.post("/api/v1/phone/jobs/{job_id}/result")
async def api_phone_job_result(job_id: str, request: Request, req: PhoneResultRequest) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    from . import phone

    if not phone.deliver(job_id[:40], ctx.get("device_id") or "", req.model_dump()):
        raise HTTPException(status_code=404, detail="That job is no longer waiting.")
    return {"ok": True}


@app.get("/api/v1/phone/workers")
async def api_phone_workers(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    from . import phone

    return {"workers": phone.status()}


@app.post("/api/v1/uploads")
async def api_upload_file(request: Request, file: UploadFile = File(...), chat_id: str = Form(""),
                          device_text: str = Form("")) -> Dict[str, Any]:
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
    if device_text.strip() and f.get("media") == "image":
        # Text the uploading device read off the picture itself (the iPhone app's on-device OCR)
        library.save_device_text(f["file_id"], device_text[:20000])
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
async def api_elevation_overview(request: Request, brief: bool = False) -> Dict[str, Any]:
    require_admin_or_host(request)
    if brief:  # just whether a study session is running (the safe-restart guard): no calls to the Mac
        return {"status": elevation.status()}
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
    from . import cluster, verify

    if cluster.is_brain():  # this server runs no models: check them on the devices instead
        await verify.enqueue("all", req.slots or None)
        return {"ok": True, "queued": True, "results": [], "pixelbro_summary": "Model checks queued on every device."}
    report = await orchestrator.run_all_models_sanity_check(slots=req.slots)
    await ws_hub.broadcast_to_admins("sanity_report", report)
    return report


class VerifyRequest(BaseModel):
    device: str = Field(default="all", max_length=80)
    slots: Optional[List[str]] = Field(default=None, max_length=10)


@app.get("/api/v1/verify")
async def api_verify_state(request: Request) -> Dict[str, Any]:
    """Model checks per device: what each device is checked on, the latest results, what's running."""
    require_admin_or_host(request)
    from . import verify

    return await verify.state()


@app.post("/api/v1/verify")
async def api_verify_run(request: Request, req: VerifyRequest) -> Dict[str, Any]:
    """Queues model checks: every check on one device ("all" = every device), or only some jobs there."""
    require_admin_or_host(request)
    from . import verify

    slots = [s for s in (req.slots or []) if s in verify.LABELS] or None
    await verify.enqueue(req.device, slots)
    return await verify.state()


@app.post("/api/v1/verify/cancel")
async def api_verify_cancel(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    from . import verify

    n = verify.cancel()
    await verify._changed()
    return {"ok": True, "cancelled": n}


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
    from . import cluster

    if cluster.is_brain():
        # The brain's server keeps no models: show what's on the primary Mac's disk instead
        st = await cluster.mac_storage()
        out = st or {"diffusion": [], "music": [], "video": []}
        return {**out, "where": cluster.node_name() if cluster.paired() else "", "reachable": st is not None, "brain": True}
    return await model_store.storage_status()


def _brain_model_guard(kind: str) -> None:
    """On the brain's server only chat models can be fetched or removed (through the Mac's Ollama): image, music
    and video models live on the device that runs them and download there the first time they're used."""
    from . import cluster

    if cluster.is_brain() and kind != "ollama":
        raise HTTPException(status_code=400, detail="Image, music and video models download by themselves on the device "
                            "that runs them the first time they're used, so there's nothing to do here.")


@app.post("/api/v1/models/download")
async def api_models_download(request: Request, req: ModelStoreRequest) -> StreamingResponse:
    """
    Start downloading a chat, image or music model now instead of on first use. The download runs on
    the server; this response just streams its progress, so closing the page doesn't cancel it.
    """
    ctx = require_admin_or_host(request)
    _brain_model_guard(req.kind)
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
    _brain_model_guard(req.kind)
    try:
        host, okw = runtime_manager._ollama()
        result = await model_store.remove(req.kind, req.model_id.strip(), host, okw)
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
    ctx = require_authenticated_device(request)
    return tasks_visible_to(*_viewer(ctx))


@app.post("/api/v1/tasks")
async def api_create_task(request: Request, req: TaskCreateRequest) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    from . import scheduler

    remind = scheduler.parse_when(req.remind_at) if req.remind_at else 0.0
    if req.remind_at and not remind:
        raise HTTPException(status_code=400, detail="That reminder time isn't valid (use YYYY-MM-DD HH:MM, within a year).")
    created = add_task(req.title, req.category, req.priority, req.due_date, created_by=ctx.get("profile_id") or GUEST_PROFILE_ID,
                       visibility="personal" if req.personal else "household")
    if remind:
        scheduler.set_reminder(created["id"], remind, req.repeat, ctx.get("profile_id") or GUEST_PROFILE_ID, "")
        created = next((t for t in list_tasks() if t["id"] == created["id"]), created)
    await ws_hub.broadcast_tasks()
    return created


# ==================== NOTIFICATIONS (backend/notify.py) ====================
@app.get("/api/v1/notify")
async def api_notify_get(request: Request) -> Dict[str, Any]:
    """This person's notification choices, the people they can follow, and (Host) whether Apple push is set up."""
    ctx = require_authenticated_device(request)
    from . import notify

    pid = ctx.get("profile_id") or GUEST_PROFILE_ID
    people = [{"profile_id": p["profile_id"], "display_name": p.get("display_name") or "Someone", "avatar_color": p.get("avatar_color")}
              for p in list_user_profiles() if p["profile_id"] not in (pid, GUEST_PROFILE_ID)]
    out = {"prefs": notify.prefs_for(pid), "people": people, "registered": notify.device_registered(ctx.get("device_id") or ""),
           "apns_ready": notify.apns_config()["configured"]}
    if ctx.get("is_host"):
        out["apns"] = notify.apns_config()
    return out


@app.get("/api/v1/notify/last")
async def api_notify_last(request: Request, chat_id: str = "") -> Dict[str, Any]:
    """The message this person's newest notification in `chat_id` was about (a tapped notification opens it)."""
    ctx = require_authenticated_device(request)
    from . import notify

    return {"message_id": notify.last_message_for(ctx.get("profile_id") or GUEST_PROFILE_ID, chat_id[:120])}


@app.put("/api/v1/notify")
async def api_notify_save(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    from . import notify

    return {"prefs": notify.save_prefs(ctx.get("profile_id") or GUEST_PROFILE_ID, await request.json())}


@app.post("/api/v1/notify/device")
async def api_notify_device(request: Request) -> Dict[str, Any]:
    """The app on this phone registers for notifications (iPhone: its APNs device token; Android: its background link)."""
    ctx = require_authenticated_device(request)
    if not ctx.get("device_id") or ctx.get("is_physical_host"):
        raise HTTPException(status_code=400, detail="Only a paired phone can register for notifications.")
    from . import notify

    body = await request.json()
    notify.register_device(ctx["device_id"], ctx.get("profile_id") or GUEST_PROFILE_ID, str(body.get("platform") or ""),
                           str(body.get("token") or ""), str(body.get("env") or ""))
    return {"ok": True}


@app.delete("/api/v1/notify/device")
async def api_notify_device_off(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    from . import notify

    notify.unregister_device(ctx.get("device_id") or "")
    return {"ok": True}


@app.post("/api/v1/notify/test")
async def api_notify_test(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    from . import notify

    await notify.deliver(ctx.get("profile_id") or GUEST_PROFILE_ID, {"kind": "test", "title": "PixelBro",
                         "body": "Notifications are working on this device.", "chat_id": "", "collapse": "test"})
    return {"ok": True, "apns_ready": notify.apns_config()["configured"]}


@app.post("/api/v1/notify/apns")
async def api_notify_apns(request: Request) -> Dict[str, Any]:
    """Host: the APNs key (.p8 contents, Key ID, Team ID) the server signs iPhone notifications with."""
    ctx = require_strict_host_device(request)
    from . import notify

    body = await request.json()
    try:
        cfg = notify.set_apns_key(str(body.get("p8") or ""), str(body.get("key_id") or "").strip(), str(body.get("team_id") or "").strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    add_security_audit_log(event_type="APNS_KEY_SET", client_ip=ctx.get("client_ip", ""), user_agent=request.headers.get("user-agent", ""),
                           detail=f"APNs key {cfg['key_id']} (team {cfg['team_id']}) set on the server.")
    return cfg


# ==================== SCHEDULE & PROACTIVE CHECK-INS (backend/scheduler.py) ====================
@app.get("/api/v1/schedule")
async def api_schedule(request: Request) -> Dict[str, Any]:
    """What's coming up for this viewer (reminders, PixelBro's morning check-in, research runs), in household time."""
    ctx = require_authenticated_device(request)
    from . import clock, scheduler

    pid = ctx.get("profile_id") or GUEST_PROFILE_ID
    cfg = scheduler.get_cfg()
    return {"items": scheduler.upcoming(pid, bool(ctx.get("is_host"))), "timezone": clock.current(),
            "checkins": {"enabled": cfg["enabled"], "time": cfg["checkin_time"], "quiet_start": cfg["quiet_start"],
                         "quiet_end": cfg["quiet_end"], "mine": pid not in cfg["opted_out"]}}


@app.put("/api/v1/proactive")
async def api_proactive_save(request: Request) -> Dict[str, Any]:
    """Household settings for PixelBro's morning check-ins (Host and admins)."""
    require_admin_or_host(request)
    from . import scheduler

    try:
        cfg = scheduler.save_cfg(await request.json())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"enabled": cfg["enabled"], "time": cfg["checkin_time"], "quiet_start": cfg["quiet_start"], "quiet_end": cfg["quiet_end"]}


@app.put("/api/v1/proactive/me")
async def api_proactive_me(request: Request) -> Dict[str, Any]:
    """Each person decides whether PixelBro checks in with them in the morning."""
    ctx = require_authenticated_device(request)
    from . import scheduler

    body = await request.json()
    pid = ctx.get("profile_id") or GUEST_PROFILE_ID
    cfg = scheduler.set_opt_out(pid, not bool(body.get("checkins", True)))
    return {"mine": pid not in cfg["opted_out"]}


async def _scheduler_publish(kind: str, payload: Dict[str, Any]) -> None:
    """Delivers the scheduler's events: a PixelBro message (only to people who can see that chat), a reminder banner
    (only to that person's devices), the task list."""
    if kind == "chat_message":
        thread = get_chat_thread(payload["chat_id"])
        await ws_hub.broadcast_for_chat("chat_message", payload["message"], thread)
        await ws_hub.broadcast_chats_updated(updated_chat=thread)
    elif kind == "reminder":
        pid = payload.get("profile_id") or ""
        await ws_hub._send_filtered("reminder", lambda ctx: payload if not pid or ctx.get("profile_id") == pid else None)
    elif kind == "tasks_updated":
        await ws_hub.broadcast_tasks()


@app.patch("/api/v1/tasks/{task_id}")
async def api_toggle_task(request: Request, task_id: int) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    task = get_task(task_id)
    # Anyone may tick off a household task; a personal one only its creator (or the Host)
    if not task or not task_visible(task, *_viewer(ctx)):
        raise HTTPException(status_code=404, detail="Task not found")
    updated = toggle_task(task_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Task not found")
    await ws_hub.broadcast_tasks()
    return updated


@app.delete("/api/v1/tasks/{task_id}")
async def api_delete_task(request: Request, task_id: int) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    task = get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    if not task_visible(task, *_viewer(ctx)):
        raise HTTPException(status_code=404, detail="Task not found.")
    if not may_delete_item(task.get("created_by") or "", *_viewer(ctx)):
        raise HTTPException(status_code=403, detail="Only the Host or whoever added this task can delete it.")
    delete_task(task_id)
    await ws_hub.broadcast_tasks()
    return {"ok": True}


@app.get("/api/v1/memories")
async def api_list_memories(request: Request) -> List[Dict[str, Any]]:
    ctx = require_authenticated_device(request)
    return memories_visible_to(*_viewer(ctx))


@app.post("/api/v1/memories")
async def api_create_memory(request: Request, req: MemoryCreateRequest) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    created = add_memory(req.content, req.tag, created_by=ctx.get("profile_id") or GUEST_PROFILE_ID)
    await ws_hub.broadcast_memories()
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
    await ws_hub.broadcast_memories()
    return {"ok": True}


# ==================== PIXELOS APPS (backend/pixelos.py): imported HTML/JS apps, security-scanned ====================
class PixelOSCodeFile(BaseModel):
    filename: str = Field(..., min_length=1, max_length=60)
    content: str = Field(..., max_length=1_000_000)


class PixelOSImportRequest(BaseModel):
    filename: str = Field(..., min_length=1, max_length=120)
    content: str = Field(..., min_length=1, max_length=1_600_000)
    name: str = Field(default="", max_length=60)
    files: List[PixelOSCodeFile] = Field(default_factory=list, max_length=20)   # an HTML app's own .js/.css files


class PixelOSLibraryImportRequest(BaseModel):
    file_id: str = Field(..., min_length=1, max_length=80)
    name: str = Field(default="", max_length=60)


class PixelOSRenameRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)


def _pixelos_app_or_404(ctx: Dict[str, Any], app_id: str) -> Dict[str, Any]:
    from . import pixelos

    app = pixelos.get(app_id[:40])
    if not pixelos.can_view(app, *_viewer(ctx)):
        raise HTTPException(status_code=404, detail="App not found.")
    return app  # type: ignore[return-value]


async def _pixelos_scanned(app: Dict[str, Any]) -> None:
    """An app changed: every device allowed to see it gets it (an installed app is everyone's: it appears on every
    open PixelOS desktop right away); the rest hear nothing."""
    from . import pixelos

    await ws_hub._send_filtered("pixelos_updated", lambda ctx: {"app": app} if pixelos.can_view(app, *_viewer(ctx)) else None)


async def _pixelos_publish(kind: str, payload: Dict[str, Any]) -> None:
    """backend/pixelos.py's outlet: live installs, removals, PixelBro's messages in the "PixelOS apps" chat, pushes."""
    if kind == "app" and payload.get("app"):
        await _pixelos_scanned(payload["app"])
    elif kind == "removed":
        await ws_hub.broadcast("pixelos_removed", {"app_id": payload.get("app_id")})
    elif kind == "chat_message":
        await _scheduler_publish("chat_message", payload)
    elif kind == "notify":
        from . import notify

        await notify.deliver(payload["profile_id"], payload["note"])


def _pixelos_can_remove(ctx: Dict[str, Any]) -> bool:
    """Removing PixelOS apps: the Host, a device in OP mode (is_host) or an admin device only."""
    return bool(ctx.get("is_host") or ctx.get("can_access_admin"))


def _pixelos_managed_or_403(ctx: Dict[str, Any], app_id: str) -> Dict[str, Any]:
    from . import pixelos

    a = _pixelos_app_or_404(ctx, app_id)
    if not pixelos.can_manage(a, *_viewer(ctx)):
        raise HTTPException(status_code=403, detail="Only the person who added this app (or the Host) can do that.")
    return a


async def _pixelos_scan_and_tell(app_id: str) -> None:
    from . import pixelos

    res = await pixelos.scan(app_id)
    if res:
        await _pixelos_scanned(res)


@app.get("/api/v1/pixelos/apps")
async def api_pixelos_list(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    from . import pixelos

    return {"apps": pixelos.list_for(ctx.get("profile_id") or GUEST_PROFILE_ID), "max_bytes": pixelos.MAX_BYTES}


@app.post("/api/v1/pixelos/apps")
async def api_pixelos_import(request: Request, req: PixelOSImportRequest) -> Dict[str, Any]:
    """Imports an HTML or JS app, optionally with its own .js/.css code files (an HTML app split into files). It can't
    run until the security scan (code rules + the server model, over every file) is done."""
    ctx = require_authenticated_device(request)
    from . import appassets, pixelos

    code: Dict[str, str] = {}
    for f in req.files:
        try:
            n = appassets.clean_name(os.path.basename(f.filename))
        except appassets.AssetError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if n.rsplit(".", 1)[-1] not in appassets.CODE_EXT:
            raise HTTPException(status_code=400, detail=f"{n}: only .js and .css files can go with an app")
        code[n] = f.content
    if code and not req.filename.lower().endswith((".html", ".htm")):
        raise HTTPException(status_code=400, detail="Code files go with an HTML app (its <script src> and stylesheet links load them).")
    try:
        app_row = pixelos.add(ctx.get("profile_id") or GUEST_PROFILE_ID, req.filename, req.content, req.name, code_files=code or None)
    except pixelos.PixelOSError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    add_security_audit_log(event_type="PIXELOS_APP_IMPORTED", client_ip=ctx.get("client_ip", ""),
                           user_agent=request.headers.get("user-agent", ""),
                           detail=f"'{ctx.get('device_name') or 'a device'}' imported {app_row['filename']} ({app_row['size_bytes']} bytes, sha256 {app_row['sha256'][:16]})")
    _spawn(_pixelos_scan_and_tell(app_row["app_id"]))
    return {"ok": True, "app": app_row}


@app.post("/api/v1/pixelos/apps/from-library")
async def api_pixelos_from_library(request: Request, req: PixelOSLibraryImportRequest) -> Dict[str, Any]:
    """Puts an HTML/JS file from the person's library (e.g. a game PixelBro wrote in a chat) on the desktop, through
    the same scan as any import."""
    ctx = require_authenticated_device(request)
    from . import pixelos

    f = _visible_file_or_404(ctx, req.file_id)
    path = library.file_path(f)
    if not path.exists():
        raise HTTPException(status_code=404, detail="File not found.")
    if path.stat().st_size > pixelos.MAX_BYTES:
        raise HTTPException(status_code=413, detail="That file is too big to run as an app.")
    text = await asyncio.to_thread(lambda: path.read_bytes().decode("utf-8", errors="replace"))  # the raw file, not its search text
    try:
        app_row = pixelos.add(ctx.get("profile_id") or GUEST_PROFILE_ID, f.get("filename") or "app.html", text or "",
                              req.name, source="library")
    except pixelos.PixelOSError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    _spawn(_pixelos_scan_and_tell(app_row["app_id"]))
    return {"ok": True, "app": app_row}


@app.get("/api/v1/pixelos/apps/{app_id}")
async def api_pixelos_get(request: Request, app_id: str) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    return {"app": _pixelos_app_or_404(ctx, app_id)}


@app.patch("/api/v1/pixelos/apps/{app_id}")
async def api_pixelos_rename(request: Request, app_id: str, req: PixelOSRenameRequest) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    from . import pixelos

    _pixelos_managed_or_403(ctx, app_id)
    renamed = pixelos.rename(app_id, req.name)
    await _pixelos_scanned(renamed)
    return {"ok": True, "app": renamed}


@app.delete("/api/v1/pixelos/apps/{app_id}")
async def api_pixelos_delete(request: Request, app_id: str) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    from . import pixelos

    _pixelos_app_or_404(ctx, app_id)
    if not _pixelos_can_remove(ctx):   # 2026-11-30, the user's spec: anyone imports and builds; only these remove
        raise HTTPException(status_code=403, detail="Only the Host, OP mode or an admin can remove apps.")
    pixelos.delete(app_id)
    await _pixelos_publish("removed", {"app_id": app_id})  # gone from every desktop
    return {"ok": True}


@app.post("/api/v1/pixelos/apps/{app_id}/rescan")
async def api_pixelos_rescan(request: Request, app_id: str) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    from . import pixelos

    a = _pixelos_managed_or_403(ctx, app_id)
    if a["status"] in ("error", "pending"):
        conn = get_conn()
        conn.execute("UPDATE pixelos_apps SET status = 'pending', scan_tries = 0 WHERE app_id = ?", (a["app_id"],))
        conn.commit()
        conn.close()
    _spawn(_pixelos_scan_and_tell(a["app_id"]))
    return {"ok": True, "app": pixelos.get(a["app_id"])}


class PixelOSErrorReport(BaseModel):
    kind: str = Field(default="error", max_length=16)
    message: str = Field(default="", max_length=600)
    line: int = Field(default=0, ge=0, le=10_000_000)
    col: int = Field(default=0, ge=0, le=10_000_000)


@app.post("/api/v1/pixelos/apps/{app_id}/errors")
async def api_pixelos_report_error(request: Request, app_id: str, req: PixelOSErrorReport) -> Dict[str, Any]:
    """A phone running the app reports an error or crash (the page's crash reporter, relayed by its PixelOS window)."""
    ctx = require_authenticated_device(request)
    from . import pixelos

    a = _pixelos_app_or_404(ctx, app_id)
    if pair_rate_counters.incr(f"pxerr:{ctx.get('device_id') or ctx.get('client_ip')}:{a['app_id']}", 60) > 20:
        return {"ok": True, "logged": False}  # a page throwing in a loop: enough for this minute
    res = await pixelos.record_error(a["app_id"], ctx.get("profile_id") or GUEST_PROFILE_ID,
                                     ctx.get("device_name") or "", req.model_dump())
    await _pixelos_scanned(pixelos.get(a["app_id"]))
    return {"ok": True, **(res or {})}


@app.get("/api/v1/pixelos/apps/{app_id}/errors")
async def api_pixelos_errors(request: Request, app_id: str) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    from . import pixelos

    a = _pixelos_managed_or_403(ctx, app_id)
    return {"errors": pixelos.errors(a["app_id"], 100)}


@app.post("/api/v1/pixelos/apps/{app_id}/improve")
async def api_pixelos_improve(request: Request, app_id: str) -> Dict[str, Any]:
    """Fix with PixelBro: the coding model reviews the code and fixes only the sections that need it, in place (no
    copy); the fixed version replaces the app once it passes the checks. Runs in the background: the result comes as a
    chat message."""
    ctx = require_authenticated_device(request)
    from . import appeditor, pixelos

    a = _pixelos_app_or_404(ctx, app_id)
    pid, is_host = _viewer(ctx)
    if a["status"] == "blocked":
        raise HTTPException(status_code=409, detail="Blocked apps aren't fixed: the security check found it unsafe.")
    if appeditor.editing(a["app_id"]) or (a.get("improve") or {}).get("status") == "working":
        raise HTTPException(status_code=409, detail="PixelBro is already working on this app.")
    if a["size_bytes"] > pixelos.LONG_FIX_MAX:
        raise HTTPException(status_code=413, detail="This app is too long for PixelBro to fix.")
    prof = get_user_profile(pid or "") or {}
    _spawn(pixelos.improve(a["app_id"], pid or GUEST_PROFILE_ID, prof.get("display_name") or "", is_host))
    await asyncio.sleep(0)
    return {"ok": True, "app": pixelos.get(a["app_id"]),
            "message": "PixelBro is on it. The fixed version replaces this one once it passes the checks; he'll message you."}


class PixelOSEditRequest(BaseModel):
    request: str = Field(..., min_length=3, max_length=4000)


@app.post("/api/v1/pixelos/apps/{app_id}/edit")
async def api_pixelos_edit(request: Request, app_id: str, req: PixelOSEditRequest) -> Dict[str, Any]:
    """Change with PixelBro (long press on an app): the coding model changes just the parts the request touches
    (backend/appeditor.py). The new version replaces the app only after it passes the checks (the maker's or the Host's
    edit, whoever asks: no copies). Runs in the background: the result comes in the PixelOS apps chat."""
    ctx = require_authenticated_device(request)
    from . import appeditor, pixelos

    a = _pixelos_app_or_404(ctx, app_id)
    pid, is_host = _viewer(ctx)
    if a["status"] == "blocked":
        raise HTTPException(status_code=409, detail="Blocked apps can't be changed: the security check found it unsafe.")
    if appeditor.editing(a["app_id"]):
        raise HTTPException(status_code=409, detail="PixelBro is already changing this app. He'll message you when that's done.")
    if sum(1 for s in appeditor._editing.values() if s.get("profile_id") == pid) >= 2 and not is_host:
        raise HTTPException(status_code=429, detail="PixelBro is already changing two apps for you. Wait for one to finish.")
    if a["size_bytes"] > pixelos.LONG_FIX_MAX:
        raise HTTPException(status_code=413, detail="This app is too long for PixelBro to change.")
    prof = get_user_profile(pid or "") or {}
    _spawn(appeditor.edit(a["app_id"], pid or GUEST_PROFILE_ID, prof.get("display_name") or "", req.request.strip(), is_host))
    await asyncio.sleep(0)   # let the edit start (it marks the app as being changed before its first wait)
    await _pixelos_scanned(pixelos.get(a["app_id"]))  # shows "being changed" on every device that has it
    return {"ok": True, "app": pixelos.get(a["app_id"]),
            "message": "PixelBro is changing it. The new version replaces the old one once it passes the checks; he'll message you."}


class PixelOSRestoreRequest(BaseModel):
    version: str = Field(default="", max_length=40)   # '' = the newest kept version (undo the last change)


@app.get("/api/v1/pixelos/apps/{app_id}/versions")
async def api_pixelos_versions(request: Request, app_id: str) -> Dict[str, Any]:
    """The kept earlier versions of an app (the last three), newest first."""
    ctx = require_authenticated_device(request)
    from . import pixelos

    a = _pixelos_app_or_404(ctx, app_id)
    return {"versions": pixelos.list_versions(a["app_id"]), "kept": pixelos.VERSIONS_KEPT}


async def _pixelos_restore(ctx: Dict[str, Any], app_id: str, version: str) -> Dict[str, Any]:
    from . import appeditor, pixelos

    a = _pixelos_app_or_404(ctx, app_id)   # anyone who can see an app can change it, so they can take a change back
    if appeditor.editing(a["app_id"]):
        raise HTTPException(status_code=409, detail="PixelBro is changing this app right now. Try again once he's done.")
    if not re.fullmatch(r"\d{0,20}", version or ""):
        raise HTTPException(status_code=400, detail="Unknown version.")
    back = pixelos.restore(a["app_id"], version, _viewer(ctx)[0])
    if not back:
        raise HTTPException(status_code=404, detail="There's no such earlier version to go back to.")
    await _pixelos_publish("app", {"app": back})
    return {"ok": True, "app": back}


@app.post("/api/v1/pixelos/apps/{app_id}/undo")
async def api_pixelos_undo(request: Request, app_id: str) -> Dict[str, Any]:
    """Puts back the version before the last change."""
    return await _pixelos_restore(require_authenticated_device(request), app_id, "")


@app.post("/api/v1/pixelos/apps/{app_id}/restore")
async def api_pixelos_restore(request: Request, app_id: str, req: PixelOSRestoreRequest) -> Dict[str, Any]:
    """Goes back to one of the kept earlier versions (the version it replaces is kept, so this can be undone too)."""
    return await _pixelos_restore(require_authenticated_device(request), app_id, req.version)


class PixelOSBuildRequest(BaseModel):
    request: str = Field(..., min_length=10, max_length=4000)
    name: str = Field(default="", max_length=60)


@app.post("/api/v1/pixelos/build")
async def api_pixelos_build(request: Request, req: PixelOSBuildRequest) -> Dict[str, Any]:
    """Build an app: the coding model plans it and writes it a block at a time (no length limit beyond the plan's),
    the coding model verifies the whole thing, flagged parts are repaired, then the normal checks install it for everyone.
    Runs in the background, as long as it takes; the result comes as a message in the person's PixelOS apps chat."""
    ctx = require_authenticated_device(request)
    from . import appbuilder

    pid = ctx.get("profile_id") or GUEST_PROFILE_ID
    if sum(1 for b in appbuilder.running() if b["profile_id"] == pid) >= 2:
        raise HTTPException(status_code=429, detail="PixelBro is already building two apps for you. Wait for one to finish.")
    prof = get_user_profile(pid) or {}
    _spawn(appbuilder.build(pid, prof.get("display_name") or "", req.request.strip(), req.name.strip()))
    return {"ok": True, "message": "PixelBro is building it, part by part. You can leave the app: he'll message you when it's ready."}


@app.get("/api/v1/pixelos/apps/{app_id}/run")
async def api_pixelos_run(request: Request, app_id: str) -> Response:
    """The app's page for its PixelOS window. Only scanned apps that weren't blocked; always no-network and sandboxed
    (the security middleware sets pixelos.HEADER_CSP on this path; the page itself carries pixelos.RUN_CSP)."""
    ctx = require_authenticated_device(request)
    from . import pixelos

    a = _pixelos_app_or_404(ctx, app_id)
    if request.query_params.get("pxos") != "1":
        # 2026-11-30, the user's spec: apps run only on the PixelOS desktop (it asks with ?pxos=1), not from a link
        raise HTTPException(status_code=403, detail="PixelOS apps only run on the PixelOS desktop (Appearance › Mobile experience).")
    if not a["can_run"]:
        raise HTTPException(status_code=409, detail="This app can't be opened: " + (
            "its security scan isn't finished yet." if a["status"] in ("pending", "error") else "the security scan blocked it."))
    from . import appeditor

    if appeditor.editing(a["app_id"]) or (a.get("improve") or {}).get("status") == "working":
        # 2026-11-30, the user's spec: not while PixelBro is changing or fixing it (it opens again when that's done)
        raise HTTPException(status_code=409, detail="PixelBro is changing this app right now; it opens again when that's done.")
    base = f"{request.url.scheme}://{request.headers.get('host', '')}"
    offline = request.query_params.get("offline") == "1"
    return HTMLResponse(await asyncio.to_thread(pixelos.page, a, base, _viewer(ctx)[0], offline), headers={"Cache-Control": "no-store"})


_NET_CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, HEAD, POST, OPTIONS",
             "Access-Control-Allow-Headers": "Content-Type", "Access-Control-Max-Age": "600"}


@app.api_route("/api/v1/pixelos/net/{token}", methods=["GET", "HEAD", "POST", "OPTIONS"])
async def api_pixelos_net(request: Request, token: str) -> Response:
    """An app's internet connection through PixelBro's server (backend/pixelnet.py): GET ?u=<address> for pictures,
    scripts, styles, fonts and sounds; POST {"u", "m", "h", "b"} for the app's fetch()/XMLHttpRequest, relayed by its
    PixelOS window. The token from the app's page is the only credential (a sandboxed page has no cookies); every
    connection is checked, logged per app, and blocked when it looks harmful."""
    from . import pixelnet, pixelos

    if request.method == "OPTIONS":
        return Response(status_code=204, headers=_NET_CORS)
    who = pixelnet.check_token(token)
    if not who:
        return JSONResponse(status_code=403, content={"detail": "This app's connection has expired: reopen the app."}, headers=_NET_CORS)
    app_id, profile_id = who
    a = pixelos.get(app_id)
    if not a or a["status"] == "blocked":
        return JSONResponse(status_code=403, content={"detail": "This app can't use the internet."}, headers=_NET_CORS)
    if not pixelnet.allowed_rate(token):
        return JSONResponse(status_code=429, content={"detail": "Too many connections: slow down."}, headers=_NET_CORS)
    headers: Dict[str, str] = {}
    body: Optional[bytes] = None
    if request.method == "POST":
        try:
            env = json.loads(await request.body() or b"{}")
            url, method = str(env.get("u") or ""), str(env.get("m") or "GET").upper()
            headers = {str(k)[:60]: str(v)[:2000] for k, v in list((env.get("h") or {}).items())[:30]} if isinstance(env.get("h"), dict) else {}
            if env.get("b") is not None:
                body = base64.b64decode(str(env["b"]), validate=False)
            elif env.get("s") is not None:
                body = str(env["s"]).encode("utf-8")
        except Exception:
            return JSONResponse(status_code=400, content={"detail": "Bad request."}, headers=_NET_CORS)
    else:
        url, method = request.query_params.get("u", ""), request.method
        try:
            h = json.loads(request.query_params.get("h") or "{}")
            headers = {str(k)[:60]: str(v)[:2000] for k, v in list(h.items())[:30]} if isinstance(h, dict) else {}
        except ValueError:
            headers = {}
        if request.headers.get("accept") and "accept" not in {k.lower() for k in headers}:
            headers["Accept"] = request.headers["accept"]
    url = url[:4000]
    try:
        res = await pixelnet.fetch(a, profile_id, method, url, headers, body)
    except pixelnet.Blocked as exc:
        pixelnet.log(app_id, profile_id, method, url, exc.status, exc.status == 403, exc.reason, 0)
        if exc.status == 403 and not exc.by_user:
            _spawn(pixelnet.tell_blocked(a, url, exc.reason))
        return JSONResponse(status_code=exc.status, content={"detail": exc.reason, "blocked": exc.status == 403}, headers=_NET_CORS)
    except Exception as exc:
        pixelnet.log(app_id, profile_id, method, url, 502, False, str(exc)[:160], 0)
        return JSONResponse(status_code=502, content={"detail": f"Couldn't reach that website ({type(exc).__name__})."}, headers=_NET_CORS)
    pixelnet.log(app_id, profile_id, method, url, res["status"], False, "", len(res["body"]))
    ctype = res["type"]
    out = {**_NET_CORS, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
           # if anyone opens one of these addresses directly, the page can't run anything on PixelBro's own address
           "Content-Security-Policy": "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"}
    if re.search(r"html|xml|svg", ctype, re.I):
        out["Content-Disposition"] = "attachment"
    return Response(content=b"" if request.method == "HEAD" else res["body"], status_code=res["status"], media_type=ctype, headers=out)


def _net_app(token: str):
    from . import pixelnet, pixelos

    who = pixelnet.check_token(token)
    if not who:
        return None, None, JSONResponse(status_code=403, content={"detail": "This app's connection has expired: reopen the app."}, headers=_NET_CORS)
    a = pixelos.get(who[0])
    if not a or a["status"] == "blocked":
        return None, None, JSONResponse(status_code=403, content={"detail": "This app can't use its files."}, headers=_NET_CORS)
    if not pixelnet.allowed_rate(token):
        return None, None, JSONResponse(status_code=429, content={"detail": "Too many requests: slow down."}, headers=_NET_CORS)
    return a, who[1], None


@app.get("/api/v1/pixelos/net/{token}/asset/{name}")
async def api_pixelos_net_asset(request: Request, token: str, name: str) -> Response:
    """A file from the running app's own container (backend/appassets.py), by its page's token."""
    from . import appassets

    a, _pid, err = _net_app(token)
    if err:
        return err
    data = await asyncio.to_thread(appassets.read, a["app_id"], name)
    if data is None:
        return JSONResponse(status_code=404, content={"detail": "No such file in this app."}, headers=_NET_CORS)
    return Response(content=data, media_type=appassets.mime(name), headers={**_NET_CORS, "Cache-Control": "private, max-age=600",
                                                                            "X-Content-Type-Options": "nosniff"})


@app.post("/api/v1/pixelos/net/{token}/db")
async def api_pixelos_net_db(request: Request, token: str) -> Response:
    """PixelOS.db for the running app: {"op": get|set|remove|keys, "key", "value", "shared"} (per person unless shared)."""
    from . import appassets

    a, pid, err = _net_app(token)
    if err:
        return err
    try:
        body = json.loads(await request.body() or b"{}")
        res = await asyncio.to_thread(appassets.db_op, a["app_id"], pid, str(body.get("op") or ""), str(body.get("key") or ""),
                                      body.get("value"), bool(body.get("shared")))
        return JSONResponse(res, headers=_NET_CORS)
    except appassets.AssetError as exc:
        print(f"[pixelos/db] Asset error for app {a.get('app_id', '')}: {exc}", flush=True)
        return JSONResponse(status_code=400, content={"detail": "Invalid app storage request."}, headers=_NET_CORS)
    except ValueError:
        return JSONResponse(status_code=400, content={"detail": "Bad request."}, headers=_NET_CORS)


@app.api_route("/api/v1/pixelos/net/{token}/stream", methods=["GET", "HEAD", "OPTIONS"])
async def api_pixelos_net_stream(request: Request, token: str) -> Response:
    """Sound and video for an app (2026-11-30, the user's spec: radio stations, music and video players): streamed
    through after every check, with byte ranges, no size limit (live stations are capped in time instead), HLS
    playlists rewritten so their segments come through here too."""
    from . import pixelnet

    if request.method == "OPTIONS":
        return Response(status_code=204, headers=_NET_CORS)
    a, pid, err = _net_app(token)
    if err:
        return err
    url = request.query_params.get("u", "")[:4000]
    hdrs = {k: request.headers[k] for k in ("range", "accept") if request.headers.get(k)}
    try:
        client, r, final = await pixelnet.open_stream(a, url, hdrs)
    except pixelnet.Blocked as exc:
        pixelnet.log(a["app_id"], pid, "GET", url, exc.status, exc.status == 403, exc.reason, 0)
        if exc.status == 403 and not exc.by_user:
            _spawn(pixelnet.tell_blocked(a, url, exc.reason))
        return JSONResponse(status_code=exc.status, content={"detail": exc.reason, "blocked": exc.status == 403}, headers=_NET_CORS)
    except Exception as exc:
        pixelnet.log(a["app_id"], pid, "GET", url, 502, False, str(exc)[:160], 0)
        return JSONResponse(status_code=502, content={"detail": f"Couldn't reach that stream ({type(exc).__name__})."}, headers=_NET_CORS)
    ctype = r.headers.get("content-type", "application/octet-stream")
    out = {**_NET_CORS, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if pixelnet.is_playlist(final, ctype):
        try:
            data = bytearray()
            async for chunk in r.aiter_bytes():
                data.extend(chunk)
                if len(data) > 2_000_000:
                    raise pixelnet.Blocked("that playlist is too big", 413)
        except pixelnet.Blocked as exc:
            return JSONResponse(status_code=exc.status, content={"detail": exc.reason}, headers=_NET_CORS)
        finally:
            await r.aclose()
            await client.aclose()
            pixelnet.stream_done(a["app_id"])
        base = pixelos_net_base(token) + "/stream?u="
        text = pixelnet.rewrite_playlist(bytes(data).decode("utf-8", "replace"), final, base)
        pixelnet.log(a["app_id"], pid, "GET", url, r.status_code, False, "", len(data))
        return Response(content=b"" if request.method == "HEAD" else text.encode(), status_code=r.status_code,
                        media_type="application/vnd.apple.mpegurl", headers=out)
    for h in ("content-range", "accept-ranges") + (() if r.headers.get("content-encoding") else ("content-length",)):
        if r.headers.get(h):
            out[h.title()] = r.headers[h]
    pixelnet.log(a["app_id"], pid, "GET", url, r.status_code, False, "", int(r.headers.get("content-length") or 0))
    status = r.status_code if 200 <= r.status_code <= 599 else 502

    async def body():
        started = time.time()
        try:
            if request.method == "HEAD":
                return
            async for chunk in r.aiter_bytes():
                yield chunk
                if time.time() - started > pixelnet.STREAM_MAX_SEC:
                    break
        finally:
            await r.aclose()
            await client.aclose()
            pixelnet.stream_done(a["app_id"])

    return StreamingResponse(body(), status_code=status, media_type=ctype.split(";")[0] or "application/octet-stream", headers=out)


def pixelos_net_base(token: str) -> str:
    from . import pixelos

    return pixelos.NET_PATH + urllib.parse.quote(token, safe="~")


@app.get("/api/v1/pixelos/net/{token}/page")
async def api_pixelos_net_page(request: Request, token: str) -> Response:
    """A web page an app links to, through the app's protected connection, rebuilt without scripts
    (backend/linkreader.py) for its PixelOS web window."""
    from . import linkreader, pixelnet, pixelos

    a, pid, err = _net_app(token)
    if err:
        return err
    url = request.query_params.get("u", "")[:4000]
    base = pixelos_net_base(token)
    own = f"{request.url.scheme}://{request.headers.get('host', '')}"

    def note(title: str, text: str) -> HTMLResponse:
        return HTMLResponse(linkreader.rebuild(f"<title>{html_lib.escape(title)}</title><h2>{html_lib.escape(title)}</h2>"
                                               f"<p>{html_lib.escape(text)}</p>", url or "https://invalid/", base + "/page?u=",
                                               base + "?u=", base + "/stream?u=", pixelos.net_sources(own), a["name"]),
                            headers={"Cache-Control": "no-store"})

    try:
        res = await pixelnet.fetch(a, pid, "GET", url, {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}, None)
    except pixelnet.Blocked as exc:
        pixelnet.log(a["app_id"], pid, "GET", url, exc.status, exc.status == 403, exc.reason, 0)
        if exc.status == 403 and not exc.by_user:
            _spawn(pixelnet.tell_blocked(a, url, exc.reason))
        return note("Blocked", f"PixelBro didn't open this page: {exc.reason}.")
    except Exception as exc:
        pixelnet.log(a["app_id"], pid, "GET", url, 502, False, str(exc)[:160], 0)
        return note("Couldn't open it", f"That website couldn't be reached ({type(exc).__name__}).")
    pixelnet.log(a["app_id"], pid, "GET", url, res["status"], False, "", len(res["body"]))
    ctype = (res["type"] or "").lower()
    final = res.get("url") or url
    q = lambda b, u: b + urllib.parse.quote(u, safe="")  # noqa: E731
    if "html" in ctype or "xml" in ctype and res["body"][:200].lstrip().lower().startswith((b"<!doctype html", b"<html")):
        doc = res["body"].decode(re.search(r"charset=([\w-]+)", ctype).group(1) if re.search(r"charset=([\w-]+)", ctype) else "utf-8", "replace")
    elif ctype.startswith("image/"):
        doc = f'<title>{html_lib.escape(final)}</title><img src="{html_lib.escape(final)}">'
    elif ctype.startswith(("audio/", "video/")):
        tag = "video" if ctype.startswith("video/") else "audio"
        doc = f'<title>{html_lib.escape(final)}</title><{tag} controls src="{html_lib.escape(final)}"></{tag}>'
    elif ctype.startswith("text/") or "json" in ctype:
        doc = f"<title>{html_lib.escape(final)}</title><pre>{html_lib.escape(res['body'][:400_000].decode('utf-8', 'replace'))}</pre>"
    else:
        doc = (f"<title>{html_lib.escape(final)}</title><p>This is a file ({html_lib.escape(ctype or 'unknown type')}), "
               "not a page, so it isn't shown here.</p>")
    return HTMLResponse(linkreader.rebuild(doc, final, base + "/page?u=", base + "?u=", base + "/stream?u=",
                                           pixelos.net_sources(own), a["name"]), status_code=200, headers={"Cache-Control": "no-store"})


class PixelOSInternetRequest(BaseModel):
    on: bool


@app.post("/api/v1/pixelos/apps/{app_id}/internet")
async def api_pixelos_internet(request: Request, app_id: str, req: PixelOSInternetRequest) -> Dict[str, Any]:
    """App details › Allow internet access (anyone who can use the app may switch it; it applies to everyone)."""
    ctx = require_authenticated_device(request)
    from . import pixelos

    a = _pixelos_app_or_404(ctx, app_id)
    updated = pixelos.set_net_allowed(a["app_id"], req.on)
    await _pixelos_scanned(updated)
    return {"ok": True, "app": updated}


class PixelOSFirewallRequest(BaseModel):
    host: str = Field(..., min_length=3, max_length=253)
    block: bool


@app.post("/api/v1/pixelos/apps/{app_id}/firewall")
async def api_pixelos_firewall(request: Request, app_id: str, req: PixelOSFirewallRequest) -> Dict[str, Any]:
    """The app's own firewall: anyone who can use the app may block or unblock a web address for it."""
    ctx = require_authenticated_device(request)
    from . import pixelnet

    a = _pixelos_app_or_404(ctx, app_id)
    pid = _viewer(ctx)[0]
    name = (get_user_profile(pid) or {}).get("display_name") or ""
    try:
        rules = pixelnet.set_firewall(a["app_id"], req.host, req.block, pid, name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "firewall": rules}


# PixelBro's fix library (backend/fixlib.py): proven fixes his coding model learned, shown in the Fix Library app
# on the PixelOS desktop for OP and admins only (2026-11-30, the user's spec)
class PixelOSFixRequest(BaseModel):
    problem: Optional[str] = Field(None, max_length=600)
    fix: Optional[str] = Field(None, max_length=3000)
    code: Optional[str] = Field(None, max_length=6000)
    tags: Optional[str] = Field(None, max_length=200)
    sources: Optional[List[str]] = None
    enabled: Optional[bool] = None


def _fixlib_or_403(ctx: Dict[str, Any]) -> None:
    if not _pixelos_can_remove(ctx):
        raise HTTPException(status_code=403, detail="The fix library is for OP and admins.")


@app.get("/api/v1/pixelos/fixes")
async def api_pixelos_fixes(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    _fixlib_or_403(ctx)
    from . import fixlib

    return {"fixes": fixlib.list_fixes(request.query_params.get("q", "")[:200]), "stats": fixlib.stats()}


@app.post("/api/v1/pixelos/fixes")
async def api_pixelos_fix_add(request: Request, req: PixelOSFixRequest) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    _fixlib_or_403(ctx)
    from . import fixlib

    name = (get_user_profile(_viewer(ctx)[0]) or {}).get("display_name") or "an admin"
    try:
        return {"ok": True, "fix": fixlib.save_fix(req.model_dump(exclude_none=True), by=name, origin="manual")}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.put("/api/v1/pixelos/fixes/{fix_id}")
async def api_pixelos_fix_edit(request: Request, fix_id: str, req: PixelOSFixRequest) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    _fixlib_or_403(ctx)
    from . import fixlib

    name = (get_user_profile(_viewer(ctx)[0]) or {}).get("display_name") or "an admin"
    try:
        return {"ok": True, "fix": fixlib.save_fix(req.model_dump(exclude_none=True), fix_id=fix_id[:40], by=name)}
    except KeyError:
        raise HTTPException(status_code=404, detail="No such fix.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/v1/pixelos/fixes/{fix_id}")
async def api_pixelos_fix_delete(request: Request, fix_id: str) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    _fixlib_or_403(ctx)
    from . import fixlib

    if not fixlib.delete_fix(fix_id[:40]):
        raise HTTPException(status_code=404, detail="No such fix.")
    return {"ok": True}


@app.get("/api/v1/pixelos/apps/{app_id}/files")
async def api_pixelos_files(request: Request, app_id: str) -> Dict[str, Any]:
    """The app's container: its files and how much its database holds."""
    ctx = require_authenticated_device(request)
    from . import appassets

    a = _pixelos_app_or_404(ctx, app_id)
    return {"files": appassets.list_assets(a["app_id"]), "db": appassets.db_usage(a["app_id"])}


@app.get("/api/v1/pixelos/apps/{app_id}/files/{name}")
async def api_pixelos_file(request: Request, app_id: str, name: str) -> Response:
    """One of the app's files, for its details screen."""
    ctx = require_authenticated_device(request)
    from . import appassets

    a = _pixelos_app_or_404(ctx, app_id)
    data = await asyncio.to_thread(appassets.read, a["app_id"], name)
    if data is None:
        raise HTTPException(status_code=404, detail="No such file.")
    return Response(content=data, media_type=appassets.mime(name), headers={"Cache-Control": "private, max-age=300",
                                                                            "X-Content-Type-Options": "nosniff",
                                                                            "Content-Security-Policy": "sandbox; default-src 'none'"})


@app.get("/api/v1/pixelos/apps/{app_id}/icon")
async def api_pixelos_icon(request: Request, app_id: str) -> Response:
    """The app's own icon (2026-12-03: drawn when PixelBro builds an app, or from App details), for the desktop, the
    dock and the Start menu. The URL in the app's row carries ?v=<when it was drawn>, so a new icon is a new address
    (like every /api/ answer it isn't cached: the security headers say no-store)."""
    ctx = require_authenticated_device(request)
    from . import appassets

    a = _pixelos_app_or_404(ctx, app_id)
    data = await asyncio.to_thread(appassets.read, a["app_id"], appassets.APP_ICON)
    if data is None:
        raise HTTPException(status_code=404, detail="This app has no icon yet.")
    return Response(content=data, media_type="image/png", headers={"X-Content-Type-Options": "nosniff"})


async def _pixelos_draw_icon(app_id: str, profile_id: str) -> None:
    from . import pixelos

    try:
        await pixelos.draw_icon(app_id)
    except Exception as exc:
        a = pixelos.get(app_id)
        if a:
            await pixelos.tell(profile_id, f"I couldn't draw an icon for **{a['name']}**: {str(exc)[:200]}", app_id)


@app.post("/api/v1/pixelos/apps/{app_id}/icon")
async def api_pixelos_draw_icon(request: Request, app_id: str) -> Dict[str, Any]:
    """Draws (or redraws) the app's icon with PixelBro's image model, in the background: every device that can see the
    app gets it when it's done. Anyone who can see the app may ask, as with changing or fixing it."""
    ctx = require_authenticated_device(request)
    from . import pixelos

    a = _pixelos_app_or_404(ctx, app_id)
    if a["status"] == "blocked":
        raise HTTPException(status_code=409, detail="Blocked apps don't get icons: the security check found it unsafe.")
    if a.get("drawing_icon"):
        raise HTTPException(status_code=409, detail="PixelBro is already drawing this app's icon.")
    pid, _ = _viewer(ctx)
    _spawn(_pixelos_draw_icon(a["app_id"], pid or GUEST_PROFILE_ID))
    await asyncio.sleep(0)
    return {"ok": True, "app": pixelos.get(a["app_id"])}


# Each person's own PixelOS desktop (2026-11-30, the user's spec): icon positions, folders, background and preferences
# (theme, light/dark, layout mode, where the Ask AI bubble sits) belong to their profile and follow them to every device.
_DESKTOP_MAX = 96_000


def _desktop_table() -> None:
    conn = get_conn()
    conn.execute("CREATE TABLE IF NOT EXISTS pixelos_desktops (profile_id TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at REAL NOT NULL)")
    conn.commit()
    conn.close()


class PixelOSDesktopRequest(BaseModel):
    data: Dict[str, Any]


@app.get("/api/v1/pixelos/desktop")
async def api_pixelos_desktop_get(request: Request) -> Dict[str, Any]:
    """This person's desktop and preferences (null until they've saved one)."""
    ctx = require_authenticated_device(request)
    pid = _viewer(ctx)[0]
    _desktop_table()
    conn = get_conn()
    row = conn.execute("SELECT data, updated_at FROM pixelos_desktops WHERE profile_id = ?", (pid,)).fetchone()
    conn.close()
    return {"data": json.loads(row["data"]) if row else None, "updated_at": row["updated_at"] if row else 0}


@app.put("/api/v1/pixelos/desktop")
async def api_pixelos_desktop_put(request: Request, req: PixelOSDesktopRequest) -> Dict[str, Any]:
    """Saves this person's desktop (last change wins) and hands it to their other devices."""
    ctx = require_authenticated_device(request)
    pid = _viewer(ctx)[0]
    text = json.dumps(req.data, separators=(",", ":"))
    if len(text) > _DESKTOP_MAX:
        raise HTTPException(status_code=413, detail="That desktop is too big to save.")
    _desktop_table()
    conn = get_conn()
    conn.execute("INSERT INTO pixelos_desktops (profile_id, data, updated_at) VALUES (?, ?, ?) "
                 "ON CONFLICT(profile_id) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at", (pid, text, time.time()))
    conn.commit()
    conn.close()
    data = req.data
    await ws_hub._send_filtered("pixelos_desktop", lambda c: {"data": data} if (c.get("profile_id") or GUEST_PROFILE_ID) == pid else None)
    return {"ok": True}


@app.get("/api/v1/pixelos/apps/{app_id}/network")
async def api_pixelos_network(request: Request, app_id: str) -> Dict[str, Any]:
    """The app's recent internet connections and the verdict on each site."""
    ctx = require_authenticated_device(request)
    from . import pixelnet

    a = _pixelos_app_or_404(ctx, app_id)
    return {"hosts": pixelnet.hosts_for(a["app_id"]), "recent": pixelnet.recent(a["app_id"], 40), "can_override": _pixelos_can_remove(ctx),
            "firewall": pixelnet.firewall(a["app_id"]), "net_allowed": a.get("net_allowed", True)}


class PixelOSNetHostRequest(BaseModel):
    host: str = Field(..., min_length=3, max_length=253)
    verdict: str = Field(..., pattern="^(allow|block)$")


@app.post("/api/v1/pixelos/net-hosts")
async def api_pixelos_net_host(request: Request, req: PixelOSNetHostRequest) -> Dict[str, Any]:
    """An admin's own allow/block decision for a website (beats the server model)."""
    ctx = require_authenticated_device(request)
    from . import pixelnet

    if not _pixelos_can_remove(ctx):
        raise HTTPException(status_code=403, detail="Only the Host, OP mode or an admin can allow or block websites.")
    return {"ok": True, "host": pixelnet.set_host(req.host, req.verdict)}


@app.get("/api/v1/pixelos/creations/{cid}/run")
async def api_pixelos_creation_run(request: Request, cid: str) -> Response:
    """One of PixelBro's own games for a PixelOS window: the same page as /static/generated_ai, plus the keyboard relay
    (backend/pixelos.KEY_BRIDGE) and the same sandbox and no-network policy as imported apps."""
    require_authenticated_device(request)
    from . import pixelos

    c = studio.get_creation(cid[:80])
    if not c or c.get("kind") != "game" or not str(c.get("file") or "").endswith(".html"):
        raise HTTPException(status_code=404, detail="That game doesn't exist any more.")
    path = studio.OUT_DIR / Path(str(c["file"])).name
    if not path.exists():
        raise HTTPException(status_code=404, detail="That game doesn't exist any more.")
    text = await asyncio.to_thread(lambda: path.read_text(encoding="utf-8", errors="replace"))
    return HTMLResponse(pixelos.wrap(text, "html", c.get("title") or "Game"), headers={"Cache-Control": "no-store"})


# ==================== SECURITY SENTINEL (backend/sentinel.py, Host only) ====================
class SentinelUpdate(BaseModel):
    enabled: Optional[bool] = None
    unblock: Optional[str] = Field(default=None, max_length=64)
    block_ip: Optional[str] = Field(default=None, max_length=64)
    minutes: Optional[int] = Field(default=None, ge=5, le=10080)
    reason: Optional[str] = Field(default=None, max_length=120)
    allow_add: Optional[str] = Field(default=None, max_length=64)
    allow_remove: Optional[str] = Field(default=None, max_length=64)
    check_now: bool = False


@app.post("/api/v1/chats/{chat_id}/stop_reply")
async def api_stop_reply(chat_id: str, request: Request) -> Dict[str, Any]:
    """Stops the reply PixelBro is writing in this chat (backend/chat_guard.py keeps what was written so far)."""
    ctx = require_authenticated_device(request)
    if not _can_open_chat(chat_id, ctx):
        raise HTTPException(status_code=404, detail="Chat not found")
    who = (ctx.get("profile_name") or ctx.get("device_name") or "someone")
    return {"stopped": chat_guard.stop(chat_id, str(who))}


@app.get("/api/v1/chat_guard")
async def api_chat_guard(request: Request) -> Dict[str, Any]:
    """Replies being written right now, and the ones the brain stopped (and why)."""
    require_admin_or_host(request)
    return chat_guard.status()


@app.get("/api/v1/security/sentinel")
async def api_sentinel_status(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    from . import conn_guard

    return {**sentinel.status(), "connections": conn_guard.status()}


@app.get("/api/v1/security/sentinel/intel")
async def api_sentinel_intel(request: Request, ip: str) -> Dict[str, Any]:
    """Everything the sentinel gathered about one blocked address."""
    require_strict_host_device(request)
    from . import sentinel_intel

    f = sentinel_intel.detail(ip.strip()[:64])
    if not f:
        raise HTTPException(status_code=404, detail="Nothing recorded about that address")
    return f


@app.post("/api/v1/security/sentinel/intel/lookup")
async def api_sentinel_intel_lookup(request: Request, ip: str) -> Dict[str, Any]:
    """Looks a blocked address up again (reverse DNS, network, registry record)."""
    require_strict_host_device(request)
    from . import sentinel_intel

    try:
        f = await sentinel_intel.lookup_now(ip.strip()[:64])
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="The lookup took too long; try again later")
    if not f:
        raise HTTPException(status_code=404, detail="Nothing recorded about that address")
    return f


@app.post("/api/v1/security/sentinel")
async def api_sentinel_update(request: Request, req: SentinelUpdate) -> Dict[str, Any]:
    ctx = require_strict_host_device(request)
    try:
        out = sentinel.update(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if req.check_now:
        await sentinel.triage()
        out = sentinel.status()
    if req.enabled is not None:
        add_security_audit_log(event_type="SENTINEL_" + ("ON" if req.enabled else "OFF"), client_ip=ctx.get("client_ip", ""),
                               user_agent=request.headers.get("user-agent", ""), detail="Security sentinel switched "
                               + ("on" if req.enabled else "off") + " by the Host.")
    return out


@app.get("/api/v1/briefing")
async def api_daily_briefing(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    return await orchestrator.generate_daily_briefing(ctx.get("profile_id") or GUEST_PROFILE_ID)


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    ws_peer = (ws.client.host if ws.client else "") or ""
    ws_ip = _get_true_client_ip(ws_peer, ws.headers)
    ws_ua = ws.headers.get("user-agent", "")
    raw_ws_cookie = ws.cookies.get(COOKIE_NAME, "")
    has_valid_cookie = _household_cookie(raw_ws_cookie, ws_ua) if raw_ws_cookie else False
    if sentinel.blocked(ws_ip, "WS", "/ws", ws_ua):
        if not has_valid_cookie:
            await ws.close(code=1008)
            return
        sentinel.release_for_household(ws_ip)
    inbound = sentinel.inspect_inbound(
        ws_ip, "WS", "/ws", ws_ua, headers=ws.headers, listener="app",
        authenticated=has_valid_cookie, has_cookie=has_valid_cookie,
    )
    if inbound and inbound.get("block"):
        await ws.close(code=1008)
        return
    ws_ctx = _inspect_websocket_device(ws)
    # Only worth the Host's attention when a household browser was used (it carried a known device cookie), like the HTTP
    # check: anyone on the internet could otherwise fill the Host's alerts with refused cross-site handshakes
    if ws_ctx.get("cross_origin") and has_valid_cookie:
        sentinel.note("cross_site", ws_ctx.get("client_ip", ""),
                      f"a web page ({ws.headers.get('origin', '')[:60] or 'another site'}) tried to open a live connection "
                      "to PixelBro; it was refused", "medium")
    if not ws_ctx.get("authenticated"):
        sentinel.observe(
            ws_ctx.get("client_ip") or ws_ip, 403, "WS", "/ws", ws_ua,
            authenticated=False, has_cookie=has_valid_cookie, listener="app",
            headers=ws.headers, preauth_blocked=True,
        )
        add_security_audit_log(
            event_type="CROSS_ORIGIN_WS_BLOCKED" if ws_ctx.get("cross_origin") else "UNAUTHORIZED_WS_BLOCKED",
            client_ip=ws_ctx.get("client_ip", ""),
            user_agent=ws_ua,
            detail=(
                f"Rejected cross-origin WebSocket handshake (Origin '{ws.headers.get('origin', '')[:120]}')."
                if ws_ctx.get("cross_origin")
                else "Rejected unauthenticated WebSocket handshake on /ws."
            ),
        )
        await ws.close(code=1008)
        return

    await ws_hub.connect(ws, ws_ctx)
    # Someone opened the app: have their latest chat's prompt warm before they type (the main model may have been
    # unloaded for a song or a picture since)
    orchestrator.prewarm_on_open(ws_ctx.get("profile_id") or "", ws_ctx.get("device_name") or "Host MacBook Pro (M1 Pro)")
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
                if isinstance(msg, dict) and msg.get("action") == "phone_worker":
                    # The PixelBro iPhone app offering (or withdrawing) help with jobs (backend/phone.py)
                    from . import phone

                    on = phone.register(ws, ws_ctx, msg)
                    await ws.send_text(json.dumps({"type": "phone_worker", "data": {"enabled": on}}))
                    continue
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
        from . import phone

        phone.unregister(ws)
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
    return HTMLResponse(content=with_script_nonce(request, html_content))


def render_security_gate_page(request: Request, ctx: Dict[str, Any], gate_status: Dict[str, Any]) -> HTMLResponse:
    """
    Zero-knowledge, self-contained security code verification page for unverified devices.
    - Loads ZERO external/static files (no fonts, icons, manifests, CSS, or JS from /static/*).
    - Reveals ZERO product branding, architecture hints, client IPs, attempt counts, or lockout tiers.
    - Carries strict anti-indexing & anti-AI-crawler meta tags + X-Robots-Tag header.
    """
    is_locked = bool(gate_status.get("is_locked"))
    locked_attr = "true" if is_locked else "false"
    trust_link_html = (
        ""
        if public_cert.has_certificate()
        else '<a class="trust-link" href="/trust">Certificate setup</a>'
    )

    html_content = f"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover" />
  <meta name="theme-color" content="#0a0c14" />
  <meta name="robots" content="{_ROBOTS_HEADER}" />
  <meta name="googlebot" content="{_ROBOTS_HEADER}" />
  <title>Access Verification</title>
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
      --bg: #0a0c14; --card: #121626; --input: #0c0f1c; --line: rgba(255,255,255,0.08); --line-strong: rgba(255,255,255,0.14);
      --text: #eef0fa; --text-2: #9ea6c8; --muted: #6c7498;
      --accent: #e5484d; --accent-rgb: 229,72,77; --lip: #b83237; --blue: #4a8dff;
      --ok: #34d399; --warn-rgb: 255,201,60; --warn: #ffc93c; --danger-text: #ff9da0;
      --shadow: 0 20px 50px rgba(0,0,0,0.45);
      --font: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif;
      --mono: ui-monospace, "SF Mono", Menlo, monospace;
    }}
    html[data-theme="light"] {{
      --bg: #e7e9ef; --card: #f7f8fb; --input: #ffffff; --line: rgba(20,28,45,0.09); --line-strong: rgba(20,28,45,0.15);
      --text: #161b2e; --text-2: #4b5572; --muted: #76809e;
      --accent: #d9383e; --accent-rgb: 217,56,62; --lip: #ab282d; --blue: #2f6fed;
      --ok: #16a571; --warn-rgb: 245,180,0; --warn: #9a7300; --danger-text: #b83237;
      --shadow: 0 18px 44px rgba(20,28,45,0.12);
    }}
    *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
    html, body {{ background: var(--bg); color: var(--text); font-family: var(--font); -webkit-font-smoothing: antialiased; -webkit-tap-highlight-color: transparent; }}
    body {{ display: flex; flex-direction: column; min-height: 100vh; min-height: 100dvh; overflow-x: hidden; }}
    .wrap {{ position: relative; width: 100%; max-width: 390px; margin: auto; padding: max(24px, env(safe-area-inset-top)) 16px calc(24px + env(safe-area-inset-bottom)); }}
    .card {{
      position: relative; overflow: hidden; padding: 30px 24px 24px; text-align: center;
      background: var(--card); border: 1px solid var(--line-strong); border-radius: 18px; box-shadow: var(--shadow);
    }}
    .emblem {{ width: 52px; height: 52px; margin: 0 auto 14px; border-radius: 14px; display: grid; place-items: center; background: rgba(var(--accent-rgb),.12); color: var(--accent); }}
    .title {{ font-size: 16px; font-weight: 700; letter-spacing: .08em; color: var(--text); }}
    .lead {{ margin: 10px auto 20px; max-width: 280px; font-size: 13.5px; line-height: 1.55; color: var(--text-2); }}
    .field {{ margin-bottom: 14px; text-align: left; }}
    .field label {{ display: block; margin-bottom: 6px; font-size: 12.5px; font-weight: 500; color: var(--text-2); }}
    .input {{
      width: 100%; height: 46px; padding: 0 14px; border: 1px solid var(--line-strong); border-radius: 11px; outline: none;
      background: var(--input); color: var(--text); font: 15.5px var(--font); transition: border-color .15s, box-shadow .15s;
    }}
    .input:focus {{ border-color: var(--blue); box-shadow: 0 0 0 3px rgba(74,141,255,.2); }}
    .code {{ height: 64px; text-align: center; font: 600 24px var(--mono); letter-spacing: .2em; text-indent: .2em; font-variant-numeric: tabular-nums; }}
    .code::placeholder {{ color: var(--line-strong); }}
    .btn {{
      width: 100%; height: 50px; margin-top: 6px; border: 0; border-radius: 11px; cursor: pointer;
      background: var(--accent); color: #fff; font: 600 15px var(--font);
      box-shadow: 0 3px 0 var(--lip); transition: filter .15s, transform .1s;
    }}
    .btn:hover:not(:disabled) {{ filter: brightness(1.08); }}
    .btn:active:not(:disabled) {{ transform: translateY(2px); box-shadow: 0 1px 0 var(--lip); }}
    .btn:disabled {{ opacity: .5; cursor: not-allowed; }}
    .notice {{ display: none; margin-bottom: 14px; padding: 11px 13px; border-radius: 11px; font-size: 13px; line-height: 1.5; text-align: left; }}
    .notice.show {{ display: block; }}
    .notice.error {{ border: 1px solid rgba(var(--accent-rgb),.4); background: rgba(var(--accent-rgb),.07); color: var(--danger-text); }}
    .notice.locked {{ border: 1px solid rgba(var(--warn-rgb),.35); background: rgba(var(--warn-rgb),.07); color: var(--warn); }}
    .notice.ok {{ border: 1px solid rgba(47,209,124,.35); background: rgba(47,209,124,.08); color: var(--ok); }}
    .foot {{ margin-top: 18px; display: flex; align-items: center; justify-content: center; gap: 7px; font-family: var(--mono); font-size: 10px; letter-spacing: .1em; color: var(--muted); }}
    form.is-locked .field, form.is-locked .btn {{ opacity: .5; pointer-events: none; }}
    .trust-link {{ display: inline-block; margin-top: 14px; font-size: 12.5px; color: var(--text-2); text-decoration: underline; text-underline-offset: 3px; }}
    body.signing-in .card form, body.signing-in .lead, body.signing-in .trust-link {{ display: none; }}
  </style>
</head>
<body>
  <main class="wrap">
    <section class="card" aria-labelledby="gate-title">
      <div class="emblem" aria-hidden="true">
        <svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>
      </div>
      <h1 class="title" id="gate-title">ACCESS VERIFICATION</h1>
      <p class="lead">Enter a valid security verification code to authorize this device.</p>

      <div id="gate-notice" class="notice" role="status" aria-live="polite"></div>

      <form id="gate-form" autocomplete="off" novalidate>
        <div class="field">
          <label for="gate-dev-name">Device name</label>
          <input type="text" id="gate-dev-name" class="input" value="" placeholder="Optional device label" maxlength="80" />
        </div>
        <div class="field">
          <label for="gate-code">Verification code</label>
          <input type="text" id="gate-code" class="input code" placeholder="•••• ••••" maxlength="9" inputmode="text" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" pattern="[0-9A-Za-z ]*" required autofocus />
        </div>
        <button type="submit" id="gate-submit-btn" class="btn">Verify device</button>
      </form>

      {trust_link_html}

      <div class="foot">
        <span>RESTRICTED ACCESS</span>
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
      var LOCKED_TEXT = 'Verification is temporarily unavailable. Try again later.';
      var CAN_KEY = window.isSecureContext && window.crypto && crypto.subtle && window.indexedDB;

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
                show('ok', 'Verified. Opening…');
                btn.textContent = 'Verified';
                setTimeout(function () {{ location.replace('/'); }}, 500);
              }};
              if (keyPair && res.data.device && res.data.device.key_bound) {{
                saveKey({{ device_id: res.data.device.device_id, privateKey: keyPair.privateKey, publicKey: keyPair.publicKey }})
                  .then(done, done);
              }} else {{
                done();
              }}
              return;
            }}
            btn.textContent = 'Verify device';
            btn.disabled = false;
            codeEl.value = '';
            if (res.status === 429 || (res.data.security_gate && res.data.security_gate.is_locked)) {{
              setLocked(true);
            }} else {{
              show('error', res.data.detail || 'Invalid verification code.');
              codeEl.focus();
            }}
          }})
          .catch(function () {{
            btn.textContent = 'Verify device';
            btn.disabled = false;
            show('error', 'Unable to reach server. Try again.');
          }});
      }});

      if (CAN_KEY) {{
        loadKey().then(function (rec) {{
          if (!rec || !rec.device_id || !rec.privateKey) {{ setLocked(locked); return; }}
          document.body.classList.add('signing-in');
          show('ok', 'Signing in…');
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
    return HTMLResponse(content=with_script_nonce(request, html_content))


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/robots.txt")
async def robots_txt() -> Response:
    return Response(content=_ROBOTS_TXT.encode("ascii"), media_type="text/plain; charset=utf-8",
                    headers={"Cache-Control": "no-store", "X-Robots-Tag": _ROBOTS_HEADER})


@app.get("/")
async def root_index(request: Request) -> Response:
    ctx = getattr(request.state, "device_ctx", None) or inspect_client_device(request)
    seal_id = getattr(request.state, "gate_seal_id", None)
    if not ctx.get("authenticated"):
        gate_status = get_security_gate_status(seal_id, ctx.get("client_ip") or None)
        return render_security_gate_page(request, ctx, gate_status)
    return index_html_response(request)
