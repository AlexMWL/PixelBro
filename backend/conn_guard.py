"""
Connection guard for PixelBro's internet-facing listeners (security audit 2026-11-29).

uvicorn has no time limit on receiving a request's headers, and a connection that trickles one header line at a time
is never closed. Each listener also stops serving (503 for everyone) once `limit_concurrency` connections are open.
So about 260 half-sent requests from a single machine took PixelBro offline for every phone, and the security
sentinel never saw it (nothing reached the app). Tested on a local copy only.

Two rules, at the connection level, for the HTTP protocol uvicorn would pick anyway (httptools, else h11):
  - a request's headers must arrive in full within HEADER_TIMEOUT_SEC of the connection opening (or of the previous
    response on a kept-alive connection); otherwise the connection is closed. Bodies (uploads) aren't timed.
  - one address may hold at most PER_IP_LIMIT connections at once (the household's addresses, private and Tailscale
    ones: PROTECTED_LIMIT, since every phone at home shares one public IP). Extra connections are closed at once,
    and an outside address that keeps trying is reported to the sentinel.
WebSocket upgrades are left alone once switched (the WebSocket protocol takes over the connection).
"""
import asyncio
import ipaddress
import time
from typing import Any, Dict, Optional, Set, Tuple

HEADER_TIMEOUT_SEC = 20.0      # more than uvicorn's 10 s keep-alive, so idle kept-alive connections close as before
PER_IP_LIMIT = 24              # a browser opens about 6 connections per site; the app a few more for pictures
PROTECTED_LIMIT = 160          # household / private / Tailscale addresses
REPORT_AFTER = 3               # refusals within REPORT_WINDOW_SEC before the sentinel hears about an address
REPORT_WINDOW_SEC = 300

_conns: Dict[str, Set[Any]] = {}            # address -> open transports
_refusals: Dict[str, list] = {}             # address -> times a connection was refused for being over the limit
_logged: Dict[Tuple[str, str], float] = {}  # (address, what) -> last log time
stats = {"header_timeouts": 0, "over_limit": 0, "dropped_blocked": 0}


def _log(ip: str, what: str, text: str) -> None:
    now = time.time()
    if now - _logged.get((ip, what), 0) >= 60:
        _logged[(ip, what)] = now
        if len(_logged) > 5000:
            for k in [k for k, t in _logged.items() if now - t > 600]:
                _logged.pop(k, None)
        print(f"[conn_guard] {text}", flush=True)


