"""
J.A.R.V.I.S. Server — FastAPI + WebSocket API Gateway (M1 Pro Host Brain + Public/LAN Remote Portal).
Features:
- Live WebSocket synchronization across Host Display and all Remote Devices (prompts, model swaps, images, tasks, memories).
- Periodically rotating 6-digit Host Verification Code for pairing remote devices over LAN or Public IP / Port Forwarding.
- Persistent Trusted Remote Devices (`remote_devices` table) with IP-agnostic authentication and rolling Cookie Refresh on every connection.
- Per-Device Admin Settings Permission (`allow_admin`) controlled from the Host MacBook Pro's Settings -> Remote Devices & Permissions.
- Strict Host-Only Server Shutdown (`POST /api/v1/system/shutdown`).
"""

import asyncio
import hmac
import hashlib
import json
import logging
import os
import re
import secrets
import signal
import socket
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .catalog import HARDWARE_SPEC, RECOMMENDED_MODELS
from .database import (
    GUEST_PROFILE_ID,
    add_memory,
    add_security_audit_log,
    add_task,
    archive_chat_thread,
    can_access_chat_thread,
    can_view_gallery_image,
    clear_messages,
    create_chat_thread,
    create_user_profile,
    delete_chat_thread,
    delete_messages_from,
    delete_gallery_image_record,
    delete_memory,
    delete_task,
    delete_user_profile,
    get_chat_thread,
    feedback_stats,
    get_feedback_for_messages,
    get_gallery_image,
    get_latest_user_message,
    get_learned_preferences,
    get_message,
    get_gate_seal_secret,
    get_security_gate_status,
    get_settings,
    get_user_profile,
    init_db,
    is_valid_model_id,
    list_archived_chat_threads,
    list_chat_threads,
    list_feedback,
    list_gallery_images,
    list_memories,
    list_messages,
    list_remote_devices,
    list_sanity_logs,
    list_security_audit_logs,
    list_tasks,
    list_user_profiles,
    peek_device_token,
    purge_ephemeral_images,
    record_security_gate_failure,
    register_remote_device,
    reset_security_gate_state,
    restore_chat_thread,
    revoke_remote_device,
    save_learned_preferences,
    save_settings,
    set_message_feedback,
    sync_gallery_index,
    toggle_task,
    update_chat_thread,
    update_remote_device_permissions,
    update_user_profile,
    verify_and_touch_device_token,
)
from .orchestrator import orchestrator
from .runtime_manager import GENERATED_DIR, runtime_manager

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = PROJECT_ROOT / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)

