"""
Music generation (songs with sung lyrics) through a local ACE-Step 1.5 server.

ACE-Step lives in vendor/ACE-Step-1.5 with its own Python 3.12 environment (it does not support the
Python PixelBro runs on). This module starts its REST API on demand, bound to 127.0.0.1 with a
fresh random API key, submits a song, polls until it is done, downloads the MP3 into
static/generated_audio/, and shuts the server down after a few idle minutes to give the memory back.
"""

import asyncio
import json
import os
import secrets
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Optional

import httpx

from .database import GENERATED_AUDIO_DIR

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ACE_DIR = PROJECT_ROOT / "vendor" / "ACE-Step-1.5"
ACE_API_BIN = ACE_DIR / ".venv" / "bin" / "acestep-api"
ACE_LOG = PROJECT_ROOT / "logs" / "ace_step.log"
ACE_PIDFILE = PROJECT_ROOT / "logs" / "ace_step.pid"
ACE_PORT = int(os.environ.get("PIXELBRO_MUSIC_PORT") or os.environ.get("JARVIS_MUSIC_PORT", "8001"))
ACE_BASE = f"http://127.0.0.1:{ACE_PORT}"

STARTUP_TIMEOUT_SEC = 15 * 60  # first start loads several GB of weights
GENERATION_TIMEOUT_SEC = 20 * 60
IDLE_SHUTDOWN_SEC = 5 * 60
# Pinned: on 32 GB machines ACE-Step would otherwise auto-select (and download) its 4B LM.
ACE_LM_MODEL = "acestep-5Hz-lm-1.7B"
POLL_INTERVAL_SEC = 2.0