def _protected(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
        if a.version == 6 and a.ipv4_mapped:
            a = a.ipv4_mapped
        if a.is_loopback or a.is_private or a.is_link_local:
            return True
    except ValueError:
        return True
    try:
        from . import sentinel

        return sentinel.protected(ip)
    except Exception:
        return False


def _limit_for(ip: str) -> int:
    return PROTECTED_LIMIT if _protected(ip) else PER_IP_LIMIT


def _track(ip: str, transport: Any) -> int:
    live = {t for t in _conns.get(ip, ()) if not t.is_closing()}
    live.add(transport)
    _conns[ip] = live
    if len(_conns) > 20000:  # forget addresses whose connections have all closed
        for k in [k for k, v in _conns.items() if not any(not t.is_closing() for t in v)]:
            _conns.pop(k, None)
    return len(live)


def _untrack(ip: str, transport: Any) -> None:
    s = _conns.get(ip)
    if s is not None:
        s.discard(transport)
        if not s:
            _conns.pop(ip, None)


def _refused(ip: str) -> None:
    stats["over_limit"] += 1
    now = time.time()
    q = [t for t in _refusals.get(ip, []) if now - t < REPORT_WINDOW_SEC] + [now]
    _refusals[ip] = q[-20:]
    _log(ip, "limit", f"{ip} opened more than {_limit_for(ip)} connections at once; extra ones closed")
    if len(q) == REPORT_AFTER:
        try:
            from . import sentinel

            sentinel.block(ip, 60, "kept opening too many connections at once", rule="connections", severity="medium")
        except Exception:
            pass


class _GuardMixin:
    """Mixed in front of uvicorn's HTTP protocol class (it needs `self.cycle`, `self.transport`, `self.client`)."""

    _pb_timer: Optional[asyncio.TimerHandle] = None
    _pb_ip: str = ""

    def connection_made(self, transport: Any) -> None:  # type: ignore[override]
        super().connection_made(transport)  # type: ignore[misc]
        self._pb_ip = str((getattr(self, "client", None) or ("", 0))[0] or "")
        if self._pb_ip:
            try:
                from . import sentinel

                if sentinel.should_drop_connection(self._pb_ip):
                    stats["dropped_blocked"] += 1
                    _log(self._pb_ip, "drop", f"{self._pb_ip} dropped at socket accept (persistently blocked)")
                    transport.close()
                    return
            except Exception:
                pass
        if self._pb_ip and _track(self._pb_ip, transport) > _limit_for(self._pb_ip):
            _untrack(self._pb_ip, transport)
            _refused(self._pb_ip)
            transport.close()
            return
        self._pb_arm()

    def _pb_arm(self) -> None:
        self._pb_cancel()
        self._pb_timer = asyncio.get_running_loop().call_later(HEADER_TIMEOUT_SEC, self._pb_expire)

    def _pb_cancel(self) -> None:
        if self._pb_timer is not None:
            self._pb_timer.cancel()
            self._pb_timer = None

    def _pb_waiting_for_headers(self) -> bool:
        cycle = getattr(self, "cycle", None)
        return cycle is None or bool(getattr(cycle, "response_complete", False))

    def _pb_switched(self) -> bool:
        try:
            return self.transport.get_protocol() is not self  # type: ignore[attr-defined]
        except Exception:
            return False

    def _pb_expire(self) -> None:
        self._pb_timer = None
        transport = getattr(self, "transport", None)
        if transport is None or transport.is_closing() or self._pb_switched():
            return
        if self._pb_waiting_for_headers():
            stats["header_timeouts"] += 1
            _log(self._pb_ip, "slow", f"{self._pb_ip} didn't finish sending a request in {HEADER_TIMEOUT_SEC:.0f} s; closed")
            try:
                from . import sentinel

                if self._pb_ip:
                    sentinel.slowloris_timeout(self._pb_ip)
            except Exception:
                pass
            transport.close()

    def data_received(self, data: bytes) -> None:
        super().data_received(data)  # type: ignore[misc]
        if self._pb_timer is not None and (self._pb_switched() or not self._pb_waiting_for_headers()):
            self._pb_cancel()  # a request is under way (or this is a WebSocket now): its body isn't timed

    def on_response_complete(self) -> None:
        super().on_response_complete()  # type: ignore[misc]
        transport = getattr(self, "transport", None)
        if transport is not None and not transport.is_closing():
            self._pb_arm()  # the next request on this kept-alive connection gets the same limit

    def connection_lost(self, exc: Optional[Exception]) -> None:
        self._pb_cancel()
        if self._pb_ip:
            _untrack(self._pb_ip, getattr(self, "transport", None))
        super().connection_lost(exc)  # type: ignore[misc]


class _WsUntrackMixin:
    """The WebSocket protocol that takes over an upgraded connection frees its slot when it closes."""

    def connection_lost(self, exc: Optional[Exception]) -> None:
        try:
            client = getattr(self, "client", None) or ("", 0)
            _untrack(str(client[0] or ""), getattr(self, "transport", None))
        except Exception:
            pass
        super().connection_lost(exc)  # type: ignore[misc]


_classes: Dict[str, Any] = {}


def protocols() -> Dict[str, Any]:
    """uvicorn.Config keyword arguments: {"http": guarded class, "ws": guarded class} (same implementations uvicorn's
    "auto" picks)."""
    if not _classes:
        from uvicorn.protocols.http.auto import AutoHTTPProtocol
        from uvicorn.protocols.websockets.auto import AutoWebSocketsProtocol

        _classes["http"] = type("PixelBroGuardedHTTP", (_GuardMixin, AutoHTTPProtocol), {})
        if AutoWebSocketsProtocol is not None:
            _classes["ws"] = type("PixelBroGuardedWS", (_WsUntrackMixin, AutoWebSocketsProtocol), {})
    out = {"http": _classes["http"]}
    if "ws" in _classes:
        out["ws"] = _classes["ws"]
    return out


def status() -> Dict[str, Any]:
    return {**stats, "addresses": len(_conns), "open": sum(1 for s in _conns.values() for t in s if not t.is_closing())}
