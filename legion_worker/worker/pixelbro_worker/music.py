"""Songs and movie scores with ACE-Step 1.5.

ACE-Step runs as its own REST server (its own Python environment in <home>\\ACE-Step-1.5), started on demand and
bound to 127.0.0.1 with a fresh random API key, so it is never reachable from the network. It is stopped after a
few idle minutes, or as soon as another engine needs the GPU. Its temporary files are deleted after every song.
"""

import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import httpx

from . import config

log = logging.getLogger("pixelbro_worker")

STARTUP_TIMEOUT_SEC = 15 * 60  # the first start loads several GB of weights
GENERATION_TIMEOUT_SEC = 25 * 60
POLL_SEC = 2.0
MUSIC_MODELS = {"acestep-v15-turbo", "acestep-v15-sft", "acestep-v15-base"}


def _steps(model: str, steps: Any) -> int:
    """Turbo: up to 8 steps. SFT/Base are trained for about 50; fewer leaves the song underbaked."""
    try:
        n = int(steps)
    except (TypeError, ValueError):
        n = 0
    if "turbo" in model:
        return max(1, min(8, n or 8))
    return 50 if n < 30 else min(n, 100)


def _clean_options(raw: Any) -> Dict[str, Any]:
    """The Mac's song options, limited to known values before they reach the local ACE-Step server."""
    raw = raw if isinstance(raw, dict) else {}

    def num(key: str, lo: float, hi: float, default: Any, cast: Any = float) -> Any:
        try:
            return max(lo, min(hi, cast(raw.get(key, default))))
        except (TypeError, ValueError):
            return default

    out: Dict[str, Any] = {
        "thinking": bool(raw.get("thinking", True)),
        "inference_steps": num("inference_steps", 1, 200, None, int) if raw.get("inference_steps") is not None else None,
        "guidance_scale": num("guidance_scale", 1.0, 15.0, 7.0),
        "seed": num("seed", -1, 2**32 - 1, -1, int),
        "vocal_language": raw.get("vocal_language") if re.fullmatch(r"[a-z]{2,3}(-[A-Za-z]{2,4})?", str(raw.get("vocal_language") or "")) else "en",
        "infer_method": raw.get("infer_method") if raw.get("infer_method") in ("ode", "sde") else "ode",
    }
    if raw.get("bpm"):
        out["bpm"] = num("bpm", 30, 300, None, int)
    if re.fullmatch(r"[A-G][#b]? (major|minor)", str(raw.get("key_scale") or "")):
        out["key_scale"] = raw["key_scale"]
    if re.fullmatch(r"[1-9][0-9]?(/[1-9][0-9]?)?", str(raw.get("time_signature") or "")):
        out["time_signature"] = raw["time_signature"]
    return {k: v for k, v in out.items() if v is not None}


def _ace_paths() -> Dict[str, Path]:
    cfg = config.load()
    ace = Path(cfg["ace_dir"])
    exe = ace / ".venv" / ("Scripts/acestep-api.exe" if config.IS_WINDOWS else "bin/acestep-api")
    return {"dir": ace, "exe": exe, "checkpoints": ace / "checkpoints", "tmp": config.CACHE_DIR / "ace_tmp",
            "log": config.LOG_DIR / "ace_step.log", "pid": config.CACHE_DIR / "ace.pid"}


def kill_orphan() -> None:
    """Stops an ACE-Step left running by a worker that crashed (it would hold the GPU for nothing)."""
    pidfile = _ace_paths()["pid"]
    try:
        pid = int(pidfile.read_text().strip())
    except (OSError, ValueError):
        return
    try:
        import psutil

        proc = psutil.Process(pid)
        if "acestep" in " ".join(proc.cmdline()).lower():
            for p in proc.children(recursive=True) + [proc]:
                try:
                    p.kill()
                except psutil.Error:
                    pass
            log.info("stopped a music engine left over from before")
    except Exception:
        pass
    pidfile.unlink(missing_ok=True)