class MusicEngine:
    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._api_key = ""
        self._lock = asyncio.Lock()
        self._last_used = 0.0
        self._idle_task: Optional[asyncio.Task] = None

    @staticmethod
    def installed() -> bool:
        return ACE_API_BIN.exists() and (ACE_DIR / "checkpoints").is_dir()

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}"}

    def _alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    async def _healthy(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=5.0) as c:
                r = await c.get(f"{ACE_BASE}/health", headers=self._headers())
            return r.status_code == 200
        except Exception:
            return False

    @staticmethod
    def _kill_orphan() -> None:
        """Stops an ACE-Step left behind by a previous PixelBro process (it runs in its own session)."""
        try:
            pid = int(ACE_PIDFILE.read_text().strip())
        except Exception:
            return
        try:
            cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
            if "acestep-api" in cmd:
                os.killpg(pid, signal.SIGTERM)
        except Exception:
            pass
        ACE_PIDFILE.unlink(missing_ok=True)

    async def _ensure_running(self) -> Optional[str]:
        """Starts ACE-Step if needed. Returns an error string, or None when ready."""
        if self._alive() and await self._healthy():
            return None
        await self._stop()
        self._kill_orphan()
        if not self.installed():
            return "ACE-Step is not installed (vendor/ACE-Step-1.5)."
        self._api_key = secrets.token_urlsafe(32)
        env = {
            **os.environ,
            "ACESTEP_LM_BACKEND": "mlx",  # Apple Silicon: MLX for the language model, MPS for the DiT
            "TOKENIZERS_PARALLELISM": "false",
            "ACESTEP_API_HOST": "127.0.0.1",
            "ACESTEP_API_PORT": str(ACE_PORT),
            "PYTORCH_ENABLE_MPS_FALLBACK": "1",
            "ACESTEP_LM_MODEL_PATH": ACE_LM_MODEL,
        }
        ACE_LOG.parent.mkdir(exist_ok=True)
        log = open(ACE_LOG, "a")
        log.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} starting ACE-Step =====\n")
        log.flush()
        self._proc = subprocess.Popen(
            [str(ACE_API_BIN), "--host", "127.0.0.1", "--port", str(ACE_PORT), "--api-key", self._api_key,
             "--lm-model-path", ACE_LM_MODEL],
            cwd=str(ACE_DIR),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # own process group, so stopping it also stops its workers
        )
        ACE_PIDFILE.write_text(str(self._proc.pid))
        deadline = time.time() + STARTUP_TIMEOUT_SEC
        while time.time() < deadline:
            if not self._alive():
                return f"ACE-Step exited during startup (see {ACE_LOG.name})."
            if await self._healthy():
                return None
            await asyncio.sleep(3)
        await self._stop()
        return "ACE-Step did not become ready in time."

    async def _stop(self) -> None:
        if self._proc is None:
            return
        proc, self._proc = self._proc, None
        ACE_PIDFILE.unlink(missing_ok=True)
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except Exception:
                proc.terminate()
            for _ in range(40):
                if proc.poll() is not None:
                    break
                await asyncio.sleep(0.25)
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except Exception:
                    proc.kill()

    def resident_info(self) -> Optional[Dict[str, Any]]:
        """Memory held by the ACE-Step server process tree (for the HUD), or None when it isn't running."""
        if not self._alive():
            return None
        try:
            import psutil

            root = psutil.Process(self._proc.pid)
            rss = sum(p.memory_info().rss for p in [root, *root.children(recursive=True)])
        except Exception:
            rss = 0
        return {
            "name": f"ACE-Step 1.5 (DiT + {ACE_LM_MODEL.replace('acestep-5Hz-', '')})",
            "runtime": "ace-step" + (" · composing" if self._lock.locked() else " · warm, idle"),
            "memory_gb": round(rss / 1024 ** 3, 2),
        }

    async def stop(self) -> None:
        async with self._lock:
            await self._stop()

    async def _idle_watch(self) -> None:
        while True:
            await asyncio.sleep(30)
            if self._alive() and time.time() - self._last_used > IDLE_SHUTDOWN_SEC and not self._lock.locked():
                async with self._lock:
                    await self._stop()
                return

    @staticmethod
    def _to_aac(wav_path: Path, m4a_path: Path) -> Optional[str]:
        """WAV -> AAC (.m4a, 192 kbps) with macOS's built-in afconvert; plays natively on iPhone/Mac/browsers."""
        try:
            subprocess.run(
                ["/usr/bin/afconvert", "-f", "m4af", "-d", "aac", "-b", "192000", str(wav_path), str(m4a_path)],
                check=True, capture_output=True, timeout=120,
            )
            return m4a_path.name if m4a_path.exists() and m4a_path.stat().st_size > 1024 else None
        except Exception:
            m4a_path.unlink(missing_ok=True)
            return None
        finally:
            wav_path.unlink(missing_ok=True)

    @staticmethod
    def _parse_result(item: Dict[str, Any]) -> Dict[str, Any]:
        """`result` may arrive as a JSON string or an object, holding one entry or a list of entries."""
        res = item.get("result")
        if isinstance(res, str):
            try:
                res = json.loads(res)
            except ValueError:
                res = {}
        if isinstance(res, list):
            res = res[0] if res else {}
        return res if isinstance(res, dict) else {}

    async def generate(
        self, caption: str, lyrics: str, duration_sec: int, model_id: str, options: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """options: the music settings (Models › Music › Advanced): steps, guidance, seed, bpm, key, etc."""
        opts = options or {}
        """Returns {"ok", "filename", "audio_url", "elapsed_sec", "error"}."""
        t0 = time.time()
        async with self._lock:
            err = await self._ensure_running()
            if err:
                return {"ok": False, "error": err}
            self._last_used = time.time()
            try:
                async with httpx.AsyncClient(timeout=60.0) as c:
                    body = {
                        "prompt": caption,
                        "lyrics": lyrics,
                        "audio_duration": int(duration_sec),
                        "audio_format": "wav",  # MP3 would need ffmpeg; we convert to AAC with macOS afconvert
                        "batch_size": 1,
                        "thinking": bool(opts.get("thinking", True)),  # the 5Hz LM plans melody/structure from the lyrics
                        "model": model_id,
                        "inference_steps": int(opts.get("inference_steps", 8)),
                        "guidance_scale": float(opts.get("guidance_scale", 7.0)),
                        "use_random_seed": int(opts.get("seed", -1)) < 0,
                        "seed": int(opts.get("seed", -1)),
                        "vocal_language": opts.get("vocal_language") or "en",
                        "infer_method": opts.get("infer_method") or "ode",
                        **({"bpm": int(opts["bpm"])} if opts.get("bpm") else {}),
                        **({"key_scale": opts["key_scale"]} if opts.get("key_scale") else {}),
                        **({"time_signature": opts["time_signature"]} if opts.get("time_signature") else {}),
                    }
                    r = await c.post(f"{ACE_BASE}/release_task", json=body, headers=self._headers())
                    if r.status_code != 200:
                        return {"ok": False, "error": f"ACE-Step rejected the request ({r.status_code}): {r.text[:300]}"}
                    submitted = r.json()
                    task_id = submitted.get("task_id") or (submitted.get("data") or {}).get("task_id")
                    if not task_id:
                        return {"ok": False, "error": f"ACE-Step returned no task id: {str(submitted)[:300]}"}

                    deadline = time.time() + GENERATION_TIMEOUT_SEC
                    item: Dict[str, Any] = {}
                    while time.time() < deadline:
                        await asyncio.sleep(POLL_INTERVAL_SEC)
                        q = await c.post(f"{ACE_BASE}/query_result", json={"task_id_list": [task_id]}, headers=self._headers())
                        data = q.json()
                        items = data if isinstance(data, list) else (data.get("data") or data.get("results") or [])
                        if isinstance(items, dict):
                            items = [items]
                        item = next((i for i in items if isinstance(i, dict) and i.get("task_id", task_id) == task_id), {})
                        status = item.get("status")
                        if status in (1, "1", "succeeded", "success"):
                            break
                        if status in (2, "2", "failed", "error"):
                            return {"ok": False, "error": f"ACE-Step generation failed: {str(item)[:400]}"}
                    else:
                        return {"ok": False, "error": "Song generation timed out."}

                    result = self._parse_result(item)
                    file_ref = result.get("file") or result.get("audio_url") or result.get("path") or ""
                    if not file_ref:
                        return {"ok": False, "error": f"ACE-Step finished without an audio file: {str(item)[:300]}"}
                    audio_url = file_ref if file_ref.startswith("/") else f"/v1/audio?path={file_ref}"
                    audio = await c.get(f"{ACE_BASE}{audio_url}", headers=self._headers(), timeout=120.0)
                    if audio.status_code != 200 or len(audio.content) < 1024:
                        return {"ok": False, "error": f"Could not download the song ({audio.status_code})."}

                GENERATED_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
                stem = f"pixelbro_song_{int(time.time() * 1000)}_{secrets.token_urlsafe(9).replace('-', 'x').replace('_', 'y')}"
                wav_path = GENERATED_AUDIO_DIR / f"{stem}.wav.tmp"
                wav_path.write_bytes(audio.content)
                filename = await asyncio.to_thread(self._to_aac, wav_path, GENERATED_AUDIO_DIR / f"{stem}.m4a")
                if not filename:
                    return {"ok": False, "error": "Could not convert the song to AAC."}
                return {
                    "ok": True,
                    "filename": filename,
                    "audio_url": f"/static/generated_audio/{filename}",
                    "elapsed_sec": round(time.time() - t0, 1),
                }
            except Exception as exc:
                return {"ok": False, "error": f"Music generation error: {exc}"}
            finally:
                self._last_used = time.time()
                if self._idle_task is None or self._idle_task.done():
                    self._idle_task = asyncio.create_task(self._idle_watch())


music_engine = MusicEngine()