COOKIE_NAME = "jarvis_device_token"
COOKIE_MAX_AGE = 365 * 24 * 3600  # 1 year, refreshed on every connection
GATE_SEAL_COOKIE_NAME = "jarvis_gate_seal"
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
    Generates a periodically rotating 6-digit numeric verification code on the Host MacBook Pro.
    Remote devices connecting via LAN or Public IP / Port Forwarding must enter this code once
    to pair and receive a persistent rolling cookie.
    """

    def __init__(self, interval_sec: int = 60) -> None:
        self.interval_sec = interval_sec
        self.secret_seed = secrets.token_bytes(32)
        self.manual_nonce = 0

    def _compute_code_for_slot(self, slot: int) -> str:
        msg = f"{slot}:{self.manual_nonce}".encode("utf-8")
        digest = hmac.new(self.secret_seed, msg, hashlib.sha256).digest()
        num = int.from_bytes(digest[:4], "big") % 1_000_000
        return f"{num:06d}"

    def get_current_code_info(self) -> Dict[str, Any]:
        now = time.time()
        slot = int(now // self.interval_sec)
        expires_in = int(self.interval_sec - (now % self.interval_sec))
        code = self._compute_code_for_slot(slot)
        return {
            "code": code,
            "formatted_code": f"{code[:3]} {code[3:]}",
            "expires_in_sec": max(1, expires_in),
            "interval_sec": self.interval_sec,
        }

    def verify_code(self, submitted_code: str) -> bool:
        cleaned = re.sub(r"\s+", "", (submitted_code or "")).strip()
        # ASCII digits only (hmac.compare_digest raises TypeError on non-ASCII str input)
        if len(cleaned) != 6 or not (cleaned.isascii() and cleaned.isdigit()):
            return False
        now = time.time()
        current_slot = int(now // self.interval_sec)
        if hmac.compare_digest(cleaned, self._compute_code_for_slot(current_slot)):
            return True
        # Allow a 5-second grace window for the immediately preceding code slot
        if (now % self.interval_sec) <= 5.0:
            if hmac.compare_digest(cleaned, self._compute_code_for_slot(current_slot - 1)):
                return True
        return False

    def rotate_now(self) -> Dict[str, Any]:
        self.manual_nonce += 1
        return self.get_current_code_info()


code_manager = VerificationCodeManager(interval_sec=60)

app = FastAPI(
    title="J.A.R.V.I.S. M1 Pro Neural Server",
    description="On-Device Multi-Model AI Orchestrator & Hardened Public/LAN Remote Gateway",
    version="2.6.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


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
    header_raw = request.headers.get("x-jarvis-gate-seal", "").strip()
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
    cookie_tok = request.cookies.get(COOKIE_NAME, "").strip()
    if cookie_tok:
        return cookie_tok
    header_tok = request.headers.get("x-jarvis-device-token", "").strip()
    if header_tok:
        return header_tok
    auth = request.headers.get("authorization", "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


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
    1. The physical Host MacBook Pro running Jarvis (`is_host=True`), OR
    2. A previously paired Remote Device with a valid rolling cookie (`authenticated=True`), OR
    3. An unrecognized Remote Device that must enter the 6-digit Host Verification Code (`authenticated=False`).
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
            "raw_token_to_refresh": None,
        }

    # Remote or Mobile device: check persistent device cookie/token (IP-agnostic!)
    raw_token = _extract_raw_device_token(request)
    dev_record = verify_and_touch_device_token(raw_token, client_ip=effective_ip, user_agent=ua)

    if dev_record:
        allow_admin = bool(dev_record.get("allow_admin", 0))
        allow_show_code = bool(dev_record.get("allow_show_code", 0))
        # A device whose profile is missing is parked on the unprivileged Guest profile,
        # NEVER on the Host profile (which owns the Host's locked chats).
        prof_id = (dev_record.get("profile_id") or "").strip() or GUEST_PROFILE_ID
        active_prof = get_user_profile(prof_id)
        if not active_prof:
            prof_id = GUEST_PROFILE_ID
            active_prof = get_user_profile(GUEST_PROFILE_ID)
        return {
            "is_host": False,
            "authenticated": True,
            "requires_verification_code": False,
            "can_access_admin": allow_admin,
            "can_show_code": allow_show_code,
            "can_shutdown": False,  # Shutdown is NEVER allowed from remote devices
            "is_mobile_ua": is_mobile_ua,
            "device_id": dev_record["device_id"],
            "device_name": dev_record["device_name"],
            "profile_id": prof_id,
            "active_profile": active_prof,
            "client_ip": effective_ip,
            "host_lan_ip": lan_ip,
            "device_profile": "remote_admin" if allow_admin else "remote_companion",
            "raw_token_to_refresh": raw_token,
        }

    # Unauthenticated remote device -> Requires 6-digit verification code from Host MacBook Pro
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
        "raw_token_to_refresh": None,
    }


def _ws_ctx_from_device(dev_record: Dict[str, Any], effective_ip: str, raw_token: str) -> Dict[str, Any]:
    prof_id = (dev_record.get("profile_id") or "").strip() or GUEST_PROFILE_ID
    if not get_user_profile(prof_id):
        prof_id = GUEST_PROFILE_ID
    return {
        "authenticated": True,
        "is_host": False,
        "profile_id": prof_id,
        "device_id": dev_record.get("device_id"),
        "can_access_admin": bool(dev_record.get("allow_admin")),
        "can_show_code": bool(dev_record.get("allow_show_code")),
        "client_ip": effective_ip,
        "raw_token": raw_token,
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
            "raw_token": "",
        }

    if not _is_same_origin(ws.headers):
        return {"authenticated": False, "is_host": False, "client_ip": effective_ip, "cross_origin": True}

    raw_token = (
        ws.cookies.get(COOKIE_NAME, "").strip()
        or ws.headers.get("x-jarvis-device-token", "").strip()
        or ws.query_params.get("token", "").strip()
    )
    dev_record = verify_and_touch_device_token(raw_token, client_ip=effective_ip, user_agent=ua)
    if dev_record:
        return _ws_ctx_from_device(dev_record, effective_ip, raw_token)
    return {"authenticated": False, "is_host": False, "client_ip": effective_ip}


_IP_REQUEST_LOG: Dict[str, list[float]] = {}
_RATE_LIMIT_WINDOW_SEC = 2.0
_MAX_REQUESTS_PER_WINDOW = 40


def _check_ip_rate_limit(client_ip: str) -> bool:
    """Protects against rapid refresh loops and DoS by capping requests per window."""
    if not client_ip or client_ip in ("127.0.0.1", "localhost", "::1"):
        return True
    now = time.time()
    history = _IP_REQUEST_LOG.setdefault(client_ip, [])
    cutoff = now - _RATE_LIMIT_WINDOW_SEC
    _IP_REQUEST_LOG[client_ip] = [t for t in history if t > cutoff]
    if len(_IP_REQUEST_LOG[client_ip]) >= _MAX_REQUESTS_PER_WINDOW:
        return False
    _IP_REQUEST_LOG[client_ip].append(now)
    return True


@app.middleware("http")
async def security_and_rolling_cookie_middleware(request: Request, call_next):
    """
    Hardened Security Middleware for Public Port Exposure:
    1. Enforces CSRF / Cross-Origin protection on state-mutating requests.
    2. Protects `/static/generated/*` images from unauthenticated public access.
    3. Issues/refreshes the signed `jarvis_gate_seal` cookie on unauthenticated clients
       and refreshes `jarvis_device_token` (+365 days) on authenticated remote devices.
    4. Attaches strict HTTP Security Headers (CSP, X-Frame-Options, nosniff, etc.).
    """
    ctx = inspect_client_device(request)
    seal_id, signed_seal = _extract_or_issue_gate_seal(request)
    request.state.device_ctx = ctx
    request.state.gate_seal_id = seal_id
    request.state.signed_gate_seal = signed_seal

    # Rate limiting on rapid client refreshes / flooding
    if not _check_ip_rate_limit(ctx.get("client_ip", "")):
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": "2"},
            content={"detail": "Too many requests. Please slow down."},
        )

    # Block unauthenticated access to index.html directly
    if request.url.path in ("/static/index.html", "/index.html") and not ctx.get("authenticated"):
        return JSONResponse(
            status_code=403,
            content={"detail": "Authentication required to access J.A.R.V.I.S. workspace."},
        )

    # Request-size cap (rejected before any body parsing so unauthenticated callers cannot exhaust memory)
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        declared = request.headers.get("content-length", "").strip()
        too_big = False
        if declared:
            try:
                too_big = int(declared) > MAX_REQUEST_BODY_BYTES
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
            content={"detail": "Cross-origin state-mutating request blocked by J.A.R.V.I.S. Security Gate."},
        )

    # Block unauthenticated access to generated images
    if request.url.path.startswith("/static/generated/") and not ctx.get("authenticated"):
        return JSONResponse(
            status_code=401,
            content={"detail": "Authentication required to access synthesized visual assets."},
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
    response.headers["X-Jarvis-Boot-Id"] = SERVER_BOOT_ID
    if (
        request.url.path == "/"
        or request.url.path.startswith("/api/")
        or request.url.path.startswith("/static/generated/")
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

    tok = ctx.get("raw_token_to_refresh")
    if tok and ctx.get("authenticated") and not ctx.get("is_host"):
        response.set_cookie(
            key=COOKIE_NAME,
            value=tok,
            max_age=COOKIE_MAX_AGE,
            path="/",
            httponly=True,
            samesite="strict",
            secure=is_https,
        )
    return response


def require_authenticated_device(request: Request) -> Dict[str, Any]:
    ctx = getattr(request.state, "device_ctx", None) or inspect_client_device(request)
    if not ctx["authenticated"]:
        raise HTTPException(
            status_code=401,
            detail="Verification Required: Please enter the 6-digit Verification Code displayed on the Host MacBook Pro.",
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


def require_strict_host_device(request: Request) -> Dict[str, Any]:
    ctx = getattr(request.state, "device_ctx", None) or inspect_client_device(request)
    if not ctx["is_host"]:
        raise HTTPException(
            status_code=403,
            detail=f"Restricted to Host MacBook Pro only (Your IP: {ctx['client_ip']}).",
        )
    return ctx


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
        rec = peek_device_token(base.get("raw_token", ""))
        if not rec:
            return None
        fresh = _ws_ctx_from_device(rec, base.get("client_ip", ""), base.get("raw_token", ""))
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

    async def broadcast_to_admins(self, event_type: str, payload: Any) -> None:
        """Host + remote devices granted Admin Settings permission."""
        await self._send_filtered(
            event_type,
            lambda ctx: payload if (ctx.get("is_host") or ctx.get("can_access_admin")) else None,
        )

    async def broadcast_to_code_viewers(self, event_type: str, payload: Any) -> None:
        """Host + devices permitted to see the 6-digit verification code."""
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
            lambda ctx: payload
            if (
                not chat_thread
                or can_access_chat_thread(
                    chat_thread, ctx.get("profile_id") or GUEST_PROFILE_ID, bool(ctx.get("is_host"))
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
            if can_view_gallery_image(image, ctx.get("profile_id") or GUEST_PROFILE_ID, bool(ctx.get("is_host")))
            else None,
        )


ws_hub = WebSocketHub()


@app.on_event("startup")
async def on_startup() -> None:
    init_db()
    # Private chats never survive a restart (init_db drops them), so neither do their images.
    purge_ephemeral_images()
    sync_gallery_index(GENERATED_DIR, include_messages=True)
    orchestrator.gallery_listeners.append(ws_hub.broadcast_gallery_image)

    async def on_preferences(prefs: Dict[str, Any]) -> None:
        await ws_hub.broadcast_to_admins("preferences_updated", {"preferences": prefs, "stats": feedback_stats()})

    orchestrator.preference_listeners.append(on_preferences)

    async def on_telemetry(snapshot: Dict[str, Any]) -> None:
        snapshot["server_boot_id"] = SERVER_BOOT_ID
        await ws_hub.broadcast("telemetry", snapshot)

    runtime_manager.telemetry_listeners.append(on_telemetry)


@app.on_event("shutdown")
async def on_shutdown() -> None:
    try:
        await ws_hub.broadcast(
            "force_reload",
            {"reason": "server_restarted", "server_boot_id": SERVER_BOOT_ID},
        )
    except Exception:
        pass


# ==================== PYDANTIC SCHEMAS ====================
class PairDeviceRequest(BaseModel):
    code: str = Field(..., max_length=16)
    device_name: Optional[str] = Field(default=None, max_length=80)


class DevicePermissionUpdateRequest(BaseModel):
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


class ModelPullRequest(BaseModel):
    model_id: str = Field(..., max_length=120)


class UnloadSlotRequest(BaseModel):
    slot: str = Field(..., max_length=32)


# ==================== AUTH, PAIRING & REMOTE DEVICES ENDPOINTS ====================
@app.get("/api/v1/session-context")
async def api_session_context(request: Request) -> Dict[str, Any]:
    ctx = getattr(request.state, "device_ctx", None) or inspect_client_device(request)
    seal_id = getattr(request.state, "gate_seal_id", None)
    signed_seal = getattr(request.state, "signed_gate_seal", None)
    if not seal_id or not signed_seal:
        seal_id, signed_seal = _extract_or_issue_gate_seal(request)

    safe_ctx = {k: v for k, v in ctx.items() if k != "raw_token_to_refresh"}
    safe_ctx["server_boot_id"] = SERVER_BOOT_ID
    safe_ctx["security_gate"] = get_security_gate_status(seal_id)
    safe_ctx["gate_seal"] = signed_seal

    # Include the live 6-digit verification code if this request is on the Host MacBook Pro OR a permitted device!
    if ctx["is_host"] or ctx.get("can_show_code"):
        safe_ctx["host_verification"] = code_manager.get_current_code_info()
    return safe_ctx


@app.post("/api/v1/auth/pair")
async def api_pair_remote_device(request: Request, req: PairDeviceRequest) -> Response:
    """
    Validates the 6-digit Host Verification Code submitted by a remote device.
    Enforces the non-bypassable Security Gate Cooldown:
    - First 10 failed attempts -> Warning shows remaining attempts (9..1), then Tier 1 Cooldown (30s) starts on 10th failed attempt.
    - After Tier 1 Cooldown expires -> 1 more failed attempt triggers Tier 2 Cooldown (60s / 1m),
      then Tier 3 (120s / 2m), Tier 4 (180s / 3m), up to Tier 5 Max (300s / 5m).
    - Tracked globally on the server + signed Gate Seal so switching networks/IPs/VPNs cannot bypass it.
    """
    ctx = getattr(request.state, "device_ctx", None) or inspect_client_device(request)
    seal_id = getattr(request.state, "gate_seal_id", None)
    signed_seal = getattr(request.state, "signed_gate_seal", None)
    if not seal_id or not signed_seal:
        seal_id, signed_seal = _extract_or_issue_gate_seal(request)

    effective_ip = ctx.get("client_ip") or ""
    ua = request.headers.get("user-agent", "")

    # 1. Check if Security Gate is currently in an active cooldown period
    current_gate = get_security_gate_status(seal_id)
    if current_gate["is_locked"]:
        locked_gate = record_security_gate_failure(seal_id, effective_ip, ua)
        await ws_hub.broadcast("security_gate_updated", locked_gate)
        return JSONResponse(
            status_code=429,
            content={
                "detail": (
                    f"SECURITY GATE LOCKED (Tier {locked_gate['cooldown_tier']} Cooldown): "
                    f"Please wait {locked_gate['cooldown_remaining_sec']}s before trying again. "
                    f"Switching networks or IP addresses will not bypass this cooldown."
                ),
                "security_gate": locked_gate,
                "gate_seal": signed_seal,
            },
        )

    # 2. Verify the submitted 6-digit Host Verification Code
    if not code_manager.verify_code(req.code):
        updated_gate = record_security_gate_failure(seal_id, effective_ip, ua)
        if updated_gate["is_locked"]:
            # Immediately rotate the 6-digit code whenever a cooldown triggers
            new_code = code_manager.rotate_now()
            await ws_hub.broadcast_to_code_viewers("verification_code_rotated", new_code)
            await ws_hub.broadcast("security_gate_updated", updated_gate)
            return JSONResponse(
                status_code=429,
                content={
                    "detail": (
                        f"Maximum failed attempts reached ({updated_gate['failed_attempts']} failed). "
                        f"Tier {updated_gate['cooldown_tier']} Cooldown ({updated_gate['current_cooldown_duration_sec']}s) "
                        f"is now active across all networks."
                    ),
                    "security_gate": updated_gate,
                    "gate_seal": signed_seal,
                },
            )

        await ws_hub.broadcast("security_gate_updated", updated_gate)
        rem = updated_gate["attempts_remaining"]
        next_label = updated_gate["next_cooldown_label"]
        next_t = updated_gate["next_cooldown_tier"]
        return JSONResponse(
            status_code=401,
            content={
                "detail": (
                    f"Invalid or expired 6-digit Verification Code. "
                    f"WARNING: {rem} attempt{'s' if rem != 1 else ''} remaining before "
                    f"Tier {next_t} Cooldown ({next_label}) begins!"
                ),
                "security_gate": updated_gate,
                "gate_seal": signed_seal,
            },
        )

    # 3. Valid 6-digit code! Register device & reset Security Gate failed attempts
    friendly_name = re.sub(r"[\x00-\x1f\x7f<>]", "", (req.device_name or "")).strip()[:80] or _guess_friendly_device_name(ua, effective_ip)
    created = register_remote_device(
        device_name=friendly_name,
        user_agent=ua,
        client_ip=effective_ip,
        allow_admin=False,
    )
    raw_token = created.pop("raw_token")

    reset_gate = reset_security_gate_state(
        seal_id, reason=f"Device '{friendly_name}' ({effective_ip}) paired successfully."
    )
    add_security_audit_log(
        event_type="DEVICE_PAIRED_SUCCESS",
        client_ip=effective_ip,
        user_agent=ua,
        detail=f"Device '{friendly_name}' ({created.get('device_id')}) verified 6-digit code and paired.",
    )

    # Rotate code immediately after a successful pairing so a code can never be reused
    new_code = code_manager.rotate_now()
    await ws_hub.broadcast_to_code_viewers("verification_code_rotated", new_code)
    await ws_hub.broadcast("security_gate_updated", reset_gate)

    # Notify Host Display live via WebSocket
    await ws_hub.broadcast_to_host(
        "devices_updated",
        {
            "event": "device_paired",
            "device": created,
            "devices": list_remote_devices(),
        },
    )
    await ws_hub.broadcast("profiles_updated", {"profiles": list_user_profiles()})

    resp = JSONResponse(
        {
            "ok": True,
            "device": created,
            "device_token": raw_token,
            "security_gate": reset_gate,
            "message": f"Device '{friendly_name}' successfully paired with J.A.R.V.I.S. Brain.",
        }
    )
    resp.set_cookie(
        key=COOKIE_NAME,
        value=raw_token,
        max_age=COOKIE_MAX_AGE,
        path="/",
        httponly=True,
        samesite="lax",
    )
    return resp


@app.get("/api/v1/host/security-gate")
async def api_host_get_security_gate(request: Request) -> Dict[str, Any]:
    require_admin_or_host(request)
    return {
        "security_gate": get_security_gate_status(),
        "audit_logs": list_security_audit_logs(limit=35),
    }


@app.post("/api/v1/host/security-gate/reset")
async def api_host_reset_security_gate(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    reset_gate = reset_security_gate_state(reason="Manual reset by Host MacBook Pro operator.")
    await ws_hub.broadcast("security_gate_updated", reset_gate)
    return {
        "ok": True,
        "security_gate": reset_gate,
        "audit_logs": list_security_audit_logs(limit=35),
    }


@app.get("/api/v1/host/verification-code")
async def api_host_get_verification_code(request: Request) -> Dict[str, Any]:
    require_show_code_or_host(request)
    pub_ip = await get_public_ip()
    lan_ip = get_lan_ip()
    settings = get_settings()
    port = settings.get("ios_server", {}).get("port", 8000)
    return {
        **code_manager.get_current_code_info(),
        "lan_ip": lan_ip,
        "public_ip": pub_ip,
        "lan_url": f"http://{lan_ip}:{port}",
        "public_url": f"http://{pub_ip}:{port}" if pub_ip != "Unavailable" else "Configure Port Forwarding (TCP 8000)",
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
    if req.profile_id is not None and req.profile_id.strip() and not get_user_profile(req.profile_id.strip()):
        raise HTTPException(status_code=400, detail="Unknown profile_id.")
    updated = update_remote_device_permissions(
        device_id=device_id,
        allow_admin=req.allow_admin,
        allow_show_code=req.allow_show_code,
        device_name=req.device_name,
        profile_id=req.profile_id,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Device not found")

    changes = []
    if req.allow_admin is not None:
        changes.append(f"admin={'ON' if req.allow_admin else 'OFF'}")
    if req.allow_show_code is not None:
        changes.append(f"show_code={'ON' if req.allow_show_code else 'OFF'}")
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
    await ws_hub.broadcast("profiles_updated", {"profiles": list_user_profiles()})
    await ws_hub.broadcast_chats_updated()
    return {"ok": True, "device": updated}


# ==================== USER PROFILES & AI DOSSIERS ENDPOINTS ====================
@app.get("/api/v1/profiles")
async def api_list_profiles(request: Request) -> Dict[str, Any]:
    require_authenticated_device(request)
    return {"profiles": list_user_profiles()}


@app.post("/api/v1/profiles")
async def api_create_profile(request: Request, req: UserProfileCreateRequest) -> Dict[str, Any]:
    require_strict_host_device(request)
    created = create_user_profile(
        display_name=req.display_name,
        honorific=req.honorific,
        role_relation=req.role_relation,
        humor_and_tone=req.humor_and_tone,
        response_directive=req.response_directive,
        bio_summary=req.bio_summary,
        learned_traits=req.learned_traits,
        avatar_color=req.avatar_color,
    )
    await ws_hub.broadcast("profiles_updated", {"profiles": list_user_profiles(), "updated_profile": created})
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
    updated = update_user_profile(
        profile_id=profile_id,
        display_name=req.display_name,
        honorific=req.honorific,
        role_relation=req.role_relation,
        humor_and_tone=req.humor_and_tone,
        response_directive=req.response_directive,
        bio_summary=req.bio_summary,
        learned_traits=req.learned_traits,
        avatar_color=req.avatar_color,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="User profile not found")
    await ws_hub.broadcast("profiles_updated", {"profiles": list_user_profiles(), "updated_profile": updated})
    return {"ok": True, "profile": updated, "profiles": list_user_profiles()}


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
    await ws_hub.broadcast("profiles_updated", {"profiles": list_user_profiles(), "updated_profile": analyzed})
    return {"ok": True, "profile": analyzed, "profiles": list_user_profiles()}


@app.delete("/api/v1/profiles/{profile_id}")
async def api_delete_profile(request: Request, profile_id: str) -> Dict[str, Any]:
    require_strict_host_device(request)
    if profile_id == "usr-host":
        raise HTTPException(status_code=400, detail="Cannot delete the primary Host Creator profile.")
    if profile_id == GUEST_PROFILE_ID:
        raise HTTPException(status_code=400, detail="Cannot delete the built-in Guest profile.")
    delete_user_profile(profile_id)
    await ws_hub.broadcast("profiles_updated", {"profiles": list_user_profiles()})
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
POWEROFF_FLAG_FILE = PROJECT_ROOT / ".jarvis_poweroff"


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
        detail="Host MacBook Pro operator triggered full J.A.R.V.I.S. process restart and multi-device reload.",
    )

    await ws_hub.broadcast(
        "force_reload",
        {"reason": "server_restarted", "server_boot_id": SERVER_BOOT_ID},
    )

    async def _delayed_restart() -> None:
        await asyncio.sleep(0.35)
        if os.environ.get("JARVIS_SUPERVISED") != "1":
            import subprocess
            subprocess.Popen(
                ["/bin/zsh", "-c", f"sleep 0.7 && exec '{PROJECT_ROOT / 'start_jarvis.sh'}'"],
                cwd=str(PROJECT_ROOT),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        os.kill(os.getpid(), signal.SIGTERM)

    asyncio.create_task(_delayed_restart())
    return {
        "ok": True,
        "message": "Restarting J.A.R.V.I.S. server process and reloading all connected devices...",
    }


@app.post("/api/v1/system/shutdown")
async def api_system_shutdown(request: Request) -> Dict[str, Any]:
    require_strict_host_device(request)
    settings = get_settings()

    try:
        POWEROFF_FLAG_FILE.write_text("1", encoding="utf-8")
    except OSError:
        pass

    await ws_hub.broadcast(
        "system_shutdown",
        {"message": "J.A.R.V.I.S. Brain Server is powering down and releasing Unified Memory..."},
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
        "message": "All resident models unloaded from M1 Pro Unified Memory. J.A.R.V.I.S. server shutting down now.",
    }


# ==================== TELEMETRY, CHAT & CAPABILITIES ====================
@app.get("/api/v1/telemetry")
async def api_telemetry(
    request: Request, since_msg_id: int = 0, chat_id: str = "chat-main"
) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    telemetry = await runtime_manager.get_telemetry()
    settings = get_settings()
    lan_ip = get_lan_ip()
    port = settings.get("ios_server", {}).get("port", 8000)

    active_prof_id = ctx.get("profile_id") or "usr-host"
    is_host = bool(ctx.get("is_host"))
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

    out = {
        **telemetry,
        "server_boot_id": SERVER_BOOT_ID,
        "lan_ip": lan_ip,
        "ios_endpoint": f"http://{lan_ip}:{port}/api/v1/chat",
        "ws_endpoint": f"ws://{lan_ip}:{port}/ws",
        "session": {k: v for k, v in ctx.items() if k != "raw_token_to_refresh"},
        "new_messages": new_msgs,
        "sync_signature": sync_signature,
    }
    if ctx["is_host"] or ctx.get("can_show_code"):
        out["host_verification"] = code_manager.get_current_code_info()
    return out


@app.get("/api/v1/chats")
async def api_list_chats(request: Request) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    active_prof_id = ctx.get("profile_id") or "usr-host"
    is_host = bool(ctx.get("is_host"))
    return {"chats": list_chat_threads(profile_id=active_prof_id, is_host=is_host)}


@app.post("/api/v1/chats")
async def api_create_chat(request: Request, req: ChatThreadCreateRequest) -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    active_prof_id = ctx.get("profile_id") or "usr-host"
    is_host = bool(ctx.get("is_host"))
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
    active_prof_id = ctx.get("profile_id") or "usr-host"
    is_host = bool(ctx.get("is_host"))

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
    active_prof_id = ctx.get("profile_id") or "usr-host"
    is_host = bool(ctx.get("is_host"))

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
            detail="Access Denied: Only the creator of this chat or the Host computer can delete it.",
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


@app.get("/api/v1/messages")
async def api_list_messages(request: Request, chat_id: str = "chat-main") -> List[Dict[str, Any]]:
    ctx = require_authenticated_device(request)
    active_prof_id = ctx.get("profile_id") or "usr-host"
    is_host = bool(ctx.get("is_host"))
    resolved_chat_id = (chat_id or "").strip() or "chat-main"

    thread = get_chat_thread(resolved_chat_id)
    if not thread or not can_access_chat_thread(thread, active_prof_id, is_host):
        raise HTTPException(
            status_code=403,
            detail="Access Denied: This chat is locked to another profile.",
        )
    msgs = list_messages(limit=80, chat_id=resolved_chat_id)
    ratings = get_feedback_for_messages(
        [m["id"] for m in msgs if m.get("role") == "assistant" and m.get("id")], active_prof_id
    )
    for m in msgs:
        if m.get("id") in ratings:
            m["my_feedback"] = ratings[m["id"]]
    return msgs


class MessageEditRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=12000)
    route_override: str = Field(default="auto", max_length=32)


class MessageFeedbackRequest(BaseModel):
    rating: int = Field(..., ge=-1, le=1)
    comment: str = Field(default="", max_length=500)


def _accessible_thread_or_403(ctx: Dict[str, Any], chat_id: str) -> Dict[str, Any]:
    thread = get_chat_thread(chat_id)
    if not thread or not can_access_chat_thread(thread, ctx.get("profile_id") or "usr-host", bool(ctx.get("is_host"))):
        raise HTTPException(status_code=403, detail="Access Denied: This chat is locked to another profile.")
    return thread


@app.post("/api/v1/chats/{chat_id}/messages/{message_id}/edit")
async def api_edit_message(request: Request, chat_id: str, message_id: int, req: MessageEditRequest) -> Dict[str, Any]:
    """
    Edit-and-resend: replaces your most recent message in a chat, drops everything after it, and asks
    J.A.R.V.I.S. again. Only the latest user message can be edited, and only by the profile that sent it.
    """
    ctx = require_authenticated_device(request)
    thread = _accessible_thread_or_403(ctx, chat_id)
    msg = get_message(message_id, chat_id)
    if not msg or msg.get("role") != "user":
        raise HTTPException(status_code=404, detail="Message not found.")
    if (msg.get("metadata") or {}).get("profile_id") != (ctx.get("profile_id") or "usr-host"):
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
        raise HTTPException(status_code=404, detail="Only J.A.R.V.I.S. replies can be rated.")
    set_message_feedback(message_id, chat_id, ctx.get("profile_id") or "usr-host", req.rating, req.comment)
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
        headers={"Content-Disposition": 'attachment; filename="jarvis_feedback.jsonl"'},
    )


@app.delete("/api/v1/messages")
async def api_clear_messages(request: Request, chat_id: str = "chat-main") -> Dict[str, Any]:
    ctx = require_authenticated_device(request)
    active_prof_id = ctx.get("profile_id") or "usr-host"
    is_host = bool(ctx.get("is_host"))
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
    if not req.prompt.strip():
        raise HTTPException(status_code=400, detail="Prompt cannot be empty")
    return await _run_chat_prompt(ctx, req.prompt, req.route_override, req.chat_id)


async def _run_chat_prompt(
    ctx: Dict[str, Any],
    prompt: str,
    route_override: str,
    chat_id: str,
    capture: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Runs one prompt through the orchestrator with live broadcasts (shared by send and edit-and-resend).
    If `capture` is given, the stored user message is placed in `capture["user_message"]`.
    """
    source_label = ctx.get("device_name") or ("Host MacBook Pro" if ctx["is_host"] else f"Remote ({ctx['client_ip']})")
    active_profile_id = ctx.get("profile_id") or "usr-host"
    is_host = bool(ctx.get("is_host"))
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
        await ws_hub.broadcast(
            "profiles_updated",
            {"profiles": list_user_profiles(), "updated_profile": updated_prof},
        )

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
                "profile_id": active_profile_id,
            },
            latest,
        )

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
    )
    latest_thread = get_chat_thread(resolved_chat_id) or thread
    await ws_hub.broadcast_for_chat("chat_message", response_msg, latest_thread)
    await ws_hub.broadcast_chats_updated(updated_chat=latest_thread)
    await ws_hub.broadcast("profiles_updated", {"profiles": list_user_profiles()})
    if response_msg.get("metadata", {}).get("life_actions"):
        await ws_hub.broadcast("tasks_updated", list_tasks())
        await ws_hub.broadcast("memories_updated", list_memories())
    return response_msg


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
    if not can_view_gallery_image(image, ctx.get("profile_id") or GUEST_PROFILE_ID, bool(ctx.get("is_host"))):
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


