"""
The brain's own language model: Qwen3 4B Instruct (Q4 GGUF) through llama.cpp, on the server's CPU, always loaded.

It does PixelBro's background thinking so the Mac's GPU is left for replies, pictures, songs and video:
  - keeping every person's dossier up to date from their chats (backend/dossier_keeper.py),
  - the running summaries of long chats (orchestrator._refresh_chat_summary),
  - the reply optimizer (backend/optimizer.py).
It never writes a reply to anyone.

One request at a time (a 4B model on 4 CPU threads), served by priority: chat summaries (a warm-up is waiting on
them) before dossier updates before optimizer passes. A dead server is restarted on the next request.
Files: vendor/llm/bin/llama-server (llama.cpp b12193), vendor/llm/models/*.gguf (downloaded 2026-11-22 with the
user's OK). Off the brain (no files), `available()` is False and callers use the Mac's main model as before.
"""
import asyncio
import heapq
import itertools
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

ROOT = Path(__file__).resolve().parent.parent
LLM_DIR = ROOT / "vendor" / "llm"
SERVER_BIN = LLM_DIR / "bin" / "llama-server"
# The uncensored (abliterated) build when it's installed, else the original
_MODELS = (LLM_DIR / "models" / "huihui-qwen3-4b-instruct-2507-abliterated-q4_k_m.gguf",
           LLM_DIR / "models" / "qwen3-4b-instruct-2507-q4_k_m.gguf")
MODEL = next((m for m in _MODELS if m.exists()), _MODELS[-1])
PORT = int(os.environ.get("PIXELBRO_SERVER_LLM_PORT", "8091"))
BASE = f"http://127.0.0.1:{PORT}"
LOG = ROOT / "logs" / "server_llm.log"
THREADS = int(os.environ.get("PIXELBRO_SERVER_LLM_THREADS", "4"))  # of 6 cores: the web server stays snappy
CTX = int(os.environ.get("PIXELBRO_SERVER_LLM_CTX", "12288"))  # ~4.5 GB with the model; dossier batches fit
MODEL_NAME = "Qwen3 4B Instruct abliterated (server)" if "abliterated" in MODEL.name else "Qwen3 4B Instruct (server)"

HIGH, NORMAL, LOW = 0, 1, 2  # summaries, dossiers, optimizer

_proc: Optional[subprocess.Popen] = None
_start_lock = asyncio.Lock()
_busy = False
_queue: List[Any] = []
_seq = itertools.count()
_stats: Dict[str, Any] = {"requests": 0, "busy_sec": 0.0, "started_at": 0.0, "last_error": "", "current": ""}


def available() -> bool:
    return SERVER_BIN.exists() and MODEL.exists()


async def _alive() -> bool:
    try:
        async with httpx.AsyncClient(timeout=3.0) as c:
            return (await c.get(f"{BASE}/health")).status_code == 200
    except Exception:
        return False


async def ensure_running() -> bool:
    """Starts llama-server if it isn't up (and keeps it up: it is never stopped while the brain runs)."""
    global _proc
    if not available():
        return False
    async with _start_lock:
        if _proc and _proc.poll() is None and await _alive():
            return True
        if _proc and _proc.poll() is None:
            _proc.kill()
        LOG.parent.mkdir(exist_ok=True)
        log = open(LOG, "a")
        log.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} starting llama-server =====\n")
        log.flush()
        nice = shutil.which("nice")
        cmd = ([nice, "-n", "10"] if nice else []) + [
            str(SERVER_BIN), "-m", str(MODEL), "--host", "127.0.0.1", "--port", str(PORT), "-t", str(THREADS),
            "-c", str(CTX), "--no-webui", "-np", "1",
        ]  # loopback only; nothing else on the server talks to it
        env = {**os.environ, "LD_LIBRARY_PATH": f"{SERVER_BIN.parent}:{os.environ.get('LD_LIBRARY_PATH', '')}"}
        _proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=str(SERVER_BIN.parent), env=env,
                                 start_new_session=True)
        for _ in range(180):
            await asyncio.sleep(1)
            if _proc.poll() is not None:
                _stats["last_error"] = f"llama-server exited ({_proc.returncode}); see logs/{LOG.name}"
                return False
            if await _alive():
                _stats["started_at"] = time.time()
                print(f"[server_llm] {MODEL.name} loaded on {THREADS} threads, ctx {CTX}", flush=True)
                return True
        return False


async def stop() -> None:
    global _proc
    if _proc and _proc.poll() is None:
        _proc.terminate()
        try:
            await asyncio.wait_for(asyncio.to_thread(_proc.wait), 10)
        except Exception:
            _proc.kill()
    _proc = None


async def keep_alive_loop() -> None:
    """Loads the model at boot and brings it back if it ever dies."""
    while True:
        try:
            if not await _alive():
                await ensure_running()
        except Exception as exc:
            _stats["last_error"] = str(exc)[:200]
        await asyncio.sleep(60)


# ------------------------------------------------------------------ one request at a time, by priority
async def _acquire(priority: int) -> None:
    global _busy
    if not _busy and not _queue:
        _busy = True
        return
    fut = asyncio.get_running_loop().create_future()
    heapq.heappush(_queue, (priority, next(_seq), fut))
    await fut  # _release hands the model over (and _busy stays True)


def _release() -> None:
    global _busy
    while _queue:
        _, _, fut = heapq.heappop(_queue)
        if not fut.done():
            fut.set_result(None)
            return
    _busy = False


def busy() -> bool:
    return _busy


async def ask(system: str, user: str, max_tokens: int = 700, priority: int = NORMAL, json_mode: bool = True,
              temperature: float = 0.3, label: str = "") -> Any:
    """One answer from the server model: a dict when json_mode (empty dict if it wrote no JSON), else text.
    Raises on failure (callers fall back or try again later)."""
    if not await ensure_running():
        raise RuntimeError(_stats["last_error"] or "the server model isn't available")
    await _acquire(priority)
    t0 = time.time()
    _stats["current"] = label
    try:
        body: Dict[str, Any] = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                                "temperature": temperature, "max_tokens": max_tokens}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        async with httpx.AsyncClient(timeout=httpx.Timeout(900.0, connect=5.0)) as c:
            r = await c.post(f"{BASE}/v1/chat/completions", json=body)
        r.raise_for_status()
        text = r.json()["choices"][0]["message"]["content"] or ""
        if not json_mode:
            return text.strip()
        m = re.search(r"\{.*\}", text, re.S)
        return json.loads(m.group(0)) if m else {}
    finally:
        _stats["requests"] += 1
        _stats["busy_sec"] += time.time() - t0
        _stats["current"] = ""
        _release()


def status() -> Dict[str, Any]:
    return {"available": available(), "running": bool(_proc and _proc.poll() is None), "model": MODEL_NAME,
            "file": MODEL.name if MODEL.exists() else "", "threads": THREADS, "ctx": CTX, "busy": _busy,
            "current": _stats["current"], "queued": len(_queue), "requests": _stats["requests"],
            "busy_sec": round(_stats["busy_sec"]), "started_at": _stats["started_at"], "last_error": _stats["last_error"]}
