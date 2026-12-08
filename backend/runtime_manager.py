"""
Hybrid Local AI Runtime Manager for Apple M1 Pro (32GB Unified Memory).
Manages:
1. Ollama runtime (loading, chat/completion, explicit memory unloading via keep_alive=0, model pulling)
2. llama.cpp (`llama-server`) subprocess runtime with --n-cpu-moe, -ngl, and -ctk/-ctv KV quantization flags
3. Isolated Python Diffusion Worker subprocess (`diffusion_worker.py`)
4. Live Unified Memory & active model telemetry
"""

import asyncio
import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, AsyncGenerator, Callable, Dict, List, Optional

import httpx
import psutil

from .chat_guard import MAX_TOKENS, StopReply
from .database import GENERATED_DIR, get_settings

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_VISION_MODEL = "gemma3:12b"  # reads pictures when the main chat model can't (see vision_slot)
GENERATED_DIR.mkdir(parents=True, exist_ok=True)



def slot_keep_alive(slot_cfg: Dict[str, Any], default_min: int = 30) -> str:
    """The keep-alive a slot asks for on every request. Ollama applies the latest request's value, so one call with
    a shorter value (a classifier, a profile refresh) would quietly unload the model early."""
    try:
        return f"{int(slot_cfg.get('keep_alive_min', default_min))}m"
    except (TypeError, ValueError):
        return f"{default_min}m"


