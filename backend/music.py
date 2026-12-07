"""
Music generation (songs with sung lyrics) through a local ACE-Step 1.5 server.

ACE-Step lives in vendor/ACE-Step-1.5 with its own Python 3.12 environment (it does not support the
Python PixelBro runs on). This module starts its REST API on demand, bound to 127.0.0.1 with a
fresh random API key, submits a song, polls until it is done, downloads the MP3 into
static/generated_audio/, and shuts the server down after a few idle minutes to give the memory back.
"""

import asyncio
import re
import contextvars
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
_LOG_ROOT = Path(os.environ.get("PIXELBRO_DATA_DIR") or PROJECT_ROOT).expanduser()
ACE_DIR = PROJECT_ROOT / "vendor" / "ACE-Step-1.5"
ACE_API_BIN = ACE_DIR / ".venv" / "bin" / "acestep-api"
ACE_LOG = _LOG_ROOT / "logs" / "ace_step.log"
ACE_PIDFILE = _LOG_ROOT / "logs" / "ace_step.pid"
ACE_PORT = int(os.environ.get("PIXELBRO_MUSIC_PORT", "8001"))
ACE_BASE = f"http://127.0.0.1:{ACE_PORT}"

STARTUP_TIMEOUT_SEC = 15 * 60  # first start loads several GB of weights
GENERATION_TIMEOUT_SEC = 60 * 60  # XL SFT at 50 steps: ~7.5 s/step for 75 s of song on an M1 Pro, far more for 3-5 min
IDLE_SHUTDOWN_SEC = 5 * 60
# Pinned, so ACE-Step never picks (and downloads) a planner LM by itself. The XL sound models get the 4B planner when
# it's downloaded (better melody and structure, ~8 GB more memory; the chat model is out of memory during songs).
ACE_LM_MODEL = "acestep-5Hz-lm-1.7B"
ACE_LM_MODEL_XL = "acestep-5Hz-lm-4B"


def lm_model_for(model_id: str) -> str:
    if "-xl-" in model_id and (ACE_DIR / "checkpoints" / ACE_LM_MODEL_XL / "config.json").is_file():
        return ACE_LM_MODEL_XL
    return ACE_LM_MODEL
POLL_INTERVAL_SEC = 2.0
# Set by whoever wants to hear that a song is still moving (the Mac node streams it to the brain, whose watchdog gives
# up on a job that shows no progress for 15 min; an XL song can run longer than that). Called with ACE-Step's progress
# (0-1) at most every 20 s, and only when something actually moved: its reported progress or its log (one tqdm line
# per diffusion step), so a frozen engine still looks stalled.
progress_hook: contextvars.ContextVar = contextvars.ContextVar("music_progress_hook", default=None)
PROGRESS_EVERY_SEC = 20.0

MUSIC_MODELS = ("acestep-v15-turbo", "acestep-v15-sft", "acestep-v15-base", "acestep-v15-xl-sft", "acestep-v15-xl-base",
                "acestep-v15-xl-turbo")


def effective_steps(model_id: str, steps: Any) -> int:
    """Turbo is distilled for 8 steps (ACE-Step clamps anything above). SFT and Base are trained for about 50: far
    fewer leaves the song underbaked (muddy, flat), so a low count there is raised to 50."""
    try:
        n = int(steps)
    except (TypeError, ValueError):
        n = 0
    if "turbo" in model_id:
        return max(1, min(8, n or 8))
    return 50 if n < 30 else min(n, 100)


def sampler(model_id: str, method: Any) -> str:
    """ODE for SFT and Base: with those models this ACE-Step version's SDE sampler turns the song into steady noise
    (measured 2026-11-18: same song, ODE = music, SDE = hiss). SDE stays available for turbo."""
    if "turbo" in str(model_id) and method == "sde":
        return "sde"
    return "ode"



