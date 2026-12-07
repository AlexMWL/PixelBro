"""Streaming HTTP client for PixelBro Brain's `/api/v1/assistant/turn` endpoint."""

from __future__ import annotations

import json
import logging
import threading
from typing import Any, Dict, Iterator, Optional

import httpx

from . import auth, config

log = logging.getLogger("pixelbro_voice.client")

_TRANSIENT_ERRORS = (httpx.RemoteProtocolError, httpx.ReadError, httpx.ConnectError, httpx.WriteError)


class PixelBroClient:
    """Talks to the PixelBro Brain (VPS or Mac Host proxy) over HTTPS/Tailscale with native
    PixelBro rolling cookie + ECDSA P-256 key-login auto-refresh and stale-socket recovery."""

    def __init__(self, cfg: Dict[str, Any]) -> None:
        self.server_url = str(cfg.get("server_url") or config.DEFAULT_CONFIG["server_url"]).rstrip("/")
        self.device_id = str(cfg.get("device_id") or "")
        self.context_ref = str(cfg.get("context_ref") or "voice")
        self.verify_tls = bool(cfg.get("verify_tls", True))
        self._is_local = auth.is_local_host_url(self.server_url)
        self._cookie = auth.load_cookie()
        self._lock = threading.Lock()
        self._client = self._make_client()

    def _make_client(self) -> httpx.Client:
        c = httpx.Client(
            base_url=self.server_url,
            verify=self.verify_tls,
            timeout=httpx.Timeout(connect=10.0, read=120.0, write=15.0, pool=10.0),
            headers={"User-Agent": auth.USER_AGENT},
        )
        if self._cookie:
            c.cookies.set(auth.COOKIE_NAME, self._cookie)
        return c

    def _reset_client(self) -> None:
        with self._lock:
            old = self._client
            self._client = self._make_client()
        try:
            old.close()
        except Exception:
            pass

    def close(self) -> None:
        with self._lock:
            c = self._client
        try:
            c.close()
        except Exception:
            pass

    def _sync_cookie(self, resp: httpx.Response) -> None:
        new_cookie = auth.extract_cookie_from_response(resp)
        if new_cookie and new_cookie != self._cookie:
            with self._lock:
                self._cookie = new_cookie
                self._client.cookies.set(auth.COOKIE_NAME, new_cookie)
            auth.save_cookie(new_cookie)

    def _ensure_auth(self, force_relogin: bool = False) -> None:
        if self._is_local:
            return
        with self._lock:
            if not force_relogin and self._cookie:
                return
            if not self.device_id:
                raise RuntimeError(
                    "Voice node is not paired with PixelBro yet. "
                    "Run: python -m pixelbro_voice pair --code <8-CHAR-CODE>"
                )
            log.info("Refreshing PixelBro device session via ECDSA P-256 key-login...")
            self._cookie = auth.key_login(self._client, self.device_id)
            self._client.cookies.set(auth.COOKIE_NAME, self._cookie)

    def check_session(self) -> Dict[str, Any]:
        """Verifies connectivity and authentication with `/api/v1/session-context`."""
        self._ensure_auth()
        try:
            resp = self._client.get("/api/v1/session-context")
        except _TRANSIENT_ERRORS:
            self._reset_client()
            resp = self._client.get("/api/v1/session-context")
        self._sync_cookie(resp)
        data = resp.json()
        if not data.get("authenticated") and not self._is_local and self.device_id:
            self._ensure_auth(force_relogin=True)
            resp = self._client.get("/api/v1/session-context")
            self._sync_cookie(resp)
            data = resp.json()
        return data

    def warm(self, context_ref: Optional[str] = None) -> None:
        """Asks the Brain to pre-warm Ollama's model and KV cache for the voice thread."""
        try:
            self._ensure_auth()
            # Use a tiny dedicated short-timeout call so warmup never contends with an active stream
            headers = {"User-Agent": auth.USER_AGENT}
            cookies = {auth.COOKIE_NAME: self._cookie} if self._cookie else {}
            with httpx.Client(base_url=self.server_url, verify=self.verify_tls, timeout=5.0, headers=headers, cookies=cookies) as tmp:
                resp = tmp.post(
                    "/api/v1/assistant/warm",
                    json={"source": "lenovo_voice", "context_ref": context_ref or self.context_ref},
                )
                self._sync_cookie(resp)
        except Exception as exc:
            log.debug("Brain warmup skipped: %s", exc)

    def stream_turn(
        self,
        text: str,
        *,
        source: str = "lenovo_voice",
        mode: str = "voice",
        context_ref: Optional[str] = None,
        detach_heavy: bool = True,
        images: Optional[list] = None,
    ) -> Iterator[Dict[str, Any]]:
        """Streams NDJSON turn events (`started`, `sentence`, `accepted`, `abort`, `done`, `error`)
        from `POST /api/v1/assistant/turn`. Recovers automatically from stale keep-alive sockets
        and expired session cookies."""
        self._ensure_auth()
        payload: Dict[str, Any] = {
            "text": text,
            "source": source,
            "mode": mode,
            "context_ref": context_ref or self.context_ref,
            "detach_heavy": detach_heavy,
            "stream": True,
        }
        if images:
            payload["images"] = images

        for attempt in range(2):
            yielded = False
            try:
                with self._client.stream("POST", "/api/v1/assistant/turn", json=payload) as resp:
                    self._sync_cookie(resp)
                    if resp.status_code == 401 and attempt == 0 and not self._is_local and self.device_id:
                        self._ensure_auth(force_relogin=True)
                        continue
                    if resp.status_code != 200:
                        body = resp.read().decode("utf-8", errors="replace")[:300]
                        raise RuntimeError(f"Brain returned {resp.status_code}: {body}")
                    for line in resp.iter_lines():
                        raw = line.strip()
                        if not raw:
                            continue
                        try:
                            ev = json.loads(raw)
                        except json.JSONDecodeError:
                            log.debug("Ignoring malformed NDJSON line: %r", raw[:120])
                            continue
                        yielded = True
                        yield ev
                    return
            except _TRANSIENT_ERRORS as exc:
                if attempt == 0 and not yielded:
                    log.warning("Transient HTTP connection error (%s); resetting connection and retrying once.", exc)
                    self._reset_client()
                    continue
                raise
