"""
PixelBro server entry point (used by start_pixelbro.sh).

One process, listeners that share all application state:
  - 127.0.0.1:6969  plain HTTP, reachable only from this Mac (the Host's own browser)
  - <LAN IP>:6969   HTTPS for every remote device (Let's Encrypt cert for the DuckDNS name when
                    issued, otherwise the PixelBro CA cert); router forwards TCP 6969 here
  - 0.0.0.0:80/443  redirect-only listeners, so typing just the domain in a browser lands on
                    https://<domain>:6969 (router forwards TCP 80 and 443 here). They never serve the app.

If the LAN or public IP changes, the certificate is re-issued and the process exits so the
supervisor loop in start_pixelbro.sh restarts it on the new addresses.
"""

import asyncio
import contextlib
import logging
import os
import signal
import socket
import time
from typing import List

import uvicorn

from . import conn_guard, public_cert, tls

PORT = int(os.environ.get("PIXELBRO_PORT", "6969"))
REDIRECTS_ENABLED = os.environ.get("PIXELBRO_REDIRECTS", "1") != "0"  # 0 = skip 80/443 (e.g. a test instance)
CERT_CHECK_INTERVAL_SEC = 15 * 60
LAN_CHECK_INTERVAL_SEC = 30
DUCKDNS_UPDATE_INTERVAL_SEC = 5 * 60
RENEW_CHECK_INTERVAL_SEC = 12 * 3600

# Same hardening as the old uvicorn CLI flags: tiny WebSocket frames, no server banner,
# short keep-alive, bounded HTTP header size.
_COMMON = dict(
    ws_max_size=65536,
    server_header=False,
    timeout_keep_alive=10,
    h11_max_incomplete_event_size=16384,
    log_level="info",
    timeout_graceful_shutdown=5,  # restarts must never hang on a lingering keep-alive / WebSocket
)

log = logging.getLogger("pixelbro.serve")


TLS_ALERT_LOG = tls.PROJECT_ROOT / "logs" / "tls_alerts.log"
_ALERT_NAMES = {
    0: "close_notify", 10: "unexpected_message", 20: "bad_record_mac", 40: "handshake_failure",
    42: "bad_certificate", 43: "unsupported_certificate", 44: "certificate_revoked",
    45: "certificate_expired", 46: "certificate_unknown", 47: "illegal_parameter", 48: "unknown_ca",
    49: "access_denied", 50: "decode_error", 51: "decrypt_error", 70: "protocol_version",
    71: "insufficient_security", 80: "internal_error", 90: "user_canceled", 112: "unrecognized_name",
}


def _log_client_tls_alerts(ctx) -> None:
    """Records alerts that clients send during the TLS handshake (e.g. a phone rejecting the certificate)."""
    TLS_ALERT_LOG.parent.mkdir(exist_ok=True)

    def cb(conn, direction, version, content_type, msg_type, data):
        try:
            if direction == "read" and int(content_type) == 21 and len(data) >= 2 and data[1] != 0:
                name = _ALERT_NAMES.get(data[1], f"alert_{data[1]}")
                with open(TLS_ALERT_LOG, "a") as fh:
                    fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} client sent TLS alert: {name} ({version})\n")
        except Exception:
            pass

    ctx._msg_callback = cb


def _domain_redirect_app(domain: str, port: int):
    """ASGI app that 301-redirects every request to https://<domain>:<port><same path>.
    The target host is fixed (never taken from the request), so it can't be used as an open redirect."""

    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        # The security sentinel watches these ports too: scanners mostly knock here (backend/sentinel.py)
        peer = ((scope.get("client") or ("", 0))[0] or "")
        try:
            from . import sentinel

            hdrs = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
            if sentinel.blocked(peer, scope.get("method", "GET"), scope.get("path") or "/", hdrs.get("user-agent", "")):
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-length", b"0"), (b"connection", b"close")]})
                await send({"type": "http.response.body", "body": b""})
                return
            sentinel.observe(peer, 301, scope.get("method", "GET"), (scope.get("path") or "/"), hdrs.get("user-agent", ""),
                             has_cookie="pixelbro_device_token=" in hdrs.get("cookie", ""), listener="redirect", headers=hdrs)
        except Exception:
            pass
        path = (scope.get("raw_path") or b"/").decode("latin-1")
        if not path.startswith("/") or path.startswith("//"):
            path = "/"
        query = (scope.get("query_string") or b"").decode("latin-1")
        location = f"https://{domain}:{port}{path}" + (f"?{query}" if query else "")
        headers = [
            (b"location", location.encode("latin-1")),
            (b"cache-control", b"no-store"),
            (b"content-length", b"0"),
            # Same hardening as the app itself, even though the body is empty
            (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"),
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"no-referrer"),
            (b"cross-origin-opener-policy", b"same-origin"),
            (b"cross-origin-resource-policy", b"same-origin"),
            (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), interest-cohort=()"),
        ]
        if scope.get("scheme") == "https":  # browsers ignore HSTS sent over plain HTTP
            headers.append((b"strict-transport-security", b"max-age=31536000"))
        await send({"type": "http.response.start", "status": 301, "headers": headers})
        await send({"type": "http.response.body", "body": b""})

    return app


