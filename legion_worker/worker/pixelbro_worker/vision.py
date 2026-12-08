"""Legion Vision Module bridge: manages the voice/vision subprocess (`vision_agent.py`),
crash backoff & manual restart, immediate GPU release on gaming pause, in-RAM Camera & Screen
snapshots, live SSE event fanout, and conversation transcript history for `http://127.0.0.1:6970`."""

from __future__ import annotations

import asyncio
import atexit
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

log = logging.getLogger("pixelbro_worker.vision")

_AGENT_SCRIPT = Path(__file__).with_name("vision_agent.py")
MAX_LOG_ENTRIES = 60
_BACKOFF_STEPS = (3.0, 10.0, 30.0)


def _locate_voice_runtime() -> Tuple[Optional[Path], Optional[Path]]:
    """Finds the PixelBroVoice venv Python and package directory (Windows `%LOCALAPPDATA%\\PixelBroVoice`
    or `~/.pixelbro_voice`, or `PIXELBRO_VOICE_DIR`). Falls back to current Python if packages exist."""
    candidates: List[Path] = []
    env_dir = (os.environ.get("PIXELBRO_VOICE_DIR") or "").strip()
    if env_dir:
        candidates.append(Path(env_dir).expanduser())
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        candidates.append(Path(local_app) / "PixelBroVoice")
    else:
        candidates.append(Path.home() / ".pixelbro_voice")
        repo_voice = Path(__file__).resolve().parents[3] / "legion_voice"
        if repo_voice.is_dir():
            candidates.append(repo_voice)

    for base in candidates:
        if not base.is_dir():
            continue
        py = base / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        if py.exists() and (base / "pixelbro_voice").is_dir():
            return py, base

    try:
        import pixelbro_voice  # type: ignore
        return Path(sys.executable), Path(pixelbro_voice.__file__).resolve().parent.parent
    except Exception:
        return None, None


class VisionManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._subscribers: List[asyncio.Queue] = []

        self._started_at: float = 0.0
        self._crash_streak: int = 0
        self._next_spawn_at: float = 0.0
        self._restarts: int = 0
        self._turns_count: int = 0
        self._shutting_down: bool = False

        self._available = False
        self._error = ""
        self._state = "standby"
        self._handsfree = False
        self._wake_armed = False
        self._barge_in = False
        self._info: Dict[str, Any] = {
            "paired": False,
            "device_id": "",
            "server_url": os.environ.get("PIXELBRO_SERVER_URL", "https://your-server.example:6969"),
            "voice": "am_michael",
            "speed": 1.15,
            "context_ref": "voice",
            "vision_mode": "smart",
            "wake_phrase": "Hey bro",
            "sleep_phrase": "See ya",
            "stt_model": "small.en",
            "stt_device": "auto",
            "vad_backend": "silero-onnx",
            "voices": [],
        }
        self._frames_meta: Dict[str, Dict[str, Any]] = {
            "camera": {"active": False, "updated_at": 0.0},
            "screen": {"active": False, "updated_at": 0.0},
        }
        self._log: List[Dict[str, Any]] = []
        self._active_reply: Optional[Dict[str, Any]] = None

    def _publish(self, event: Dict[str, Any]) -> None:
        loop = self._loop
        with self._lock:
            subs = list(self._subscribers)
        if not loop or loop.is_closed():
            return
        for q in subs:
            try:
                loop.call_soon_threadsafe(self._enqueue_drop_oldest, q, event)
            except Exception:
                pass

    @staticmethod
    def _enqueue_drop_oldest(q: asyncio.Queue, event: Dict[str, Any]) -> None:
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            try:
                q.get_nowait()
                q.put_nowait(event)
            except Exception:
                pass

    def _ensure_started(self, force: bool = False) -> bool:
        with self._lock:
            if self._shutting_down:
                return False
            if self._proc is not None and self._proc.poll() is None:
                return True
            now = time.monotonic()
            if not force and now < self._next_spawn_at:
                return False

            py, voice_dir = _locate_voice_runtime()
            if py is None or voice_dir is None:
                self._available = False
                self._error = (
                    "PixelBroVoice runtime not found. Install legion_voice (install.ps1) "
                    "into %LOCALAPPDATA%\\PixelBroVoice to enable live voice."
                )
                return False

            env = os.environ.copy()
            prev_pp = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = str(voice_dir) + (os.pathsep + prev_pp if prev_pp else "")
            env["PIXELBRO_VOICE_DIR"] = str(voice_dir)
            env["PYTHONUNBUFFERED"] = "1"
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            try:
                proc = subprocess.Popen(
                    [str(py), str(_AGENT_SCRIPT)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env=env,
                    creationflags=flags,
                )
                self._proc = proc
                self._started_at = now
                self._available = True
                self._error = ""
            except Exception as exc:
                log.warning("Could not start vision voice agent: %s", exc)
                self._available = False
                self._error = "Could not start vision voice agent."
                self._crash_streak += 1
                self._next_spawn_at = now + _BACKOFF_STEPS[min(self._crash_streak - 1, len(_BACKOFF_STEPS) - 1)]
                return False

        threading.Thread(target=self._read_stdout, args=(proc,), daemon=True, name="vision-stdout").start()
        threading.Thread(target=self._read_stderr, args=(proc,), daemon=True, name="vision-stderr").start()
        return True

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        if not proc.stderr:
            return
        for line in proc.stderr:
            txt = line.strip()
            if txt:
                log.info("[vision_agent] %s", txt)

    def _read_stdout(self, proc: subprocess.Popen) -> None:
        if not proc.stdout:
            return
        for raw in proc.stdout:
            line = raw.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            self._handle_event(ev)

        # Subprocess exited — reset live state cleanly and apply crash backoff if it died quickly
        publish_reset = False
        err_note = ""
        with self._lock:
            if self._proc is proc:
                self._proc = None
                self._handsfree = False
                self._wake_armed = False
                self._state = "standby"
                self._active_reply = None
                publish_reset = True
                if not self._shutting_down:
                    ran_sec = time.monotonic() - self._started_at
                    if ran_sec < 12.0:
                        self._crash_streak += 1
                        wait = _BACKOFF_STEPS[min(self._crash_streak - 1, len(_BACKOFF_STEPS) - 1)]
                        self._next_spawn_at = time.monotonic() + wait
                        err_note = self._error or f"Voice agent exited unexpectedly (retrying in {int(wait)}s)."
                        self._error = err_note
                    else:
                        self._crash_streak = 0
        if publish_reset:
            self._publish({"type": "state", "state": "standby", "handsfree": False, "wake_armed": False, "barge_in": self._barge_in})
            if err_note:
                self._publish({"type": "error", "detail": err_note})

    def _handle_event(self, ev: Dict[str, Any]) -> None:
        et = ev.get("type")
        now = time.time()
        with self._lock:
            if et == "ready":
                for k in (
                    "paired", "device_id", "server_url", "voice", "speed", "context_ref",
                    "vision_mode", "wake_phrase", "sleep_phrase", "stt_model", "stt_device",
                    "vad_backend", "voices",
                ):
                    if k in ev:
                        self._info[k] = ev[k]
                if "wake_armed" in ev:
                    self._wake_armed = bool(ev["wake_armed"])
                if "barge_in" in ev:
                    self._barge_in = bool(ev["barge_in"])
                self._available = True
                self._error = ""
                self._crash_streak = 0
            elif et == "state":
                self._state = str(ev.get("state") or "standby")
                self._handsfree = bool(ev.get("handsfree", self._handsfree))
                if "wake_armed" in ev:
                    self._wake_armed = bool(ev["wake_armed"])
                if "barge_in" in ev:
                    self._barge_in = bool(ev["barge_in"])
                if ev.get("stt_device"):
                    self._info["stt_device"] = str(ev["stt_device"])
            elif et == "wake_event":
                kind = str(ev.get("event") or "")
                phrase = str(ev.get("phrase") or "")
                note = (
                    f"Wake word heard (\"{phrase}\") — hands-free active" if kind == "wake"
                    else f"Sleep phrase heard (\"{phrase}\") — hands-free stopped" if kind == "sleep"
                    else "Voice barge-in — interrupted reply" if kind == "barge_in"
                    else phrase
                )
                if note:
                    self._log.append({"role": "system", "text": note, "at": now, "attached": []})
                    self._log = self._log[-MAX_LOG_ENTRIES:]
            elif et == "transcript":
                self._turns_count += 1
                if ev.get("stt_device"):
                    self._info["stt_device"] = str(ev["stt_device"])
                self._log.append({
                    "role": "user",
                    "text": str(ev.get("text") or ""),
                    "at": now,
                    "stt_sec": ev.get("stt_sec"),
                    "attached": list(ev.get("attached") or []),
                })
                self._log = self._log[-MAX_LOG_ENTRIES:]
                self._active_reply = {"role": "assistant", "text": "", "at": now, "first_sec": None, "attached": list(ev.get("attached") or [])}
            elif et == "reply_chunk":
                chunk = str(ev.get("text") or "").strip()
                if self._active_reply is None:
                    self._active_reply = {"role": "assistant", "text": chunk, "at": now, "first_sec": ev.get("first_sec"), "attached": []}
                else:
                    self._active_reply["text"] = (self._active_reply["text"] + " " + chunk).strip()
                    if self._active_reply["first_sec"] is None:
                        self._active_reply["first_sec"] = ev.get("first_sec")
            elif et == "reply_done":
                final_txt = str(ev.get("text") or "").strip()
                if self._active_reply is not None:
                    if not self._active_reply["text"] and final_txt:
                        self._active_reply["text"] = final_txt
                    if self._active_reply["text"]:
                        self._log.append(self._active_reply)
                        self._log = self._log[-MAX_LOG_ENTRIES:]
                    self._active_reply = None
                elif final_txt:
                    self._log.append({"role": "assistant", "text": final_txt, "at": now, "attached": list(ev.get("attached") or [])})
                    self._log = self._log[-MAX_LOG_ENTRIES:]
            elif et == "fatal":
                self._available = False
                self._error = str(ev.get("detail") or "Vision voice agent stopped.")
        self._publish(ev)

    def send(self, payload: Dict[str, Any]) -> bool:
        if not self._ensure_started():
            return False
        with self._lock:
            proc = self._proc
            if not proc or proc.poll() is not None or not proc.stdin:
                return False
            try:
                proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                proc.stdin.flush()
                return True
            except Exception as exc:
                log.warning("Failed sending command to vision_agent: %s", exc)
                return False

    def set_gpu_busy(self, busy: bool) -> bool:
        """Tells an already-running voice agent whether GPU Helper / gaming holds the RTX 5070.
        Returns True if the command was delivered to a live agent (never spawns one)."""
        with self._lock:
            proc = self._proc
            if not proc or proc.poll() is not None or not proc.stdin:
                return False
            try:
                proc.stdin.write(json.dumps({"cmd": "gpu_busy", "busy": bool(busy)}) + "\n")
                proc.stdin.flush()
                return True
            except Exception:
                return False

    def release_gpu(self) -> None:
        self.set_gpu_busy(True)

    def restart(self) -> bool:
        """Cleanly restarts the voice/vision subprocess and clears any crash backoff."""
        self.shutdown(permanent=False)
        with self._lock:
            self._crash_streak = 0
            self._next_spawn_at = 0.0
            self._error = ""
            self._restarts += 1
        ok = self._ensure_started(force=True)
        self._publish({"type": "snapshot", **self.status()})
        return ok

    def status(self) -> Dict[str, Any]:
        self._ensure_started()
        with self._lock:
            return {
                "available": self._available,
                "error": self._error,
                "state": self._state,
                "handsfree": self._handsfree,
                "wake_armed": self._wake_armed,
                "barge_in": self._barge_in,
                "restarts": self._restarts,
                "turns_count": self._turns_count,
                **self._info,
                "frames": {k: dict(v) for k, v in self._frames_meta.items()},
                "log": list(self._log),
                "active_reply": dict(self._active_reply) if self._active_reply else None,
            }

    def update_frame(self, kind: str, data: str, active: bool) -> Dict[str, Any]:
        k = "screen" if kind == "screen" else "camera"
        with self._lock:
            self._frames_meta[k] = {"active": bool(active), "updated_at": time.time() if (active and data) else 0.0}
        self.send({"cmd": "update_frame", "kind": k, "data": data if active else "", "active": bool(active)})
        return {"ok": True, "kind": k, "active": bool(active)}

    def clear_log(self) -> None:
        with self._lock:
            self._log.clear()
            self._active_reply = None

    def shutdown(self, permanent: bool = True) -> None:
        with self._lock:
            if permanent:
                self._shutting_down = True
            proc = self._proc
            self._proc = None
            self._handsfree = False
            self._wake_armed = False
            self._state = "standby"
            self._active_reply = None
        if proc and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.write(json.dumps({"cmd": "shutdown"}) + "\n")
                    proc.stdin.flush()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass

    async def subscribe(self) -> AsyncIterator[bytes]:
        self._loop = asyncio.get_running_loop()
        self._ensure_started()
        q: asyncio.Queue = asyncio.Queue(maxsize=128)
        with self._lock:
            self._subscribers.append(q)
        try:
            snap = {"type": "snapshot", **self.status()}
            yield f"data: {json.dumps(snap, ensure_ascii=False)}\n\n".encode("utf-8")
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=20.0)
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8")
                except asyncio.TimeoutError:
                    yield b": keepalive\n\n"
        finally:
            with self._lock:
                if q in self._subscribers:
                    self._subscribers.remove(q)


vision_manager = VisionManager()
atexit.register(vision_manager.shutdown)
