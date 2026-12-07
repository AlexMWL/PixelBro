"""Optional coordination with the local PixelBro GPU worker (legion_worker on 127.0.0.1:6970).

When the Legion is paused for gaming or actively running a heavy VRAM job (SDXL / ACE-Step),
STT can fall back to CPU int8 so voice chat never causes a VRAM spike or OOM on the 8 GB RTX 5070.
"""

from __future__ import annotations

import logging
import time
from typing import Dict

import httpx

log = logging.getLogger("pixelbro_voice.worker_guard")

_CACHE: Dict[str, tuple] = {}  # url -> (checked_at, prefer_cpu)
_CACHE_TTL_SEC = 3.0


def should_prefer_cpu(status_url: str, timeout: float = 0.25, force: bool = False) -> bool:
    """Returns True if the local legion_worker reports it is paused (gaming) or busy on the GPU.
    Cached briefly (3 s) so continuous wake/VAD doesn't incur a loopback HTTP call per burst."""
    url = (status_url or "").strip()
    if not url:
        return False
    now = time.monotonic()
    if not force:
        cached = _CACHE.get(url)
        if cached and (now - cached[0]) < _CACHE_TTL_SEC:
            return bool(cached[1])
    prefer = False
    try:
        resp = httpx.get(url, timeout=timeout)
        if resp.status_code == 200:
            data = resp.json()
            if data.get("paused"):
                log.info("Local legion_worker is paused (gaming mode); preferring CPU for STT.")
                prefer = True
            elif data.get("busy") or data.get("active_job"):
                log.info("Local legion_worker is running a GPU job; preferring CPU for STT.")
                prefer = True
    except Exception:
        prefer = False
    _CACHE[url] = (now, prefer)
    return prefer


def invalidate_cache() -> None:
    _CACHE.clear()