def _last_log_error() -> str:
    """The last error-looking line ACE-Step wrote, so a failure says what actually went wrong."""
    try:
        with open(ACE_LOG, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 8000))
            lines = f.read().decode("utf-8", "replace").splitlines()
        for ln in reversed(lines):
            if re.search(r"error|exception|killed|out of memory", ln, re.I) and "warning" not in ln.lower():
                return ln.strip()[:240]
    except OSError:
        pass
    return "no error line in the log"

class MusicEngine:
    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._api_key = ""
        self._lock = asyncio.Lock()
        self._last_used = 0.0
        self._idle_task: Optional[asyncio.Task] = None
        self._model = ""  # the DiT model the running server was started with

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

    async def _ensure_running(self, model_id: str) -> Optional[str]:
        """Starts ACE-Step with `model_id` as its model (restarting it if it's running another one). The server only
        serves the model it was started with: a request for any other silently falls back to it. Returns an error
        string, or None when ready."""
        if model_id not in MUSIC_MODELS:
            return f"Unknown music model {model_id}."
        if not (ACE_DIR / "checkpoints" / model_id).is_dir():
            return f"The {model_id} music model isn't downloaded (Models › Song)."
        if self._alive() and self._model == model_id and await self._healthy():
            return None
        await self._stop()
        self._kill_orphan()
        if not self.installed():
            return "ACE-Step is not installed (vendor/ACE-Step-1.5)."
        self._model = model_id
        self._api_key = secrets.token_urlsafe(32)
        env = {
            **os.environ,
            "ACESTEP_LM_BACKEND": "mlx",  # Apple Silicon: MLX for the language model, MPS for the DiT
            "TOKENIZERS_PARALLELISM": "false",
            "ACESTEP_API_HOST": "127.0.0.1",
            "ACESTEP_API_PORT": str(ACE_PORT),
            "PYTORCH_ENABLE_MPS_FALLBACK": "1",
            "ACESTEP_LM_MODEL_PATH": lm_model_for(model_id),
            "ACESTEP_CONFIG_PATH": model_id,  # the DiT model to load (default would be turbo)
            "ACESTEP_ON_DEMAND_MODEL_LOAD": "false",  # never download another model mid-song
            # Smaller VAE decode pieces: each piece is one GPU job, and macOS kills a process whose GPU job runs too
            # long while the screen is in use ("Impacting Interactivity"). 512 (the 32 GB default) did that once.
            "ACESTEP_MLX_VAE_CHUNK": os.environ.get("ACESTEP_MLX_VAE_CHUNK", "256"),
        }
        if "-xl-" in model_id:
            # Local ACE-Step patches (vendor/ACE-Step-1.5, dit_convert.py and mlx_dit_init.py): on a Mac the DiT is
            # otherwise held twice in float32 (PyTorch + MLX, ~40 GB for the 4B XL model) and runs out of memory.
            # bf16 MLX weights + no PyTorch copy: ~10 GB, which fits beside the 4B planner on a 32 GB Mac.
            env["ACESTEP_MLX_DIT_BF16"] = "1"
            env["ACESTEP_MLX_DIT_RELEASE_TORCH"] = "1"
        # ACE-Step's own per-song limit is 600 s, shorter than a long XL song takes
        env["ACESTEP_GENERATION_TIMEOUT"] = str(GENERATION_TIMEOUT_SEC)
        ACE_LOG.parent.mkdir(parents=True, exist_ok=True)
        log = open(ACE_LOG, "a")
        log.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} starting ACE-Step =====\n")
        log.flush()
        self._proc = subprocess.Popen(
            [str(ACE_API_BIN), "--host", "127.0.0.1", "--port", str(ACE_PORT), f"--api-key={self._api_key}",
             "--lm-model-path", lm_model_for(model_id)],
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
                return f"ACE-Step exited during startup: {_last_log_error()} (see {ACE_LOG.name})."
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
            "name": f"ACE-Step 1.5 ({self._model.replace('acestep-v15-', '') or 'DiT'} + {lm_model_for(self._model or '').replace('acestep-5Hz-', '')})",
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
        """WAV -> mastered (backend/mastering.py: tonal balance, stereo, loudness) -> AAC (.m4a, 256 kbps) with macOS's
        built-in afconvert, or ffmpeg elsewhere (the brain on a Linux server); plays natively on iPhone/Mac/browsers."""
        mastered: Optional[Path] = None
        try:
            from .mastering import master

            mastered = master(wav_path)
            src = mastered or wav_path
            if Path("/usr/bin/afconvert").exists():
                cmd = ["/usr/bin/afconvert", "-f", "m4af", "-d", "aac", "-b", "256000", "-q", "127", str(src), str(m4a_path)]
            else:
                import shutil as _sh
                cmd = [_sh.which("ffmpeg") or "ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
                       "-c:a", "aac", "-b:a", "256k", "-f", "mp4", str(m4a_path)]
            subprocess.run(cmd, check=True, capture_output=True, timeout=180)
            return m4a_path.name if m4a_path.exists() and m4a_path.stat().st_size > 1024 else None
        except Exception:
            m4a_path.unlink(missing_ok=True)
            return None
        finally:
            wav_path.unlink(missing_ok=True)
            if mastered:
                mastered.unlink(missing_ok=True)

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
        """Returns {"ok", "filename", "audio_url", "elapsed_sec", "error"}. `options`: the music settings
        (Models › Music › Advanced): steps, guidance, seed, bpm, key, etc. If ACE-Step dies partway through (macOS can
        stop it over a long GPU job), it's restarted and the song tried once more."""
        res = await self._generate_once(caption, lyrics, duration_sec, model_id, options)
        if res.get("crashed"):
            print("[music] ACE-Step stopped mid-song; restarting it and trying once more", flush=True)
            res = await self._generate_once(caption, lyrics, duration_sec, model_id, options)
            if res.get("crashed"):
                res["error"] = ("The song engine (ACE-Step) crashed twice while making this song. macOS stops it "
                                f"when a GPU job runs too long; see logs/{ACE_LOG.name}.")
        res.pop("crashed", None)
        if "-xl-" in model_id:
            # The XL engine holds ~24 GB; left warm for the idle period it would sit beside the chat model, which comes
            # straight back after a song (and swap hard on a 32 GB Mac). Reloading it takes about a minute.
            await self.stop()
        return res

    async def _generate_once(
        self, caption: str, lyrics: str, duration_sec: int, model_id: str, options: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        opts = options or {}
        t0 = time.time()
        async with self._lock:
            err = await self._ensure_running(model_id)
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
                        "inference_steps": effective_steps(model_id, opts.get("inference_steps")),
                        "guidance_scale": float(opts.get("guidance_scale", 7.0)),
                        "shift": 3.0,  # recommended timestep shift: clearer structure
                        "use_random_seed": int(opts.get("seed", -1)) < 0,
                        "seed": int(opts.get("seed", -1)),
                        "vocal_language": opts.get("vocal_language") or "en",
                        "infer_method": sampler(model_id, opts.get("infer_method")),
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
                    hook = progress_hook.get()
                    last_marker: Any = None
                    last_emit = 0.0
                    while time.time() < deadline:
                        await asyncio.sleep(POLL_INTERVAL_SEC)
                        if hook and time.time() - last_emit >= PROGRESS_EVERY_SEC:
                            try:
                                log_size = ACE_LOG.stat().st_size
                            except OSError:
                                log_size = 0
                            marker = (item.get("progress"), log_size)
                            if marker != last_marker:
                                last_marker, last_emit = marker, time.time()
                                try:
                                    await hook(float(item.get("progress") or 0.0))
                                except Exception:
                                    pass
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
                await asyncio.sleep(2)  # a crashing server drops connections a moment before it exits
                if not self._alive():  # the server itself went away mid-song (not a bad request)
                    await self._stop()
                    return {"ok": False, "crashed": True, "error": f"ACE-Step stopped while making the song ({exc})."}
                return {"ok": False, "error": f"Music generation error: {exc}"}
            finally:
                self._last_used = time.time()
                if self._idle_task is None or self._idle_task.done():
                    self._idle_task = asyncio.create_task(self._idle_watch())


music_engine = MusicEngine()