@app.post("/api/v1/models/pull")
async def api_pull_model(request: Request, req: ModelPullRequest) -> StreamingResponse:
    require_admin_or_host(request)
    if not is_valid_model_id(req.model_id):
        raise HTTPException(status_code=400, detail="Invalid model identifier.")

    async def event_stream():
        async for line in runtime_manager.pull_ollama_model_stream(req.model_id):
            yield f"data: {line}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.post("/api/v1/models/unload")
async def api_unload_slot(request: Request, req: UnloadSlotRequest) -> Dict[str, Any]:
    require_admin_or_host(request)
    settings = get_settings()
    slot_cfg = settings["models"].get(req.slot)
    if not slot_cfg:
        raise HTTPException(status_code=404, detail=f"Unknown slot {req.slot}")
    return await runtime_manager.unload_model(req.slot, slot_cfg)


# ==================== TASKS, MEMORIES & BRIEFING (SYNCED LIVE) ====================
@app.get("/api/v1/tasks")
async def api_list_tasks(request: Request) -> List[Dict[str, Any]]:
    require_authenticated_device(request)
    return list_tasks()


@app.post("/api/v1/tasks")
async def api_create_task(request: Request, req: TaskCreateRequest) -> Dict[str, Any]:
    require_authenticated_device(request)
    created = add_task(req.title, req.category, req.priority, req.due_date)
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
    require_authenticated_device(request)
    delete_task(task_id)
    await ws_hub.broadcast("tasks_updated", list_tasks())
    return {"ok": True}