def _advanced_options(slot_cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Ollama sampling options from Models › Advanced (only the ones that are set)."""
    out: Dict[str, Any] = {}
    if slot_cfg.get("top_p"):
        out["top_p"] = float(slot_cfg["top_p"])
    if slot_cfg.get("repeat_penalty"):
        out["repeat_penalty"] = float(slot_cfg["repeat_penalty"])
    if slot_cfg.get("max_tokens"):
        out["num_predict"] = int(slot_cfg["max_tokens"])
    return out


def _token_cap(slot_name: str, json_mode: bool) -> int:
    """A hard limit on any one answer when Models › Advanced sets none. Only `reasoning` gets full long-form
    room; `coding` gets enough room for runnable scripts; `main`, `standby`, and `vision` stay concise."""
    if slot_name == "reasoning":
        return 12000
    if slot_name == "coding":
        return 3000
    return 4000 if json_mode else MAX_TOKENS


class RuntimeManager:
    def __init__(self) -> None:
        self.bus_state: str = "IDLE"
        self.active_slot: str = "none"
        self.active_model_id: str = "none"
        self.last_swap_event: str = "System initialized — Unified Memory ready"
        self.active_foreground_tasks: int = 0
        self.llama_process: Optional[subprocess.Popen] = None
        self.llama_loaded_model: Optional[str] = None
        self.telemetry_listeners: List[Callable[[Dict[str, Any]], Any]] = []
        self._vision_capability_cache: Dict[str, bool] = {}
        # Heavy-task coordination: one heavy task (song, image, 14B specialist) at a time. While it has the
        # main model unloaded, `heavy_label` is set and other devices are answered by the standby model.
        self.heavy_lock = asyncio.Lock()
        # slot -> {"count": n, "model_id": ...}: everything running right now (a song AND a standby reply can overlap)
        self._active_slots: Dict[str, Dict[str, Any]] = {}
        self._heavy_depth = 0
        self.heavy_label = ""

    async def emit_state(
        self,
        bus_state: str,
        active_slot: str = "none",
        active_model_id: str = "none",
        event_msg: str = "",
    ) -> None:
        self.bus_state = bus_state
        self.active_slot = active_slot
        self.active_model_id = active_model_id
        if event_msg:
            from .display_text import hide_models

            self.last_swap_event = hide_models(event_msg)  # shown on screens: no model names
        snapshot = await self.get_telemetry()
        for listener in list(self.telemetry_listeners):
            try:
                res = listener(snapshot)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                pass

    def build_llama_cpp_command(self, slot_cfg: Dict[str, Any], port: int = 8089) -> str:
        """
        Builds the exact llama.cpp command using the PDF article's MoE & KV-Cache quantization flags:
        -ngl 99 --n-cpu-moe N -ctk q8_0 -ctv q8_0
        """
        gguf = slot_cfg.get("gguf_path") or f"/path/to/{slot_cfg.get('model_id', 'model')}.gguf"
        ngl = slot_cfg.get("n_gpu_layers", 99)
        ncmoe = slot_cfg.get("n_cpu_moe", 0)
        kv = slot_cfg.get("kv_cache_type", "q8_0")
        ctx = slot_cfg.get("ctx_size", 8192)
        cmd = f"llama-server -m \"{gguf}\" -ngl {ngl}"
        if int(ncmoe) > 0:
            cmd += f" --n-cpu-moe {int(ncmoe)}"
        if kv:
            cmd += f" -ctk {kv} -ctv {kv}"
        cmd += f" -c {ctx} --host 127.0.0.1 --port {port}"
        return cmd

    @staticmethod
    def _ollama() -> tuple:
        """(base URL, httpx client kwargs) of the main Ollama: this Mac's own, or, when this server is the brain on a
        VPS (backend/cluster.py), the Mac node's through its pinned worker API."""
        from . import cluster

        if cluster.is_brain():
            try:
                return cluster.ollama_route()
            except cluster.ClusterError:
                return "http://mac-node-not-connected.invalid", {}
        return get_settings()["memory_management"]["ollama_host"], {}

    async def ensure_ollama_running(self) -> bool:
        from . import cluster

        if cluster.is_brain():
            return await cluster.ollama_ready()
        settings = get_settings()
        host = settings["memory_management"]["ollama_host"]
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                r = await client.get(f"{host}/api/tags")
                if r.status_code == 200:
                    return True
        except Exception:
            pass

        ollama_bin = shutil.which("ollama") or "/usr/local/bin/ollama"
        if Path(ollama_bin).exists():
            try:
                env = os.environ.copy()
                # Enable Flash Attention and Q8_0 KV cache quantization in Ollama!
                env["OLLAMA_FLASH_ATTENTION"] = "1"
                env["OLLAMA_KV_CACHE_TYPE"] = "q8_0"
                subprocess.Popen(
                    [ollama_bin, "serve"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                )
                await asyncio.sleep(1.5)
                async with httpx.AsyncClient(timeout=3.0) as client:
                    r = await client.get(f"{host}/api/tags")
                    return r.status_code == 200
            except Exception:
                return False
        return False

    # ---------------- Bus activity (several slots may be busy at once) ----------------
    _SLOT_PRIORITY = ("video", "music", "diffusion", "coding", "reasoning", "standby", "main")

    async def _slot_start(self, slot: str, model_id: str, event_msg: str) -> None:
        entry = self._active_slots.setdefault(slot, {"count": 0, "model_id": model_id})
        entry["count"] += 1
        entry["model_id"] = model_id
        self.active_foreground_tasks += 1
        await self.emit_state(bus_state=f"RUNNING_{slot.upper()}", active_slot=slot, active_model_id=model_id, event_msg=event_msg)

    async def _slot_end(self, slot: str, done_msg: str) -> None:
        entry = self._active_slots.get(slot)
        if entry:
            entry["count"] -= 1
            if entry["count"] <= 0:
                self._active_slots.pop(slot, None)
        self.active_foreground_tasks = max(0, self.active_foreground_tasks - 1)
        if self.active_foreground_tasks == 0 or not self._active_slots:
            main_id = get_settings().get("models", {}).get("main", {}).get("model_id", "main")
            await self.emit_state(bus_state="MAIN_READY", active_slot="main", active_model_id=main_id, event_msg=done_msg)
            return
        # Something else is still running (e.g. the song a standby reply overlapped with): show that, not "ready".
        remaining = next((s for s in self._SLOT_PRIORITY if s in self._active_slots), next(iter(self._active_slots)))
        await self.emit_state(
            bus_state=f"RUNNING_{remaining.upper()}",
            active_slot=remaining,
            active_model_id=self._active_slots[remaining]["model_id"],
            event_msg=done_msg,
        )

    def active_slots(self) -> List[str]:
        return [s for s in self._SLOT_PRIORITY if s in self._active_slots] + [
            s for s in self._active_slots if s not in self._SLOT_PRIORITY
        ]

    # ---------------- Heavy tasks & standby model ----------------
    def heavy_task_running(self) -> bool:
        return self._heavy_depth > 0

    def begin_heavy(self, label: str) -> None:
        self._heavy_depth += 1
        self.heavy_label = label

    def end_heavy(self) -> None:
        self._heavy_depth = max(0, self._heavy_depth - 1)
        if self._heavy_depth == 0:
            self.heavy_label = ""

    async def standby_memory_check(self, slot_cfg: Dict[str, Any]) -> Dict[str, Any]:
        """
        Whether the standby model fits in the memory left free right now. The estimate is the model file
        size plus ~20% for the KV cache/runtime, plus a 1 GB safety margin for macOS.
        """
        model_id = slot_cfg.get("model_id", "")
        needed_bytes = 6 * 1024 ** 3  # conservative fallback when the size is unknown
        loaded = {m.get("name") for m in await self.list_loaded_ollama_models()}
        if model_id in loaded:
            return {"ok": True, "model_id": model_id, "already_loaded": True}
        for m in await self.list_installed_ollama_models():
            if m.get("name") == model_id and m.get("size"):
                needed_bytes = int(m["size"] * 1.2)
                break
        available = psutil.virtual_memory().available
        return {
            "ok": available >= needed_bytes + 1024 ** 3,
            "model_id": model_id,
            "needed_gb": round(needed_bytes / 1024 ** 3, 1),
            "available_gb": round(available / 1024 ** 3, 1),
        }

    async def list_installed_ollama_models(self) -> List[Dict[str, Any]]:
        host, okw = self._ollama()
        await self.ensure_ollama_running()
        try:
            async with httpx.AsyncClient(timeout=4.0, **okw) as client:
                r = await client.get(f"{host}/api/tags")
                if r.status_code == 200:
                    data = r.json()
                    return data.get("models", [])
        except Exception:
            pass
        return []

    async def list_loaded_ollama_models(self) -> List[Dict[str, Any]]:
        host, okw = self._ollama()
        try:
            async with httpx.AsyncClient(timeout=2.5, **okw) as client:
                r = await client.get(f"{host}/api/ps")
                if r.status_code == 200:
                    return r.json().get("models", [])
        except Exception:
            pass
        return []

    async def unload_model(self, slot_name: str, slot_cfg: Dict[str, Any]) -> Dict[str, Any]:
        """
        Explicitly unloads a model from the M1 Pro's 32GB Unified Memory.
        - For Ollama: sends `keep_alive: 0` to `/api/generate`
        - For llama.cpp: terminates the `llama-server` subprocess
        """
        provider = slot_cfg.get("provider", "ollama")
        model_id = slot_cfg.get("model_id", "")
        host, okw = self._ollama()

        await self.emit_state(
            bus_state=f"UNLOADING_{slot_name.upper()}",
            active_slot=slot_name,
            active_model_id=model_id,
            event_msg=f"Unloading {slot_name.capitalize()} Model...",
        )

        t0 = time.time()
        if provider == "ollama":
            try:
                async with httpx.AsyncClient(timeout=10.0, **okw) as client:
                    await client.post(
                        f"{host}/api/generate",
                        json={"model": model_id, "prompt": "", "keep_alive": 0},
                    )
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        elif provider == "llama_cpp":
            if self.llama_process and self.llama_process.poll() is None:
                self.llama_process.terminate()
                try:
                    self.llama_process.wait(timeout=4)
                except Exception:
                    self.llama_process.kill()
                self.llama_process = None
                self.llama_loaded_model = None

        elapsed = round(time.time() - t0, 2)
        await self.emit_state(
            bus_state="IDLE",
            active_slot="none",
            active_model_id="none",
            event_msg=f"Unloaded {slot_name.capitalize()} Model in {elapsed}s",
        )
        return {"ok": True, "elapsed_sec": elapsed}

    async def preload_model(self, slot_name: str, slot_cfg: Dict[str, Any]) -> Dict[str, Any]:
        """
        Warms/loads a model into Unified Memory (e.g. reloading the Main Model after a specialist finishes).
        """
        provider = slot_cfg.get("provider", "ollama")
        model_id = slot_cfg.get("model_id", "")
        settings = get_settings()
        host, okw = self._ollama()
        keep_alive = (
            slot_keep_alive(slot_cfg)
            if "keep_alive_min" in slot_cfg
            else settings["memory_management"].get("main_keep_alive", "30m")
        )

        await self.emit_state(
            bus_state=f"LOADING_{slot_name.upper()}",
            active_slot=slot_name,
            active_model_id=model_id,
            event_msg=f"Loading {slot_name.capitalize()} Model...",
        )
        t0 = time.time()

        if provider == "ollama":
            await self.ensure_ollama_running()
            try:
                async with httpx.AsyncClient(timeout=35.0, **okw) as client:
                    # Same num_ctx as every chat request: without it Ollama loads its default context (32k here)
                    # and the next chat has to load the model all over again.
                    r = await client.post(
                        f"{host}/api/generate",
                        json={
                            "model": model_id,
                            "prompt": "",
                            "keep_alive": keep_alive,
                            "options": {"num_ctx": int(slot_cfg.get("ctx_size", 8192))},
                        },
                    )
                    if r.status_code != 200:
                        err_text = r.text
                        return {"ok": False, "error": f"Ollama HTTP {r.status_code}: {err_text}"}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        elif provider == "llama_cpp":
            res = await self._ensure_llama_cpp_server(slot_cfg)
            if not res.get("ok"):
                return res

        elapsed = round(time.time() - t0, 2)
        await self.emit_state(
            bus_state="MAIN_READY" if slot_name == "main" else f"{slot_name.upper()}_READY",
            active_slot=slot_name,
            active_model_id=model_id,
            event_msg=f"{slot_name.capitalize()} Model ready ({elapsed}s)",
        )
        return {"ok": True, "elapsed_sec": elapsed}

    async def _ensure_llama_cpp_server(self, slot_cfg: Dict[str, Any]) -> Dict[str, Any]:
        settings = get_settings()
        llama_bin = shutil.which(settings["memory_management"].get("llama_server_bin", "llama-server"))
        if not llama_bin:
            for candidate in ["/opt/homebrew/bin/llama-server", "/usr/local/bin/llama-server"]:
                if Path(candidate).exists():
                    llama_bin = candidate
                    break
        if not llama_bin:
            return {
                "ok": False,
                "error_type": "MissingLlamaCppBinary",
                "error": (
                    "The `llama-server` binary (llama.cpp) was not found on your Mac. "
                    "Install it via Homebrew with `brew install llama.cpp` or switch this model slot's "
                    "provider to 'ollama' in Settings -> Models."
                ),
            }

        gguf_path = slot_cfg.get("gguf_path", "").strip()
        if not gguf_path or not Path(gguf_path).exists():
            return {
                "ok": False,
                "error_type": "MissingGGUFFile",
                "error": (
                    f"GGUF model file not found at '{gguf_path or '(empty path)'}'. "
                    "When using the llama.cpp provider, specify a valid local `.gguf` file path in Settings -> Models."
                ),
            }

        port = int(settings["memory_management"].get("llama_server_port", 8089))
        if self.llama_process and self.llama_process.poll() is None:
            if self.llama_loaded_model == gguf_path:
                return {"ok": True}
            self.llama_process.terminate()
            self.llama_process.wait(timeout=3)

        cmd = [
            llama_bin,
            "-m",
            gguf_path,
            "-ngl",
            str(slot_cfg.get("n_gpu_layers", 99)),
            "-c",
            str(slot_cfg.get("ctx_size", 8192)),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ]
        ncmoe = int(slot_cfg.get("n_cpu_moe", 0))
        if ncmoe > 0:
            cmd.extend(["--n-cpu-moe", str(ncmoe)])
        kv = slot_cfg.get("kv_cache_type", "q8_0")
        if kv:
            cmd.extend(["-ctk", kv, "-ctv", kv])

        try:
            self.llama_process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
            self.llama_loaded_model = gguf_path
            # Wait up to 15s for health endpoint
            async with httpx.AsyncClient(timeout=2.0) as client:
                for _ in range(30):
                    if self.llama_process.poll() is not None:
                        stderr_out = self.llama_process.stderr.read() if self.llama_process.stderr else ""
                        return {
                            "ok": False,
                            "error_type": "LlamaServerCrash",
                            "error": f"llama-server exited early: {stderr_out[-600:]}",
                        }
                    try:
                        r = await client.get(f"http://127.0.0.1:{port}/health")
                        if r.status_code == 200:
                            return {"ok": True}
                    except Exception:
                        pass
                    await asyncio.sleep(0.5)
            return {"ok": False, "error": "Timed out waiting for llama-server /health on port " + str(port)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    async def generate_chat(
        self,
        slot_name: str,
        slot_cfg: Dict[str, Any],
        messages: List[Dict[str, str]],
        keep_alive: Any = "5m",
        temperature: float = 0.4,
        silent_bus: bool = False,
        on_delta: Optional[Any] = None,
        json_mode: bool = False,
    ) -> Dict[str, Any]:
        """See _generate_chat. When the call works for a job (backend/eta.CURRENT_JOB), the time-left runner is told
        when it starts and ends and counts what it streams, to judge how long the model still needs."""
        from .eta import eta_runner

        try:
            job = eta_runner.call_started(messages, slot_name)
        except Exception:
            job = None
        if job and on_delta is not None:
            inner = on_delta

            async def on_delta(piece: str, full: str) -> None:  # noqa: F811 - counts the chunk, then passes it on
                eta_runner.streamed(job, len(piece))
                await inner(piece, full)
        res: Dict[str, Any] = {}
        try:
            res = await self._generate_chat(slot_name, slot_cfg, messages, keep_alive, temperature, silent_bus,
                                            on_delta, json_mode)
            return res
        finally:
            if job:
                eta_runner.call_ended(job, bool(res.get("ok")))

    async def _generate_chat(
        self,
        slot_name: str,
        slot_cfg: Dict[str, Any],
        messages: List[Dict[str, str]],
        keep_alive: Any = "5m",
        temperature: float = 0.4,
        silent_bus: bool = False,
        on_delta: Optional[Any] = None,
        json_mode: bool = False,
    ) -> Dict[str, Any]:
        """
        Executes a chat completion on the specified model slot (Ollama or llama.cpp).
        If `on_delta` (async callable `(chunk, full_text)`) is given and the provider is Ollama,
        tokens are streamed to it as they are generated. `json_mode` makes Ollama emit valid JSON only.
        Returns `{ "ok": bool, "content": str, "tokens_per_sec": float, "elapsed_sec": float, "error": str }`.
        """
        from . import cluster

        if slot_cfg.get("_server"):
            # The brain's own CPU model (backend/server_llm.py): writing for a job that waits its turn while the
            # Mac is busy. Never streamed or shown as a reply.
            from . import server_llm

            t0 = time.time()
            try:
                sys_txt = "\n\n".join(m["content"] for m in messages if m.get("role") == "system")
                user_txt = "\n\n".join(m["content"] for m in messages if m.get("role") != "system")
                text = await server_llm.ask(sys_txt, user_txt, max_tokens=int(slot_cfg.get("_max_tokens", 1800)),
                                            priority=server_llm.HIGH, json_mode=json_mode, temperature=temperature,
                                            label=f"writing ahead ({slot_name})")
                if json_mode:
                    text = json.dumps(text)
                return {"ok": True, "content": text, "tokens_per_sec": 0.0, "elapsed_sec": round(time.time() - t0, 2), "error": ""}
            except Exception as exc:
                return {"ok": False, "content": "", "error": f"server model: {exc}", "tokens_per_sec": 0.0,
                        "elapsed_sec": round(time.time() - t0, 2)}
        if cluster.is_brain() and not slot_cfg.get("_legion") and not await cluster.online_mac():
            # No Mac is reachable: answer with a worker device's chat model instead (the standby role: smaller
            # model, smaller context), or say plainly that nothing can answer
            from . import legion as _lg

            if await _lg.ready_for("standby"):
                fallback = _lg.slot_cfg("standby", {**slot_cfg})
                print(f"[network] no Mac online: {slot_name} answers on the {_lg.device_name()} ({fallback.get('model_id')})", flush=True)
                slot_cfg = fallback
                keep_alive = slot_keep_alive(fallback, 10)
            else:
                return {"ok": False, "content": "", "error": cluster.NO_DEVICE, "tokens_per_sec": 0.0, "elapsed_sec": 0.0}
        provider = slot_cfg.get("provider", "ollama")
        model_id = slot_cfg.get("model_id", "")
        settings = get_settings()
        host, client_kw = self._ollama()
        main_model_id = settings.get("models", {}).get("main", {}).get("model_id", model_id)
        # A slot marked by legion.slot_cfg runs on the Legion's Ollama, through its worker (pinned TLS + code)
        remote = bool(slot_cfg.get("_legion"))
        if remote:
            from . import legion

            node = legion.cfg_for(slot_cfg.get("_node"))
            host = legion.ollama_base(node)
            client_kw = legion.client_kwargs(node)
        elif cluster.is_brain() and provider == "ollama":
            # A smaller Mac answers with its own tier's model when it doesn't have the configured one
            from . import device_tiers, network

            mac = cluster._mac_sync()
            h = network.cached_health(mac["id"]) if mac else None
            if h:
                job = slot_name if slot_name in ("main", "vision", "coding", "reasoning") else "main"
                own = device_tiers.pick_model(h, job, model_id)
                if own != model_id:
                    print(f"[network] {slot_name} answers on the {mac.get('name') or 'Mac'} with {own} (it doesn't have {model_id})", flush=True)
                    model_id = own

        if not silent_bus:
            where = f" on the {legion.device_name(slot_cfg.get('_node'))}" if remote else ""
            await self._slot_start(slot_name, model_id, f"{slot_name.capitalize()} Model is replying{where}...")

        t0 = time.time()
        try:
            if provider == "ollama":
                if not remote:
                    await self.ensure_ollama_running()
                try:
                    if on_delta is not None:
                        stream_payload = {
                            "model": model_id,
                            "messages": messages,
                            "stream": True,
                            "keep_alive": keep_alive,
                            "options": {
                                "temperature": temperature,
                                "num_ctx": int(slot_cfg.get("ctx_size", 8192)),
                                **_advanced_options(slot_cfg),
                            },
                        }
                        if json_mode:
                            stream_payload["format"] = "json"
                        if not stream_payload["options"].get("num_predict"):
                            stream_payload["options"]["num_predict"] = _token_cap(slot_name, json_mode)
                        full_text = ""
                        final_chunk: Dict[str, Any] = {}
                        stopped: Optional[StopReply] = None
                        async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, read=180.0), **client_kw) as client:
                            async with client.stream("POST", f"{host}/api/chat", json=stream_payload) as r:
                                if r.status_code != 200:
                                    err_body = (await r.aread()).decode("utf-8", "replace")
                                    try:
                                        err_body = json.loads(err_body).get("error", err_body)
                                    except Exception:
                                        pass
                                    return {
                                        "ok": False,
                                        "error_type": f"OllamaHTTP_{r.status_code}",
                                        "error": f"Ollama failed to run model '{model_id}': {err_body}",
                                    }
                                async for line in r.aiter_lines():
                                    if not line.strip():
                                        continue
                                    try:
                                        chunk_obj = json.loads(line)
                                    except Exception:
                                        continue
                                    if chunk_obj.get("error"):
                                        return {
                                            "ok": False,
                                            "error_type": "OllamaStreamError",
                                            "error": f"Ollama failed to run model '{model_id}': {chunk_obj['error']}",
                                        }
                                    piece = (chunk_obj.get("message") or {}).get("content", "")
                                    if piece:
                                        full_text += piece
                                        try:
                                            await on_delta(piece, full_text)
                                        except StopReply as stop:
                                            # The chat guard ended it: leaving the stream closes the connection,
                                            # which stops the model at once
                                            stopped = stop
                                            break
                                        except Exception:
                                            pass
                                    if chunk_obj.get("done"):
                                        final_chunk = chunk_obj
                        if stopped is not None:
                            return {"ok": True, "content": stopped.keep, "stopped": stopped.reason,
                                    "full_length": len(full_text), "tokens_per_sec": 0.0,
                                    "elapsed_sec": round(time.time() - t0, 2), "model_id": model_id}
                        eval_count = final_chunk.get("eval_count", 0)
                        eval_duration_ns = final_chunk.get("eval_duration", 1)
                        tps = round(eval_count / (eval_duration_ns / 1e9), 1) if eval_duration_ns > 0 else 0.0
                        return {
                            "ok": True,
                            "content": full_text,
                            "cut_short": final_chunk.get("done_reason") == "length",
                            "tokens_per_sec": tps,
                            "elapsed_sec": round(time.time() - t0, 2),
                            "model_id": model_id,
                        }
                    async with httpx.AsyncClient(timeout=180.0, **client_kw) as client:
                        payload = {
                            "model": model_id,
                            "messages": messages,
                            "stream": False,
                            "keep_alive": keep_alive,
                            "options": {
                                "temperature": temperature,
                                "num_ctx": int(slot_cfg.get("ctx_size", 8192)),
                                **_advanced_options(slot_cfg),
                            },
                        }
                        if json_mode:
                            payload["format"] = "json"
                        if not payload["options"].get("num_predict"):
                            payload["options"]["num_predict"] = _token_cap(slot_name, json_mode)
                        r = await client.post(f"{host}/api/chat", json=payload)
                        if r.status_code != 200:
                            err_body = r.text
                            try:
                                err_body = r.json().get("error", err_body)
                            except Exception:
                                pass
                            return {
                                "ok": False,
                                "error_type": f"OllamaHTTP_{r.status_code}",
                                "error": f"Ollama failed to run model '{model_id}': {err_body}",
                            }
                        data = r.json()
                        content = data.get("message", {}).get("content", "")
                        eval_count = data.get("eval_count", 0)
                        eval_duration_ns = data.get("eval_duration", 1)
                        tps = round(eval_count / (eval_duration_ns / 1e9), 1) if eval_duration_ns > 0 else 0.0
                        return {
                            "ok": True,
                            "content": content,
                            "cut_short": data.get("done_reason") == "length",
                            "tokens_per_sec": tps,
                            "elapsed_sec": round(time.time() - t0, 2),
                            "model_id": model_id,
                        }
                except Exception as exc:
                    return {
                        "ok": False,
                        "error_type": type(exc).__name__,
                        "error": f"Connection/runtime error communicating with Ollama for '{model_id}': {exc}",
                        **({"legion_unreachable": True} if remote and isinstance(exc, httpx.TransportError) else {}),
                    }

            elif provider == "llama_cpp":
                srv = await self._ensure_llama_cpp_server(slot_cfg)
                if not srv.get("ok"):
                    return srv
                port = int(settings["memory_management"].get("llama_server_port", 8089))
                try:
                    async with httpx.AsyncClient(timeout=180.0) as client:
                        r = await client.post(
                            f"http://127.0.0.1:{port}/v1/chat/completions",
                            json={
                                "messages": messages,
                                "temperature": temperature,
                                "max_tokens": int(slot_cfg.get("max_tokens") or _token_cap(slot_name, json_mode)),
                            },
                        )
                        if r.status_code != 200:
                            return {
                                "ok": False,
                                "error_type": f"LlamaCppHTTP_{r.status_code}",
                                "error": f"llama-server returned HTTP {r.status_code}: {r.text}",
                            }
                        data = r.json()
                        choice = data["choices"][0]
                        content = choice["message"]["content"]
                        elapsed = round(time.time() - t0, 2)
                        usage = data.get("usage", {}).get("completion_tokens", 0)
                        tps = round(usage / max(elapsed, 0.1), 1) if usage else 0.0
                        return {
                            "ok": True,
                            "content": content,
                            "cut_short": choice.get("finish_reason") == "length",
                            "tokens_per_sec": tps,
                            "elapsed_sec": elapsed,
                            "model_id": model_id,
                        }
                except Exception as exc:
                    return {"ok": False, "error_type": type(exc).__name__, "error": str(exc)}

            return {"ok": False, "error": f"Unsupported provider: {provider}"}
        finally:
            if not silent_bus:
                await self._slot_end(
                    slot_name,
                    f"{slot_name.capitalize()} Model reply finished"
                    if slot_name == "standby"
                    else "Main Model standing by",
                )

    async def warm_prompt(self, slot_cfg: Dict[str, Any], messages: List[Dict[str, str]]) -> bool:
        """Reads a chat's prompt into the model's cache ahead of time (1 token generated, nothing shown).
        The next real message then only reads its own new text instead of the whole conversation."""
        if slot_cfg.get("provider", "ollama") != "ollama" or not messages:
            return False
        host, okw = self._ollama()
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(240.0), **okw) as client:
                r = await client.post(
                    f"{host}/api/chat",
                    json={
                        "model": slot_cfg.get("model_id", ""),
                        "messages": messages,
                        "stream": False,
                        "keep_alive": slot_keep_alive(slot_cfg),
                        "options": {"num_ctx": int(slot_cfg.get("ctx_size", 8192)), "num_predict": 1, "temperature": 0},
                    },
                )
                return r.status_code == 200
        except Exception:
            return False

    async def generate_music(self, slot_cfg: Dict[str, Any], caption: str, lyrics: str, duration_sec: int,
                             remote: bool = False) -> Dict[str, Any]:
        """Runs a song through the local ACE-Step server (see backend/music.py), or on the Legion when `remote`,
        with bus telemetry."""
        from .music import music_engine

        model_id = slot_cfg.get("model_id", "acestep-v15-turbo")
        if remote:
            from . import legion

            await self._slot_start("music", model_id, f"Composing a {duration_sec}s song via ACE-Step on the {legion.device_name()}...")
            try:
                res = await legion.generate_music(slot_cfg, caption, lyrics, duration_sec)
                if res.get("ok"):
                    res["model_id"] = model_id
                return res
            finally:
                await self._slot_end("music", "Song complete")
        from . import cluster

        if cluster.is_brain():
            await self._slot_start("music", model_id, f"Composing a {duration_sec}s song via ACE-Step on the {cluster.node_name()}...")
            try:
                res = await cluster.generate_music(slot_cfg, caption, lyrics, duration_sec)
                if res.get("ok"):
                    res["model_id"] = model_id
                return res
            finally:
                await self._slot_end("music", "Song complete")
        await self._slot_start("music", model_id, f"Composing a {duration_sec}s song...")
        try:
            res = await music_engine.generate(caption, lyrics, duration_sec, model_id, options=slot_cfg)
            if res.get("ok"):
                res["model_id"] = model_id
            return res
        finally:
            await self._slot_end("music", "Song complete — Main Model back online")

    async def generate_video(
        self, slot_cfg: Dict[str, Any], prompt: str, duration_sec: int, on_preview: Optional[Callable[[str], Any]] = None,
        **shot: Any,
    ) -> Dict[str, Any]:
        """Renders a clip with LTX-2.3 (see backend/video.py) with bus telemetry. `shot` passes movie options through
        (source_video to continue a clip, output_path, make_poster, seed)."""
        from .video import video_engine

        model_id = slot_cfg.get("model_id", "ltx-2.3-mlx-q4")
        resolution = slot_cfg.get("resolution", "704x448")
        from . import cluster

        if cluster.is_brain():  # LTX is Apple-only: the Mac node renders, the clip comes back here
            await self._slot_start("video", model_id, f"Rendering a {duration_sec}s {resolution} video via LTX-2.3 on the {cluster.node_name()}...")
            try:
                res = await cluster.generate_video(
                    slot_cfg, prompt, duration_sec,
                    on_preview=on_preview if slot_cfg.get("draft_preview", True) else None,
                    source_video=shot.get("source_video"), output_path=shot.get("output_path"),
                    make_poster=bool(shot.get("make_poster", True)),
                    seed=shot.get("seed"),
                )
                if res.get("ok"):
                    res["model_id"] = model_id
                return res
            finally:
                await self._slot_end("video", "Video complete")
        await self._slot_start("video", model_id, f"Rendering a {duration_sec}s {resolution} video...")
        try:
            res = await video_engine.generate(
                prompt, duration_sec, resolution, model_id,
                frame_rate=int(slot_cfg.get("frame_rate", 24)),
                seed=int(shot.pop("seed", slot_cfg.get("seed", -1))),
                audio=bool(slot_cfg.get("audio", True)),
                low_ram=bool(slot_cfg.get("low_ram", False)),
                fast_compute=bool(slot_cfg.get("fast_compute", True)),
                sparse_attention=bool(slot_cfg.get("sparse_attention", True)),
                on_preview=on_preview if slot_cfg.get("draft_preview", True) else None,
                **shot,
            )
            if res.get("ok"):
                res["model_id"] = model_id
            return res
        finally:
            await self._slot_end("video", "Video complete — Main Model back online")

    async def model_supports_vision(self, slot_cfg: Dict[str, Any]) -> bool:
        """True if the slot is an Ollama model that reports the `vision` capability (cached per model)."""
        if slot_cfg.get("provider", "ollama") != "ollama":
            return False
        model_id = slot_cfg.get("model_id", "")
        if model_id in self._vision_capability_cache:
            return self._vision_capability_cache[model_id]
        host, okw = self._ollama()
        try:
            await self.ensure_ollama_running()
            async with httpx.AsyncClient(timeout=10.0, **okw) as client:
                r = await client.post(f"{host}/api/show", json={"model": model_id})
            ok = r.status_code == 200 and "vision" in (r.json().get("capabilities") or [])
        except Exception:
            return False
        self._vision_capability_cache[model_id] = ok
        return ok

    async def vision_slot(self, main_cfg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The model that reads pictures: the main model when it can see, otherwise the Vision model (Models › vision,
        default gemma3:12b) when it's installed; None when nothing can read images. Since 2026-11-19 the main chat model
        is a fast text-only model (Qwen3 30B-A3B Instruct), so attached photos, gallery descriptions, photo-edit plans and
        the studio's art director go to Gemma 3 instead of being skipped. It is let go soon after, so the main model
        has its memory back."""
        if await self.model_supports_vision(main_cfg):
            return main_cfg
        vis = dict(get_settings()["models"].get("vision") or {})
        if not vis.get("model_id"):
            vis["model_id"] = DEFAULT_VISION_MODEL
        vis.setdefault("provider", "ollama")
        vis.setdefault("ctx_size", 16384)
        vis.setdefault("keep_alive_min", 2)
        vis.setdefault("temperature", main_cfg.get("temperature", 0.65))
        return vis if await self.model_supports_vision(vis) else None

    async def describe_image(
        self,
        image_path: Path,
        slot_cfg: Dict[str, Any],
        context_prompt: str = "",
        silent_bus: bool = True,
    ) -> Dict[str, Any]:
        """
        Runs a vision-capable Ollama model over a local image.
        Returns `{ "ok": bool, "description": str, "tags": [str], "model_id": str, "error": str }`.
        """
        model_id = slot_cfg.get("model_id", "")
        vision = await self.vision_slot(slot_cfg)
        if not vision:
            return {
                "ok": False,
                "error": f"No installed model can read images ('{model_id}' can't, and neither can the vision model). "
                f"Download {DEFAULT_VISION_MODEL} in Models to enable image analysis.",
            }
        slot_cfg = vision
        gen_root = os.path.abspath(str(GENERATED_DIR))
        proj_root = os.path.abspath(str(PROJECT_ROOT))
        full_image_path = os.path.normpath(os.path.abspath(str(image_path)))
        if not (full_image_path.startswith(gen_root + os.sep) or full_image_path.startswith(proj_root + os.sep)):
            return {"ok": False, "error": "Invalid image path."}
        try:
            with open(full_image_path, "rb") as fh:
                b64 = base64.b64encode(fh.read()).decode("ascii")
        except Exception as exc:
            print(f"[runtime_manager] Could not read image: {exc}", flush=True)
            return {"ok": False, "error": "Could not read image."}

        hint = f'The image was generated from this prompt: "{context_prompt[:600]}". ' if context_prompt else ""
        instruction = (
            "Look carefully at this image and describe what it actually shows. "
            f"{hint}Report what is really visible, even if it differs from the prompt. "
            'Reply with ONLY JSON: {"description": "2-3 sentences covering the subject, setting, style and notable '
            'details", "tags": ["5-8 short lowercase keywords"]}'
        )
        res = await self.generate_chat(
            "main",
            slot_cfg,
            [{"role": "user", "content": instruction, "images": [b64]}],
            keep_alive=slot_keep_alive(slot_cfg),
            temperature=0.2,
            silent_bus=silent_bus,
        )
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error", "Vision inference failed.")}

        raw = (res.get("content") or "").strip()
        description, tags = raw, []
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group(0))
                description = str(parsed.get("description") or "").strip() or raw
                tags = [str(t) for t in (parsed.get("tags") or []) if isinstance(t, (str, int))]
            except Exception:
                pass
        return {"ok": True, "description": description, "tags": tags, "model_id": slot_cfg.get("model_id", model_id)}

    async def generate_image(
        self,
        slot_cfg: Dict[str, Any],
        prompt: str,
        negative_prompt: str = "",
        on_preview: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
        remote: bool = False,
        init_image: str = "",
        strength: float = 0.5,
        edit_mode: str = "edit",
        region: Optional[List[float]] = None,
        keep_layout: bool = True,
    ) -> Dict[str, Any]:
        """
        `on_preview(url, info)` is called after each denoising step with a draft of the image (same URL each time).
        `init_image`: edit this picture (a path) instead of drawing from scratch; `strength` 0.2-0.85 says how far
        the result may move from it, `edit_mode` "colorize" keeps its line art.
        `remote`: draw it on the Legion instead (backend/legion.py); same result shape.
        Invokes the isolated Diffusion Worker subprocess (`diffusion_worker.py`),
        which loads the diffusion pipeline into M1 Pro Unified Memory, saves the image,
        and exits so 100% of memory is released before the Main Model reloads.
        """
        provider = slot_cfg.get("provider", "builtin_synth")
        model_id = slot_cfg.get("model_id", "pixelbro-blueprint-synth")
        steps = int(slot_cfg.get("steps", 4))
        guidance = float(slot_cfg.get("guidance_scale", 0.0))
        width = int(slot_cfg.get("width", 768))
        height = int(slot_cfg.get("height", 768))
        seed = int(slot_cfg.get("seed", -1))

        if remote:
            from . import legion

            await self._slot_start("diffusion", model_id, f"{'Editing the picture' if init_image else 'Drawing the image'} on the {legion.device_name()}...")
            try:
                return await legion.generate_image(slot_cfg, prompt, negative_prompt, on_preview=on_preview,
                                                   init_image=init_image, strength=strength, edit_mode=edit_mode,
                                                   region=region, keep_layout=keep_layout)
            finally:
                await self._slot_end("diffusion", "Image complete")

        from . import cluster

        if cluster.is_brain():  # this server draws nothing itself: the Mac node does it
            await self._slot_start("diffusion", model_id, f"{'Editing the picture' if init_image else 'Drawing the image'} on the {cluster.node_name()}...")
            try:
                return await cluster.generate_image(slot_cfg, prompt, negative_prompt, on_preview=on_preview,
                                                    init_image=init_image, strength=strength, edit_mode=edit_mode,
                                                    region=region, keep_layout=keep_layout)
            finally:
                await self._slot_end("diffusion", "Image complete")

        await self._slot_start("diffusion", model_id, "Drawing the image...")

        # Unguessable filename: generated images are not chat-scoped, so the name acts as a capability token
        filename = f"pixelbro_gen_{int(time.time() * 1000)}_{secrets.token_urlsafe(9).replace('-', 'x').replace('_', 'y')}.png"
        out_path = GENERATED_DIR / filename
        python_exe = str(PROJECT_ROOT / ".venv" / "bin" / "python")
        if not Path(python_exe).exists():
            python_exe = sys.executable

        worker_script = str(Path(__file__).resolve().parent / "diffusion_worker.py")
        # `--flag=value` form: a prompt that begins with "-" can never be parsed as a separate option
        cmd = [
            python_exe,
            worker_script,
            f"--provider={provider}",
            f"--model-id={model_id}",
            f"--prompt={prompt}",
            f"--negative-prompt={negative_prompt}",
            f"--output={out_path}",
            f"--steps={steps}",
            f"--guidance={guidance}",
            f"--width={width}",
            f"--height={height}",
            f"--seed={seed}",
        ]
        if int(slot_cfg.get("refine_size") or 0) > 0 and provider == "diffusion_mps":
            cmd.append(f"--refine-size={int(slot_cfg['refine_size'])}")
        if init_image and provider == "diffusion_mps":
            mode = edit_mode if edit_mode in ("colorize", "add") else "edit"
            cmd += [f"--init-image={init_image}", f"--strength={max(0.15, min(0.95, float(strength))):.2f}",
                    f"--edit-mode={mode}"]
            if mode == "add" and region:
                cmd.append("--region=" + ",".join(f"{float(v):.3f}" for v in region[:4]))
            if not keep_layout:
                cmd.append("--free-layout")
        draft_path = GENERATED_DIR / filename.replace(".png", "_draft.jpg")
        want_preview = on_preview is not None and provider == "diffusion_mps" and slot_cfg.get("draft_preview", True)
        if want_preview:
            cmd.append(f"--preview-path={draft_path}")

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out_lines: List[str] = []

            async def read_stdout() -> None:
                assert proc.stdout
                async for raw in proc.stdout:
                    line = raw.decode("utf-8", errors="replace").strip()
                    out_lines.append(line)
                    parts = line.split()
                    if want_preview and len(parts) == 3 and parts[0] == "PIXELBRO_PREVIEW" and draft_path.exists():
                        try:
                            os.chmod(draft_path, 0o644)
                            cb = on_preview(f"/static/generated/{draft_path.name}", {"step": int(parts[1]), "steps": int(parts[2])})
                            if hasattr(cb, "__await__"):
                                await cb
                        except Exception:
                            pass

            async def read_stderr() -> bytes:
                assert proc.stderr
                return await proc.stderr.read()  # read alongside stdout, so diffusers' progress bars never fill the pipe

            try:
                _, err_bytes, _ = await asyncio.gather(read_stdout(), read_stderr(), proc.wait())
            except asyncio.CancelledError:
                if proc.returncode is None:
                    proc.kill()  # cancelled by its owner: stop drawing now
                out_path.unlink(missing_ok=True)
                raise
            finally:
                draft_path.unlink(missing_ok=True)  # the finished image replaces the draft
            raw_out = "\n".join(out_lines).strip()
            for ln in out_lines:
                if ln.startswith("PIXELBRO_WARN"):
                    print(f"[diffusion] {ln[:400]}", flush=True)  # e.g. the DMD2 cache couldn't be saved
            raw_err = err_bytes.decode("utf-8", errors="replace").strip()

            try:
                last_line = [ln for ln in raw_out.splitlines() if ln.strip()][-1]
                res = json.loads(last_line)
            except Exception:
                res = {
                    "ok": False,
                    "error_type": "DiffusionWorkerSubprocessError",
                    "error": raw_err or raw_out or f"Worker exited with code {proc.returncode}",
                }

            if res.get("ok"):
                res["image_url"] = f"/static/generated/{filename}"
                res["model_id"] = model_id
            return res
        finally:
            await self._slot_end("diffusion", "Image complete — Main Model back online")

    async def probe_model_slot(self, slot_name: str, slot_cfg: Dict[str, Any]) -> Dict[str, Any]:
        """
        Performs a Sanity Check on a single configured model slot.
        Verifies runtime availability, model weights presence, and load capability.
        If it fails, returns the detailed error reason for the Main Model to analyze.
        """
        t0 = time.time()
        provider = slot_cfg.get("provider", "ollama")
        model_id = slot_cfg.get("model_id", "")

        def result(ok: Any, raw_error: str = "", fix_hint: str = "") -> Dict[str, Any]:
            return {
                "slot": slot_name,
                "model_id": model_id,
                "provider": provider,
                "ok": bool(ok),
                "latency_ms": int((time.time() - t0) * 1000),
                "raw_error": raw_error,
                "fix_hint": "" if ok else fix_hint,
            }

        if slot_name == "diffusion":
            python_exe = str(PROJECT_ROOT / ".venv" / "bin" / "python")
            if not Path(python_exe).exists():
                python_exe = sys.executable
            worker_script = str(Path(__file__).resolve().parent / "diffusion_worker.py")
            proc = await asyncio.create_subprocess_exec(
                python_exe,
                worker_script,
                f"--provider={provider}",
                f"--model-id={model_id}",
                "--probe-only",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await proc.communicate()
            raw_out = stdout.decode("utf-8", errors="replace").strip()
            try:
                last_line = [ln for ln in raw_out.splitlines() if ln.strip()][-1]
                data = json.loads(last_line)
            except Exception:
                data = {"ok": False, "error": stderr.decode("utf-8", errors="replace") or raw_out}
            return result(
                data.get("ok"),
                data.get("error", ""),
                "Switch Diffusion provider to 'builtin_synth' (PixelBro Cyber-Synth) for instant zero-download generation, "
                "or install PyTorch + Diffusers in `.venv` (`pip install torch diffusers transformers accelerate`).",
            )

        if provider == "ollama":
            if not await self.ensure_ollama_running():
                return result(
                    False,
                    "Ollama server at http://127.0.0.1:11434 is unreachable and could not be auto-started.",
                    "Ensure Ollama is installed (`/usr/local/bin/ollama serve`) or start the Ollama macOS app.",
                )
            installed_names = [m.get("name", "") for m in await self.list_installed_ollama_models()]
            # Match exact or `:latest`
            if not any(name == model_id or name.split(":")[0] == model_id for name in installed_names):
                return result(
                    False,
                    f"Model '{model_id}' is not pulled in local Ollama storage yet. "
                    f"Currently installed models: {installed_names if installed_names else 'None (0 models installed)'}.",
                    f"Click 'Pull Model' in PixelBro Settings or run `ollama pull {model_id}`.",
                )
            # An actual load + 1-token micro-probe verifies the model fits in Unified Memory
            res = await self.generate_chat(
                slot_name=slot_name,
                slot_cfg=slot_cfg,
                messages=[{"role": "user", "content": "Reply with OK."}],
                keep_alive=slot_keep_alive(slot_cfg) if slot_name in ("main", "standby") else 0,
                temperature=0.0,
            )
            return result(res.get("ok"), res.get("error", ""), "Check Unified Memory availability or re-pull the model.")

        if provider == "llama_cpp":
            srv = await self._ensure_llama_cpp_server(slot_cfg)
            return result(
                srv.get("ok"), srv.get("error", ""),
                "Install `llama.cpp` via `brew install llama.cpp` and verify your `.gguf` file path.",
            )

        return result(False, f"Unknown provider '{provider}'", "Select 'ollama' or 'llama_cpp'.")

    async def pull_ollama_model_stream(self, model_id: str) -> AsyncGenerator[str, None]:
        host, okw = self._ollama()
        await self.ensure_ollama_running()
        try:
            async with httpx.AsyncClient(timeout=None, **okw) as client:
                async with client.stream(
                    "POST", f"{host}/api/pull", json={"name": model_id, "stream": True}
                ) as response:
                    async for line in response.aiter_lines():
                        if line.strip():
                            yield line
        except Exception as exc:
            yield json.dumps({"status": "error", "error": str(exc)})

    async def get_telemetry(self) -> Dict[str, Any]:
        vm = psutil.virtual_memory()
        total_gb = round(vm.total / (1024 ** 3), 1)
        used_gb = round((vm.total - vm.available) / (1024 ** 3), 1)
        free_gb = round(vm.available / (1024 ** 3), 1)
        percent = round((used_gb / max(total_gb, 1)) * 100, 1)
        cpu_pct = psutil.cpu_percent(interval=None)
        from . import cluster

        server = None
        mac_h = None
        mac: Dict[str, Any] = {}
        if cluster.is_brain():
            # The HUD is about the machines: the Mac's memory (its last health check, never waited on), the server's
            # own load in its own card, and every other device
            from . import hardware

            server = await asyncio.to_thread(hardware.server_stats)
            mac_h = cluster.hud_health()
            mac = (mac_h or {}).get("telemetry") or {}
            um = mac.get("unified_memory") or {}
            total_gb, used_gb = um.get("total_gb", 0.0), um.get("used_gb", 0.0)
            free_gb, percent = um.get("available_gb", 0.0), um.get("percent", 0.0)
            cpu_pct = mac.get("cpu_percent", 0.0)
            loaded_ollama = [{"name": r.get("name"), "size_vram": int((r.get("memory_gb") or 0) * 1024 ** 3)}
                             for r in (mac.get("resident_models") or []) if r.get("runtime") == "ollama"]
        else:
            loaded_ollama = await self.list_loaded_ollama_models()
        resident_models = []
        for m in loaded_ollama:
            size_vram = round(m.get("size_vram", m.get("size", 0)) / (1024 ** 3), 2)
            resident_models.append(
                {
                    "name": m.get("name"),
                    "runtime": "ollama",
                    "memory_gb": size_vram,
                }
            )
        from .music import music_engine

        if cluster.is_brain():
            # The Mac's music and video engines (their models live in the Mac's memory, not the server's)
            others = [r for r in (mac.get("resident_models") or []) if r.get("runtime") != "ollama"]
            resident_models.extend(others)
            ace = next((r for r in others if "ace" in str(r.get("runtime", "")).lower() or "ace" in str(r.get("name", "")).lower()), None)
        else:
            ace = music_engine.resident_info()
            if ace:
                resident_models.append(ace)
            from .video import video_engine

            ltx = video_engine.resident_info()
            if ltx:
                resident_models.append(ltx)
        if self.llama_process and self.llama_process.poll() is None:
            resident_models.append(
                {
                    "name": Path(self.llama_loaded_model or "model.gguf").name,
                    "runtime": "llama.cpp",
                    "memory_gb": 0.0,
                }
            )

        if (
            self.active_foreground_tasks <= 0
            and self.bus_state not in ("IDLE", "MAIN_READY")
            and not self.bus_state.endswith("_READY")
        ):
            self.bus_state = "MAIN_READY" if resident_models else "IDLE"

        from . import legion

        from . import network

        return {
            "role": cluster.ROLE,
            "server": server,
            "mac_online": bool(mac_h) if cluster.is_brain() else True,
            "mac_name": (mac_h or {}).get("_name") or "",
            "devices": network.hud() if cluster.is_brain() else [],
            "chip": (mac.get("chip") or "Mac") if cluster.is_brain() else "Apple M1 Pro",
            "cpu_cores": (mac.get("cpu_cores") or 0) if cluster.is_brain() else (psutil.cpu_count() or 0),
            # The paired Windows GPU helper, if any (last known state; refreshed in the background)
            "legion": legion.hud_snapshot(),
            "unified_memory": {
                "total_gb": total_gb,
                "used_gb": used_gb,
                "available_gb": free_gb,
                "percent": percent,
                "metal_wired_limit_gb": 24.0,
            },
            "cpu_percent": cpu_pct,
            "bus_state": self.bus_state,
            "heavy_task": self.heavy_label,
            "standby_active": self.heavy_task_running(),
            "standby_model_id": get_settings().get("models", {}).get("standby", {}).get("model_id", ""),
            "active_slots": self.active_slots(),
            "music_engine": {"warm": bool(ace), "busy": "music" in self._active_slots},
            "video_engine": {"busy": "video" in self._active_slots},
            "active_slot": self.active_slot,
            "active_model_id": self.active_model_id,
            "last_swap_event": self.last_swap_event,
            "resident_models": resident_models,
            "timestamp": time.time(),
        }


runtime_manager = RuntimeManager()