class _Server(uvicorn.Server):
    """Signals are handled once for both listeners (see main), not per server."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


def _lan_listener_alive(ip: str) -> bool:
    try:
        with socket.create_connection((ip, PORT), timeout=3):
            return True
    except OSError:
        return False


async def _watch_addresses(servers: List[_Server], lan_ip: str, using_public_cert: bool) -> None:
    """
    Every LAN_CHECK_INTERVAL_SEC: restart all listeners (the supervisor relaunches us) if the LAN address
    changed, or if the remote-device listener isn't actually accepting connections, e.g. it came up while
    the router was mid-change and the address wasn't usable yet. Certificate checks run less often.
    """
    elapsed = 0
    misses = 0
    while True:
        await asyncio.sleep(LAN_CHECK_INTERVAL_SEC)
        elapsed += LAN_CHECK_INTERVAL_SEC
        try:
            new_lan = tls.current_lan_ip()
            if new_lan != "127.0.0.1" and new_lan == lan_ip:
                alive = await asyncio.to_thread(_lan_listener_alive, lan_ip)
                misses = 0 if alive else misses + 1
                if misses >= 2:  # two checks in a row, so a momentary blip doesn't bounce everyone
                    log.warning("Remote-device listener on %s:%s isn't answering; restarting listeners.", lan_ip, PORT)
                    for s in servers:
                        s.should_exit = True
                    return
            elif new_lan != lan_ip and new_lan != "127.0.0.1":
                log.warning("LAN address changed (%s -> %s); restarting listeners.", lan_ip, new_lan)
                for s in servers:
                    s.should_exit = True
                return
            if elapsed < CERT_CHECK_INTERVAL_SEC:
                continue
            elapsed = 0
            if using_public_cert:
                continue  # the domain certificate doesn't depend on IPs
            public_ip = await asyncio.to_thread(tls.current_public_ip)
            names = tls.desired_names(new_lan, public_ip or tls._read_meta().get("public_ip", ""))
            if new_lan != lan_ip or tls.server_cert_needs_renewal(names):
                await asyncio.to_thread(tls.ensure_server_cert, new_lan, public_ip or None)
                log.warning("Network address changed (%s -> %s); restarting listeners with a new certificate.", lan_ip, new_lan)
                for s in servers:
                    s.should_exit = True
                return
        except Exception as exc:  # keep serving on transient failures
            log.warning("Certificate check failed: %s", exc)


async def _keep_duckdns_current() -> None:
    """Keeps <name>.duckdns.org pointed at the home IP (Comcast can change it at any time)."""
    while True:
        await asyncio.to_thread(public_cert.update_ip)
        await asyncio.sleep(DUCKDNS_UPDATE_INTERVAL_SEC)


async def _renew_public_cert(tls_configs: List["uvicorn.Config"]) -> None:
    """Twice a day: let certbot renew if due, then hot-swap the certificate for new connections."""
    while True:
        await asyncio.sleep(RENEW_CHECK_INTERVAL_SEC)
        try:
            chain, key = public_cert.live_paths()
            before = chain.stat().st_mtime if chain.exists() else 0
            await asyncio.to_thread(public_cert.renew)
            if chain.exists() and chain.stat().st_mtime != before:
                for cfg in tls_configs:
                    if getattr(cfg, "loaded", False) and cfg.ssl is not None:
                        cfg.ssl.load_cert_chain(str(chain), str(key))
                log.warning("Renewed Let's Encrypt certificate loaded.")
        except Exception as exc:
            log.warning("Certificate renewal check failed: %s", exc)


async def main() -> None:
    lan_ip = tls.current_lan_ip()
    # A publicly trusted Let's Encrypt certificate (DuckDNS name) takes over when one has been issued. Only without
    # one is the local PixelBro CA used (and created): a CA key that isn't needed shouldn't exist on this Mac.
    domain = public_cert.configured_domain()
    using_public_cert = public_cert.has_certificate()
    if using_public_cert:
        names = tls.desired_names(lan_ip, "")
    else:
        names = await asyncio.to_thread(tls.ensure_server_cert, lan_ip, None)
    if using_public_cert:
        cert_file, key_file = (str(p) for p in public_cert.live_paths())
    else:
        cert_file, key_file = str(tls.SERVER_CERT), str(tls.SERVER_KEY)
    tls_config = None
    redirect_tls_config = None

    from .main import app  # imported after certificates exist

    servers = [_Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, lifespan="on", **_COMMON))]
    if lan_ip and lan_ip != "127.0.0.1":
        tls_config = uvicorn.Config(
            app,
            host=lan_ip,
            port=PORT,
            lifespan="off",  # startup/shutdown hooks already run on the loopback listener
            ssl_keyfile=key_file,
            ssl_certfile=cert_file,
            # uvicorn's default ("TLSv1") only offers legacy CBC/SHA-1 suites; use modern AEAD suites.
            ssl_ciphers="ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305",
            limit_concurrency=256,  # internet-facing: bound simultaneous connections
            **conn_guard.protocols(),  # header time limit + per-address connection cap (backend/conn_guard.py)
            **_COMMON,
        )
        tls_config.load()
        _log_client_tls_alerts(tls_config.ssl)
        servers.append(_Server(tls_config))

    # The brain on a VPS (backend/cluster.py): a listener on its Tailscale address for the Mac node, which forwards
    # the Mac's own browser here as the Host (signed per request). Plain HTTP inside the WireGuard tunnel; nothing on
    # the internet can reach this address.
    from . import cluster

    if cluster.is_brain():
        ts_ip = ""
        for _ in range(30):  # tailscaled may still be coming up at boot
            ts_ip = await asyncio.to_thread(cluster.tailnet_ip)
            if ts_ip:
                break
            await asyncio.sleep(2)
        if ts_ip and ts_ip != lan_ip:
            servers.append(_Server(uvicorn.Config(app, host=ts_ip, port=PORT, lifespan="off", limit_concurrency=128,
                                                  **conn_guard.protocols(), **_COMMON)))
            print(f"  Mac node link:    http://{ts_ip}:{PORT}  (tailnet only)")
        else:
            print("  WARNING: Tailscale isn't up, so the Mac can't reach this server as the Host.", flush=True)

    # Bare-domain redirects (macOS lets regular apps bind ports below 1024 only on 0.0.0.0).
    redirects_on = False
    if using_public_cert and domain and REDIRECTS_ENABLED:
        redirect_app = _domain_redirect_app(domain, PORT)
        redirect_common = dict(
            lifespan="off", server_header=False, timeout_keep_alive=5, log_level="warning",
            limit_concurrency=64, h11_max_incomplete_event_size=8192, timeout_graceful_shutdown=5,
            **conn_guard.protocols(),
        )
        servers.append(_Server(uvicorn.Config(redirect_app, host="0.0.0.0", port=80, **redirect_common)))
        redirect_tls_config = uvicorn.Config(
            redirect_app, host="0.0.0.0", port=443, ssl_certfile=cert_file, ssl_keyfile=key_file,
            ssl_ciphers="ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305",
            **redirect_common,
        )
        servers.append(_Server(redirect_tls_config))
        redirects_on = True

    print("========================================================")
    print("  PixelBro // secure listeners")
    print(f"  Host (this Mac):  http://127.0.0.1:{PORT}")
    if len(servers) > 1 and using_public_cert:
        print(f"  Remote devices:   https://{domain}:{PORT}   (Let's Encrypt, trusted everywhere)")
        if redirects_on:
            print(f"  Typing {domain} (ports 80/443) redirects to https://{domain}:{PORT}")
    elif len(servers) > 1:
        print(f"  Remote devices:   https://{lan_ip}:{PORT}")
        for ip in names["ips"]:
            if ip not in ("127.0.0.1", lan_ip):
                print(f"  Public:           https://{ip}:{PORT}")
        print(f"  Certificate CA fingerprint: {tls.ca_fingerprint()}")
    print("========================================================", flush=True)

    loop = asyncio.get_running_loop()

    def _stop() -> None:
        for s in servers:
            if s.should_exit:
                s.force_exit = True
            s.should_exit = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, _stop)

    background = [asyncio.create_task(_watch_addresses(servers, lan_ip, using_public_cert))]
    if public_cert.is_ready():
        background.append(asyncio.create_task(_keep_duckdns_current()))
    if using_public_cert and tls_config is not None:
        background.append(
            asyncio.create_task(_renew_public_cert([c for c in (tls_config, redirect_tls_config) if c is not None]))
        )
    try:
        await asyncio.gather(*(s.serve() for s in servers))
    finally:
        for task in background:
            task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