@app.get("/api/v1/memories")
async def api_list_memories(request: Request) -> List[Dict[str, Any]]:
    require_authenticated_device(request)
    return list_memories()


@app.post("/api/v1/memories")
async def api_create_memory(request: Request, req: MemoryCreateRequest) -> Dict[str, Any]:
    require_authenticated_device(request)
    created = add_memory(req.content, req.tag)
    await ws_hub.broadcast("memories_updated", list_memories())
    return created


@app.delete("/api/v1/memories/{mem_id}")
async def api_delete_memory(request: Request, mem_id: int) -> Dict[str, Any]:
    require_authenticated_device(request)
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


def render_security_gate_page(request: Request, ctx: Dict[str, Any], gate_status: Dict[str, Any]) -> HTMLResponse:
    """
    Renders a completely self-contained, securely styled Security Gate portal.
    Features:
    - 100% inline CSS and JS: immune to stylesheet loading failures, FOUC, or rapid refresh crashes.
    - Zero privileged DOM: Contains strictly the pairing gateway form or active cooldown banner.
      Tasks, memories, dossiers, model slots, and host codes are NEVER delivered to unauthenticated clients.
    """
    import html as html_lib

    is_locked = bool(gate_status.get("is_locked"))
    rem_sec = int(gate_status.get("cooldown_remaining_sec") or 0)
    tier = int(gate_status.get("cooldown_tier") or 0)
    attempts_rem = int(
        gate_status.get("attempts_remaining")
        if gate_status.get("attempts_remaining") is not None
        else 10
    )
    next_tier = int(gate_status.get("next_cooldown_tier") or 1)
    next_label = html_lib.escape(str(gate_status.get("next_cooldown_label") or "30 seconds"))
    dev_name = html_lib.escape(str(ctx.get("device_name") or "Remote Device"))

    mins = rem_sec // 60
    secs = rem_sec % 60
    time_str = f"{mins:02d}:{secs:02d}"

    locked_display = "block" if is_locked else "none"
    unlocked_display = "none" if is_locked else "block"

    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover" />
  <meta name="theme-color" content="#060608" />
  <title>J.A.R.V.I.S. — Pair Device</title>
  <style>
    :root {{
      --bg-core: #060608;
      --surface-1: #0f0f13;
      --surface-2: #15151a;
      --crimson-core: #e8203a;
      --crimson-bright: #ff3a4f;
      --crimson-hot: #ff6170;
      --crimson-gradient: linear-gradient(180deg, #f0283f 0%, #c8162d 100%);
      --crimson-gradient-hover: linear-gradient(180deg, #ff3a4f 0%, #d81b33 100%);
      --amber-pin: #f5a524;
      --emerald-ok: #2fd17c;
      --text-primary: #f3f3f5;
      --text-secondary: #a3a3ad;
      --text-muted: #6e6e7a;
      --border-subtle: rgba(255, 255, 255, 0.06);
      --border-card: rgba(255, 255, 255, 0.1);
      --radius-sm: 6px;
      --radius-md: 10px;
      --radius-xl: 20px;
      --radius-pill: 999px;
      --font-sans: "Inter", -apple-system, BlinkMacSystemFont, "SF Pro Text", system-ui, sans-serif;
      --font-mono: "JetBrains Mono", "SF Mono", ui-monospace, Menlo, Consolas, monospace;
    }}
    *, *::before, *::after {{
      box-sizing: border-box;
      margin: 0;
      padding: 0;
    }}
    html, body {{
      height: 100%;
      height: 100dvh;
      width: 100%;
      background-color: var(--bg-core);
      color: var(--text-primary);
      font-family: var(--font-sans);
      display: flex;
      align-items: center;
      justify-content: center;
      overflow: hidden;
      -webkit-font-smoothing: antialiased;
      -webkit-tap-highlight-color: transparent;
    }}
    body::before {{
      content: "";
      position: fixed;
      inset: 0;
      pointer-events: none;
      background-image:
        radial-gradient(ellipse 80% 50% at 50% -10%, rgba(232, 32, 58, 0.16), transparent 70%),
        linear-gradient(rgba(255, 255, 255, 0.025) 1px, transparent 1px),
        linear-gradient(90deg, rgba(255, 255, 255, 0.025) 1px, transparent 1px);
      background-size: 100% 100%, 44px 44px, 44px 44px;
      -webkit-mask-image: linear-gradient(to bottom, #000, rgba(0, 0, 0, 0.3));
      mask-image: linear-gradient(to bottom, #000, rgba(0, 0, 0, 0.3));
    }}
    .gate-container {{
      position: relative;
      width: 100%;
      max-width: 420px;
      padding: max(20px, env(safe-area-inset-top)) 16px max(20px, env(safe-area-inset-bottom));
      max-height: 100dvh;
      overflow-y: auto;
    }}
    .gate-card {{
      position: relative;
      padding: 28px 22px 24px;
      background: var(--surface-1);
      border: 1px solid var(--border-card);
      border-radius: var(--radius-xl);
      box-shadow: 0 24px 64px rgba(0, 0, 0, 0.6);
      text-align: center;
      animation: gate-enter 0.35s cubic-bezier(0.16, 1, 0.3, 1);
    }}
    .gate-card::before {{
      content: "";
      position: absolute;
      top: -1px;
      left: 28px;
      right: 28px;
      height: 1px;
      background: linear-gradient(90deg, transparent, var(--crimson-core), transparent);
    }}
    @keyframes gate-enter {{
      from {{ opacity: 0; transform: translateY(10px); }}
      to {{ opacity: 1; transform: none; }}
    }}
    .reactor-core {{
      display: flex;
      justify-content: center;
      margin-bottom: 14px;
      filter: drop-shadow(0 0 16px rgba(232, 32, 58, 0.4));
    }}
    .reactor-svg {{ overflow: visible; }}
    .reactor-spin {{
      transform-origin: 24px 24px;
      animation: spin-clockwise 10s linear infinite;
    }}
    @keyframes spin-clockwise {{
      to {{ transform: rotate(360deg); }}
    }}
    .brand-title {{
      font-size: 20px;
      font-weight: 700;
      letter-spacing: 0.18em;
    }}
    .brand-subtitle {{
      margin-top: 4px;
      font-family: var(--font-mono);
      font-size: 11px;
      letter-spacing: 0.14em;
      color: var(--crimson-bright);
    }}
    .gate-desc {{
      margin: 16px 0 18px;
      font-size: 14px;
      line-height: 1.6;
      color: var(--text-secondary);
    }}
    .gate-desc b {{ color: var(--text-primary); font-weight: 600; }}
    .cooldown-box {{
      margin-bottom: 16px;
      padding: 18px;
      border: 1px solid rgba(232, 32, 58, 0.4);
      border-radius: 14px;
      background: rgba(232, 32, 58, 0.07);
    }}
    .cooldown-title {{
      font-family: var(--font-mono);
      font-size: 11.5px;
      letter-spacing: 0.08em;
      color: var(--crimson-hot);
    }}
    .cooldown-timer {{
      margin: 8px 0;
      font-family: var(--font-mono);
      font-size: 40px;
      font-weight: 600;
      font-variant-numeric: tabular-nums;
    }}
    .cooldown-note {{
      font-size: 12.5px;
      line-height: 1.5;
      color: var(--text-muted);
    }}
    .banner-warn {{
      margin-bottom: 18px;
      padding: 10px 12px;
      border: 1px solid rgba(245, 165, 36, 0.28);
      border-radius: var(--radius-md);
      background: rgba(245, 165, 36, 0.06);
      font-size: 12.5px;
      line-height: 1.5;
      color: var(--amber-pin);
      text-align: left;
    }}
    .form-group {{
      margin-bottom: 14px;
      text-align: left;
    }}
    .form-group label {{
      display: block;
      margin-bottom: 6px;
      font-size: 13px;
      font-weight: 500;
      color: var(--text-secondary);
    }}
    .gate-input {{
      width: 100%;
      height: 48px;
      padding: 0 14px;
      border: 1px solid var(--border-card);
      border-radius: var(--radius-md);
      background: #0b0b0f;
      color: var(--text-primary);
      font-family: var(--font-sans);
      font-size: 16px;
      outline: none;
      transition: border-color 0.15s ease, box-shadow 0.15s ease;
    }}
    .gate-input:focus {{
      border-color: rgba(232, 32, 58, 0.6);
      box-shadow: 0 0 0 3px rgba(232, 32, 58, 0.14);
    }}
    .gate-code-input {{
      width: 100%;
      height: 68px;
      border: 1px solid var(--border-card);
      border-radius: 14px;
      background: #0b0b0f;
      color: var(--text-primary);
      font-family: var(--font-mono);
      font-size: 32px;
      font-weight: 600;
      letter-spacing: 0.4em;
      text-indent: 0.4em;
      text-align: center;
      outline: none;
      font-variant-numeric: tabular-nums;
      transition: border-color 0.15s ease, box-shadow 0.15s ease;
    }}
    .gate-code-input::placeholder {{ color: #3a3a44; }}
    .gate-code-input:focus {{
      border-color: rgba(232, 32, 58, 0.6);
      box-shadow: 0 0 0 3px rgba(232, 32, 58, 0.14);
    }}
    .gate-error {{
      margin-bottom: 14px;
      padding: 10px 12px;
      border: 1px solid rgba(232, 32, 58, 0.4);
      border-radius: var(--radius-md);
      background: rgba(232, 32, 58, 0.07);
      font-size: 13px;
      color: #ff9aa5;
      text-align: left;
    }}
    .gate-submit-btn {{
      width: 100%;
      height: 52px;
      margin-top: 4px;
      border: 1px solid rgba(255, 90, 105, 0.45);
      border-radius: 14px;
      background: var(--crimson-gradient);
      color: #fff;
      font-family: var(--font-sans);
      font-size: 15px;
      font-weight: 600;
      letter-spacing: 0.02em;
      box-shadow: 0 8px 24px rgba(232, 32, 58, 0.28), inset 0 1px 0 rgba(255, 255, 255, 0.16);
      cursor: pointer;
      transition: filter 0.15s ease, transform 0.1s ease;
    }}
    .gate-submit-btn:hover:not(:disabled) {{
      background: var(--crimson-gradient-hover);
    }}
    .gate-submit-btn:active:not(:disabled) {{ transform: translateY(1px); }}
    .gate-submit-btn:disabled {{
      opacity: 0.55;
      cursor: not-allowed;
    }}
  </style>
</head>
<body>
  <div class="gate-container">
    <div class="gate-card">
      <div class="reactor-core">
        <svg class="reactor-svg" viewBox="0 0 48 48" width="52" height="52">
          <circle cx="24" cy="24" r="21" fill="none" stroke="rgba(232,32,58,0.3)" stroke-width="1.2" stroke-dasharray="8 4" />
          <polygon points="12,6 36,6 42,12 42,36 36,42 12,42 6,36 6,12" fill="#0b0b0e" stroke="#e8203a" stroke-width="1.6" />
          <circle class="reactor-spin" cx="24" cy="24" r="14" fill="none" stroke="#ff3a4f" stroke-width="1.4" stroke-dasharray="14 6" />
          <circle cx="24" cy="24" r="7" fill="#e8203a" />
          <circle cx="24" cy="24" r="2.8" fill="#ffffff" />
        </svg>
      </div>

      <div class="brand-title">J.A.R.V.I.S.</div>
      <div class="brand-subtitle">SECURE DEVICE PAIRING</div>

      <p class="gate-desc">
        Enter the <b>6-digit Verification Code</b> displayed on an authorized device to pair this device.
      </p>

      <!-- Cooldown Box (Active during Lockout) -->
      <div id="gate-cooldown-box" class="cooldown-box" style="display:{locked_display};">
        <div id="gate-cooldown-title" class="cooldown-title">GATE LOCKED // TIER {tier} COOLDOWN</div>
        <div id="gate-cooldown-timer" class="cooldown-timer">{time_str}</div>
        <div class="cooldown-note">Brute-force protection armed across all networks. Submissions disabled until timer expires.</div>
      </div>

      <!-- Warning Attempts Banner -->
      <div id="gate-attempts-banner" class="banner-warn" style="display:{unlocked_display};">
        <strong>Security gate armed.</strong> <span id="gate-attempts-text">{attempts_rem} verification attempts remaining before Tier {next_tier} Cooldown ({next_label}).</span>
      </div>

      <!-- Pairing Form -->
      <form id="gate-form" style="display:{unlocked_display};">
        <div class="form-group">
          <label>Device Friendly Name</label>
          <input type="text" id="gate-dev-name" class="gate-input" value="{dev_name}" required />
        </div>
        <div class="form-group">
          <label>6-Digit Host Verification Code</label>
          <input type="text" id="gate-code" class="gate-code-input" placeholder="000000" maxlength="7" inputmode="numeric" autocomplete="one-time-code" required autofocus />
        </div>
        <div id="gate-error-banner" class="gate-error" style="display:none;"></div>
        <button type="submit" id="gate-submit-btn" class="gate-submit-btn">Verify &amp; pair device</button>
      </form>
    </div>
  </div>

  <script>
    let cooldownRemaining = {rem_sec};
    let cooldownTimerInterval = null;

    function formatMmSs(sec) {{
      const m = Math.floor(sec / 60);
      const s = sec % 60;
      return (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s;
    }}

    function startCooldownTimer(sec, tier) {{
      cooldownRemaining = sec;
      const box = document.getElementById('gate-cooldown-box');
      const timerEl = document.getElementById('gate-cooldown-timer');
      const titleEl = document.getElementById('gate-cooldown-title');
      const formEl = document.getElementById('gate-form');
      const warnEl = document.getElementById('gate-attempts-banner');

      if (titleEl && tier) titleEl.textContent = 'GATE LOCKED // TIER ' + tier + ' COOLDOWN';
      if (box) box.style.display = 'block';
      if (formEl) formEl.style.display = 'none';
      if (warnEl) warnEl.style.display = 'none';
      if (timerEl) timerEl.textContent = formatMmSs(sec);

      if (cooldownTimerInterval) clearInterval(cooldownTimerInterval);
      cooldownTimerInterval = setInterval(() => {{
        cooldownRemaining--;
        if (cooldownRemaining <= 0) {{
          clearInterval(cooldownTimerInterval);
          if (box) box.style.display = 'none';
          if (formEl) formEl.style.display = 'block';
          if (warnEl) warnEl.style.display = 'block';
          const errBox = document.getElementById('gate-error-banner');
          if (errBox) errBox.style.display = 'none';
          const codeInput = document.getElementById('gate-code');
          if (codeInput) {{
            codeInput.value = '';
            codeInput.focus();
          }}
        }} else {{
          if (timerEl) timerEl.textContent = formatMmSs(cooldownRemaining);
        }}
      }}, 1000);
    }}

    if (cooldownRemaining > 0) {{
      startCooldownTimer(cooldownRemaining, {tier});
    }}

    const form = document.getElementById('gate-form');
    if (form) {{
      form.addEventListener('submit', async (e) => {{
        e.preventDefault();
        const devName = document.getElementById('gate-dev-name').value.trim();
        const code = document.getElementById('gate-code').value.trim().replace(/\\s+/g, '');
        const errBox = document.getElementById('gate-error-banner');
        const submitBtn = document.getElementById('gate-submit-btn');

        if (!code) return;
        submitBtn.disabled = true;
        submitBtn.textContent = 'Verifying…';
        if (errBox) errBox.style.display = 'none';

        try {{
          const res = await fetch('/api/v1/auth/pair', {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify({{ device_name: devName, code: code }})
          }});
          const data = await res.json().catch(() => ({{}}));

          if (res.ok) {{
            submitBtn.textContent = 'Verified — launching…';
            submitBtn.style.background = 'linear-gradient(180deg, #2fd17c 0%, #1a9e5a 100%)';
            setTimeout(() => {{
              window.location.reload();
            }}, 400);
            return;
          }}

          submitBtn.disabled = false;
          submitBtn.textContent = 'Verify & pair device';

          if (res.status === 429 && data.security_gate && data.security_gate.is_locked) {{
            startCooldownTimer(data.security_gate.cooldown_remaining_sec, data.security_gate.cooldown_tier);
            return;
          }}

          if (errBox) {{
            errBox.textContent = data.detail || 'Verification code failed.';
            errBox.style.display = 'block';
          }}

          if (data.security_gate) {{
            const attemptsEl = document.getElementById('gate-attempts-text');
            if (attemptsEl) {{
              attemptsEl.textContent = data.security_gate.attempts_remaining + ' verification attempts remaining before Tier ' + data.security_gate.next_cooldown_tier + ' Cooldown (' + data.security_gate.next_cooldown_label + ').';
            }}
          }}

          const codeInput = document.getElementById('gate-code');
          if (codeInput) {{
            codeInput.value = '';
            codeInput.focus();
          }}
        }} catch (err) {{
          submitBtn.disabled = false;
          submitBtn.textContent = 'Verify & pair device';
          if (errBox) {{
            errBox.textContent = 'Network error contacting J.A.R.V.I.S. security gate.';
            errBox.style.display = 'block';
          }}
        }}
      }});
    }}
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