class MusicEngine:
    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._key = ""
        self._port = 8001
        self.last_used = 0.0
        self._model = ""  # the DiT model the running server was started with

    @staticmethod
    def downloaded_models() -> list:
        """The song (DiT) models in ACE-Step's checkpoints folder."""
        d = _ace_paths()["checkpoints"]
        try:
            return sorted(p.name for p in d.iterdir() if p.is_dir() and p.name.startswith("acestep-v15-"))
        except OSError:
            return []

    @staticmethod
    def installed() -> bool:
        p = _ace_paths()
        return p["exe"].exists() and p["checkpoints"].is_dir()

    @property
    def current_model(self) -> str:
        return self._model if self.running else ""

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _base(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self._key}"}

    async def _healthy(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=5.0) as c:
                r = await c.get(f"{self._base()}/health", headers=self._headers())
            return r.status_code == 200
        except Exception:
            return False

    async def _ensure_running(self, emit: Callable[[Dict[str, Any]], Any], model: str) -> Optional[str]:
        """The server only serves the model it was started with (a request for another silently falls back to it),
        so it is restarted when a different model is asked for."""
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", model or "") or ".." in model:
            return "Invalid music model name."
        ckpt_base = os.path.abspath(str(_ace_paths()["checkpoints"]))
        model_path = os.path.normpath(os.path.join(ckpt_base, model))
        if not model_path.startswith(ckpt_base + os.sep) or not os.path.isdir(model_path):
            return f"The {model} music model isn't downloaded on this PC."
        if self.running and self._model == model and await self._healthy():
            return None
        await self.stop()
        if not self.installed():
            return "ACE-Step isn't installed on this PC (run the installer again)."
        self._model = model
        cfg = config.load()
        p = _ace_paths()
        p["tmp"].mkdir(parents=True, exist_ok=True)
        self._key = secrets.token_urlsafe(32)
        self._port = int(cfg.get("ace_port") or 8001)
        env = {
            **os.environ,
            "ACESTEP_API_HOST": "127.0.0.1",
            "ACESTEP_API_PORT": str(self._port),
            "ACESTEP_LM_MODEL_PATH": cfg["ace_lm_model"],
            "ACESTEP_LM_BACKEND": cfg["ace_lm_backend"],
            "ACESTEP_CONFIG_PATH": model,  # the DiT model to load (default would be turbo)
            "ACESTEP_ON_DEMAND_MODEL_LOAD": "false",
            "ACESTEP_TMPDIR": str(p["tmp"]),
            "PYTHONFAULTHANDLER": "1",  # a native crash leaves its Python stack in the ACE-Step log
            "ACESTEP_PROJECT_ROOT": str(p["dir"]),  # its checkpoints folder
            "TOKENIZERS_PARALLELISM": "false",
            "PYTHONIOENCODING": "utf-8",
        }
        env.pop("HF_HOME", None)  # ACE-Step keeps its own checkpoints folder
        await emit({"event": "stage", "stage": "Starting the music engine"})
        log_file = open(p["log"], "a", encoding="utf-8", errors="replace")
        log_file.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} starting ACE-Step =====\n")
        log_file.flush()
        flags = 0
        if config.IS_WINDOWS:
            flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        self._proc = subprocess.Popen(
            [str(p["exe"]), "--host", "127.0.0.1", "--port", str(self._port), f"--api-key={self._key}",
             "--lm-model-path", cfg["ace_lm_model"]],
            cwd=str(p["dir"]), env=env, stdout=log_file, stderr=subprocess.STDOUT,
            creationflags=flags, start_new_session=not config.IS_WINDOWS,
        )
        log_file.close()
        p["pid"].write_text(str(self._proc.pid))
        deadline = time.time() + STARTUP_TIMEOUT_SEC
        while time.time() < deadline:
            if not self.running:
                return "The music engine stopped while starting (see logs\\ace_step.log on the PC)."
            if await self._healthy():
                return None
            await asyncio.sleep(3)
        await self.stop()
        return "The music engine didn't become ready in time."

    async def stop(self) -> None:
        proc, self._proc = self._proc, None
        _ace_paths()["pid"].unlink(missing_ok=True)
        if proc is None or proc.poll() is not None:
            return
        try:
            import psutil

            root = psutil.Process(proc.pid)
            family = root.children(recursive=True) + [root]
            for p in family:
                try:
                    p.terminate()
                except psutil.Error:
                    pass
            _, alive = await asyncio.to_thread(psutil.wait_procs, family, 10)
            for p in alive:
                try:
                    p.kill()
                except psutil.Error:
                    pass
        except Exception:
            proc.kill()
        log.info("music engine stopped")

    @staticmethod
    def _parse_result(item: Dict[str, Any]) -> Dict[str, Any]:
        res = item.get("result")
        if isinstance(res, str):
            try:
                res = json.loads(res)
            except ValueError:
                res = {}
        if isinstance(res, list):
            res = res[0] if res else {}
        return res if isinstance(res, dict) else {}

    async def generate(self, p: Dict[str, Any], emit: Callable[[Dict[str, Any]], Any], cancel: asyncio.Event) -> Dict[str, Any]:
        model = str(p.get("model_id") or "acestep-v15-turbo")
        if model not in MUSIC_MODELS:
            return {"ok": False, "error": f"Unknown music model {model}."}
        opts = _clean_options(p.get("options"))
        t0 = time.time()
        err = await self._ensure_running(emit, model)
        if err:
            return {"ok": False, "error": err}
        self.last_used = time.time()
        await emit({"event": "stage", "stage": "Composing"})
        body = {
            "prompt": str(p.get("caption") or "")[:2000],
            "lyrics": str(p.get("lyrics") or "")[:8000],
            "audio_duration": max(10, min(300, int(p.get("duration_sec") or 60))),
            "audio_format": "wav",
            "batch_size": 1,
            "thinking": bool(opts.get("thinking", True)),
            "model": model,
            "inference_steps": _steps(model, opts.get("inference_steps")),
            "shift": 3.0,
            "guidance_scale": float(opts.get("guidance_scale", 7.0)),
            "use_random_seed": int(opts.get("seed", -1)) < 0,
            "seed": int(opts.get("seed", -1)),
            "vocal_language": opts.get("vocal_language") or "en",
            # SDE turns SFT/Base songs into steady noise in this ACE-Step version: only turbo may use it
            "infer_method": "sde" if opts.get("infer_method") == "sde" and "turbo" in model else "ode",
            **({"bpm": int(opts["bpm"])} if opts.get("bpm") else {}),
            **({"key_scale": opts["key_scale"]} if opts.get("key_scale") else {}),
            **({"time_signature": opts["time_signature"]} if opts.get("time_signature") else {}),
        }
        tmp = _ace_paths()["tmp"]
        try:
            async with httpx.AsyncClient(timeout=60.0) as c:
                r = await c.post(f"{self._base()}/release_task", json=body, headers=self._headers())
                if r.status_code != 200:
                    return {"ok": False, "error": f"ACE-Step rejected the request ({r.status_code}): {r.text[:300]}"}
                sub = r.json()
                task_id = sub.get("task_id") or (sub.get("data") or {}).get("task_id")
                if not task_id:
                    return {"ok": False, "error": "ACE-Step returned no task id."}
                deadline = time.time() + GENERATION_TIMEOUT_SEC
                item: Dict[str, Any] = {}
                while time.time() < deadline:
                    if cancel.is_set():
                        return {"ok": False, "error": "cancelled"}
                    await asyncio.sleep(POLL_SEC)
                    q = await c.post(f"{self._base()}/query_result", json={"task_id_list": [task_id]}, headers=self._headers())
                    data = q.json()
                    items = data if isinstance(data, list) else (data.get("data") or data.get("results") or [])
                    if isinstance(items, dict):
                        items = [items]
                    item = next((i for i in items if isinstance(i, dict) and i.get("task_id", task_id) == task_id), {})
                    status = item.get("status")
                    if status in (1, "1", "succeeded", "success"):
                        break
                    if status in (2, "2", "failed", "error"):
                        return {"ok": False, "error": f"ACE-Step generation failed: {str(item)[:300]}"}
                else:
                    return {"ok": False, "error": "The song took too long and was stopped."}
                res = self._parse_result(item)
                ref = res.get("file") or res.get("audio_url") or res.get("path") or ""
                if not ref:
                    return {"ok": False, "error": "ACE-Step finished without an audio file."}
                url = ref if ref.startswith("/") else f"/v1/audio?path={ref}"
                audio = await c.get(f"{self._base()}{url}", headers=self._headers(), timeout=180.0)
                if audio.status_code != 200 or len(audio.content) < 1024:
                    return {"ok": False, "error": f"Couldn't fetch the finished song ({audio.status_code})."}
                self.last_used = time.time()
                return {"ok": True, "audio": audio.content, "format": "wav", "elapsed_sec": round(time.time() - t0, 1)}
        except httpx.HTTPError as exc:
            return {"ok": False, "error": f"Lost contact with the music engine: {exc}"}
        finally:
            # Nothing of the song stays on this PC
            for sub_dir in ("api_audio",):
                d = tmp / sub_dir
                if d.is_dir():
                    for f in d.iterdir():
                        try:
                            if f.is_file():
                                f.unlink()
                            else:
                                shutil.rmtree(f, ignore_errors=True)
                        except OSError:
                            pass


music_engine = MusicEngine()
