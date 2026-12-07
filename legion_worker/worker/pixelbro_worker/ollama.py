"""Ollama on this PC: listing, unloading, and the paths the Mac may use through the worker's proxy.

Ollama itself keeps listening on 127.0.0.1 only; the Mac reaches it through /ollama/... on the worker, which checks
the pairing code, allows only the API calls PixelBro needs, and takes the GPU for calls that run a model."""

import json
import logging
from typing import Any, Dict, List

import httpx

from . import config

log = logging.getLogger("pixelbro_worker")

# What the Mac may call. Deleting, copying, creating or pushing models is left to the PC's owner.
ALLOWED_PATHS = {"api/chat", "api/generate", "api/embed", "api/embeddings", "api/show", "api/tags", "api/ps",
                 "api/version", "api/pull"}
GPU_PATHS = {"api/chat", "api/generate", "api/embed", "api/embeddings"}


def base() -> str:
    return str(config.load().get("ollama_url") or "http://127.0.0.1:11434").rstrip("/")


def is_unload(path: str, body: bytes) -> bool:
    """`/api/generate` with keep_alive 0 and no prompt only frees memory: it needn't wait for the GPU."""
    if path != "api/generate" or not body:
        return False
    try:
        data = json.loads(body)
    except ValueError:
        return False
    return str(data.get("keep_alive")) in ("0", "0s", "0m") and not data.get("prompt")


async def tags() -> List[Dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=4.0) as c:
            r = await c.get(f"{base()}/api/tags")
        return [{"name": m.get("name"), "size_gb": round((m.get("size") or 0) / 1024**3, 1)}
                for m in (r.json().get("models") or [])] if r.status_code == 200 else []
    except Exception:
        return []


async def loaded() -> List[Dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=3.0) as c:
            r = await c.get(f"{base()}/api/ps")
        return r.json().get("models") or [] if r.status_code == 200 else []
    except Exception:
        return []


async def running() -> bool:
    try:
        async with httpx.AsyncClient(timeout=3.0) as c:
            r = await c.get(f"{base()}/api/version")
        return r.status_code == 200
    except Exception:
        return False


async def unload_all() -> None:
    models = await loaded()
    if not models:
        return
    async with httpx.AsyncClient(timeout=15.0) as c:
        for m in models:
            try:
                await c.post(f"{base()}/api/generate", json={"model": m.get("name") or m.get("model"), "keep_alive": 0})
            except Exception:
                pass
    log.info("unloaded %d Ollama model(s) to free the GPU", len(models))
