"""Subprocess voice & vision agent launched by the Legion Vision Module (localui.py).

v2.2.0 hardened architecture:
- Per-capture cancellation Events + `_manual_pending` priority counter so Push-to-Talk,
  text commands, and wake/handsfree transitions NEVER race or starve each other.
- Single unified audio loop supporting Wake Word ("Hey bro" -> starts hands-free voice,
  including one-shot "Hey bro, what's on my screen?") and Sleep Phrase ("see ya" -> stops
  hands-free and returns to low-overhead Silero VAD wake standby).
- Instant Brain KV pre-warm on pure "Hey bro" wake + pre-cached 0 ms Kokoro ack clips.
- Transient HTTP stale-socket retry (recovers seamlessly after laptop sleep/wake or VPS restart).
- Immediate RTX 5070 VRAM release (`release_gpu`) when GPU Helper is paused for gaming.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

_DLL_HANDLES: List[Any] = []


def _register_windows_cuda_dlls() -> None:
    if sys.platform != "win32":
        return
    from pathlib import Path
    extra: List[str] = []
    for base in list(sys.path):
        if not base:
            continue
        nv = Path(base) / "nvidia"
        if not nv.is_dir():
            continue
        for sub in nv.iterdir():
            for cand in (sub / "bin", sub / "lib"):
                if cand.is_dir():
                    s = str(cand.resolve())
                    if s not in extra:
                        extra.append(s)
                        try:
                            _DLL_HANDLES.append(os.add_dll_directory(s))
                        except Exception:
                            pass
    if extra:
        os.environ["PATH"] = os.pathsep.join(extra) + os.pathsep + os.environ.get("PATH", "")


_register_windows_cuda_dlls()

_OUT_LOCK = threading.Lock()


def emit(event: Dict[str, Any]) -> None:
    line = json.dumps(event, ensure_ascii=False)
    with _OUT_LOCK:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


_VISION_ANY_RE = re.compile(
    r"\b(look|see|seeing|saw|watch|watching|view|this|that|holding|hold|wearing|desk|room|behind me|"
    r"in front|what is this|what'?s this|what am i|check this|show you|showing|color|colour|read this|"
    r"screen|monitor|window|display|code|error|browser|tab|camera|webcam|face|hand|object)\b",
    re.I,
)
_SCREEN_CUE_RE = re.compile(r"\b(screen|monitor|window|display|browser|tab|desktop|app|code|error|page|website|terminal)\b", re.I)
_CAMERA_CUE_RE = re.compile(r"\b(camera|webcam|holding|hold|desk|room|wearing|behind me|in front|face|hand|object|look at me)\b", re.I)

FRAME_FRESH_SEC = 18.0
WAKE_MIN_RMS = 0.007  # Ignore tiny background hum bursts before waking Whisper
POST_SPEECH_COOLDOWN_SEC = 0.75  # Strictly keep mic closed until Windows/speaker audio tail & room echo settle

DEFAULT_WAKE_PHRASES = (
    "hey bro",
    "hey pixelbro",
    "hey pixel bro",
    "wake up bro",
    "wake up pixelbro",
    "wake up pixel bro",
)

DEFAULT_SLEEP_PHRASES = (
    "see ya",
    "see you",
    "cya",
    "c ya",
    "see ya later",
    "see you later",
    "see ya bro",
    "see you bro",
    "bye bro",
    "goodbye bro",
    "goodbye pixelbro",
    "stop listening",
    "go to sleep",
)


def _norm_phrase(text: str) -> str:
    s = (text or "").lower().strip()
    s = re.sub(r"[\"'`]+", "", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def match_wake_phrase(text: str, phrases: Iterable[str] = DEFAULT_WAKE_PHRASES) -> Tuple[bool, str]:
    raw = (text or "").strip()
    norm = _norm_phrase(raw)
    if not norm:
        return False, ""
    ordered = sorted({_norm_phrase(p) for p in phrases if _norm_phrase(p)}, key=len, reverse=True)
    for phrase in ordered:
        if norm == phrase:
            return True, ""
        if norm.startswith(phrase + " "):
            words_n = len(phrase.split())
            m = re.match(r"^\W*(?:\w+\W+){" + str(words_n) + r"}(.*)$", raw, re.S)
            remainder = (m.group(1) if m else norm[len(phrase):]).lstrip(" ,.!?;:-").strip()
            return True, remainder
    return False, ""


def match_sleep_phrase(text: str, phrases: Iterable[str] = DEFAULT_SLEEP_PHRASES) -> bool:
    norm = _norm_phrase(text)
    if not norm:
        return False
    if len(norm.split()) > 7:
        return False
    ordered = sorted({_norm_phrase(p) for p in phrases if _norm_phrase(p)}, key=len, reverse=True)
    for phrase in ordered:
        if norm == phrase or norm.startswith(phrase + " ") or norm.endswith(" " + phrase):
            return True
    return False


_SAFE_SHORT_USER_WORDS = frozenset({
    "yes", "yeah", "yep", "yup", "no", "nope", "nah", "ok", "okay", "sure",
    "thanks", "thank", "cool", "nice", "great", "awesome", "stop", "wait",
    "what", "why", "how", "who", "where", "when", "really", "actually", "hey",
})
_ECHO_STOPWORDS = frozenset({
    "a", "an", "the", "i", "im", "you", "your", "it", "its", "is", "are", "was",
    "to", "of", "in", "on", "at", "for", "and", "or", "but", "so", "that", "this",
    "be", "do", "can", "my", "me", "we",
})


def is_self_echo(
    transcript: str,
    last_spoken: str,
    elapsed_sec: float,
    *,
    last_was_ack: bool = False,
) -> bool:
    """Detects when the microphone picked up PixelBro's own spoken output from speakers/echo."""
    if not transcript or not last_spoken or elapsed_sec > 6.0:
        return False
    if match_sleep_phrase(transcript):
        return False
    t_norm = _norm_phrase(transcript)
    s_norm = _norm_phrase(last_spoken)
    if not t_norm or not s_norm:
        return False
    t_words = t_norm.split()
    s_words = s_norm.split()
    if not t_words or not s_words:
        return False
    if last_was_ack and elapsed_sec <= 1.4 and t_norm == s_norm:
        return True
    if len(t_words) == 1 and t_words[0] in _SAFE_SHORT_USER_WORDS:
        return False
    if len(t_words) == 2 and all(w in _SAFE_SHORT_USER_WORDS for w in t_words):
        return False
    if len(t_words) >= 2 and f" {t_norm} " in f" {s_norm} ":
        return True
    if len(t_words) <= 2 and elapsed_sec <= 2.5:
        tail = set(s_words[-4:])
        if all(w in tail for w in t_words):
            return True
    if len(t_words) >= 3:
        s_set = set(s_words)
        if (sum(1 for w in t_words if w in s_set) / len(t_words)) >= 0.60:
            return True
        content_t = [w for w in t_words if w not in _ECHO_STOPWORDS]
        if len(content_t) >= 2 and (sum(1 for w in content_t if w in s_set) / len(content_t)) >= 0.65:
            return True
    return False


def _clean_b64(raw: str) -> str:
    s = (raw or "").strip()
    if s.startswith("data:") and "," in s:
        s = s.split(",", 1)[1].strip()
    return s


class _InlineBargeIn:
    """Self-contained barge-in monitor (used when pixelbro_voice.wake isn't installed yet)."""

    def __init__(self, sample_rate: int = 16000, input_device: Optional[Any] = None) -> None:
        self.sample_rate = sample_rate
        self.input_device = input_device
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self, on_barge_in) -> None:
        self.stop()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, args=(on_barge_in,), daemon=True, name="barge-in")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.5)
        self._thread = None

    def _run(self, on_barge_in) -> None:
        try:
            import numpy as np
            import sounddevice as sd
            from pixelbro_voice.audio import VAD_FRAME_SAMPLES, VoiceActivityDetector
        except Exception:
            return
        vad = VoiceActivityDetector(sample_rate=self.sample_rate, threshold=0.78, energy_threshold=0.045)
        frame_samples = VAD_FRAME_SAMPLES if self.sample_rate == 16000 else int(self.sample_rate * 0.032)
        needed = 10  # ~320 ms sustained speech
        grace_until = time.monotonic() + 0.35
        hits = 0

        def cb(indata, _frames, _t, _st) -> None:
            nonlocal hits
            if self._stop.is_set() or time.monotonic() < grace_until:
                return
            frame = indata[:, 0]
            if len(frame) != frame_samples:
                return
            rms = float(np.sqrt(np.mean(frame * frame) + 1e-12))
            if rms >= 0.045 and vad.is_speech(frame.copy()):
                hits += 1
                if hits >= needed:
                    self._stop.set()
                    try:
                        on_barge_in()
                    except Exception:
                        pass
            else:
                hits = max(0, hits - 1)

        try:
            with sd.InputStream(
                samplerate=self.sample_rate, channels=1, dtype="float32",
                blocksize=frame_samples, device=self.input_device, callback=cb,
            ):
                while not self._stop.is_set():
                    time.sleep(0.03)
        except Exception:
            pass


class _SafeAudioPlayer:
    """Self-contained OutputStream audio player (works immediately via 1-click Legion Update even
    if %LOCALAPPDATA%\\PixelBroVoice still has older Slice 1 audio.py). Drains Windows/Bluetooth
    output buffers with trailing silence and stamps `last_spoke_ended_at` for echo protection."""

    def __init__(self, output_device: Optional[Any] = None) -> None:
        self.output_device = output_device
        self.is_speaking = threading.Event()
        self.last_spoke_ended_at: float = 0.0
        self._abort = threading.Event()
        self._lock = threading.Lock()

    def stop(self) -> None:
        self._abort.set()

    def clear_abort(self) -> None:
        self._abort.clear()

    def _write_chunked(self, stream: Any, arr: Any, sample_rate: int) -> None:
        import numpy as np
        if arr is None or len(arr) == 0 or self._abort.is_set():
            return
        mono = np.ascontiguousarray(arr, dtype=np.float32).reshape(-1, 1)
        step = max(256, int(sample_rate * 0.04))
        for i in range(0, len(mono), step):
            if self._abort.is_set():
                return
            stream.write(mono[i:i + step])

    def open_stream(self, sample_rate: int = 24000) -> Any:
        import sounddevice as sd
        stream = sd.OutputStream(
            samplerate=sample_rate, channels=1, dtype="float32",
            device=self.output_device, latency="high",
        )
        stream.start()
        return stream

    def drain_and_close(self, stream: Any, sample_rate: int = 24000, tail_sec: float = 0.55) -> None:
        import numpy as np
        try:
            if not self._abort.is_set() and tail_sec > 0:
                pad = np.zeros(int(sample_rate * tail_sec), dtype=np.float32)
                self._write_chunked(stream, pad, sample_rate)
        except Exception:
            pass
        for fn in (stream.stop, stream.close):
            try:
                fn()
            except Exception:
                pass

    def play(self, samples: Any, sample_rate: int, mark_speaking: bool = True, tail_sec: float = 0.50) -> None:
        import numpy as np
        if samples is None or len(samples) == 0 or self._abort.is_set():
            return
        arr = np.asarray(samples, dtype=np.float32)
        with self._lock:
            if self._abort.is_set():
                return
            if mark_speaking:
                self.is_speaking.set()
            stream = None
            try:
                stream = self.open_stream(sample_rate)
                self._write_chunked(stream, arr, sample_rate)
            finally:
                if stream is not None:
                    self.drain_and_close(stream, sample_rate, tail_sec=tail_sec)
                self.last_spoke_ended_at = time.monotonic()
                if mark_speaking:
                    self.is_speaking.clear()

    def chime(self, kind: str = "listen", enabled: bool = True) -> None:
        if not enabled:
            return
        try:
            import numpy as np
            sr = 24000
            notes = [(587.33, 0.075), (880.0, 0.11)] if kind == "listen" else [(659.25, 0.06), (523.25, 0.09)]
            chunks = []
            for freq, dur in notes:
                n = int(sr * dur)
                t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float32)
                env = np.maximum(0.0, np.sin(np.pi * np.linspace(0.0, 1.0, n, dtype=np.float32))) ** 1.4
                chunks.append((0.14 * env * np.sin(2.0 * np.pi * freq * t)).astype(np.float32))
                chunks.append(np.zeros(int(sr * 0.015), dtype=np.float32))
            self.play(np.concatenate(chunks), sr, mark_speaking=False, tail_sec=0.12)
        except Exception:
            pass


class _SafeStreamingSpeaker:
    """Zero-deadlock persistent OutputStream speaker with player._lock serialization."""

    def __init__(self, tts: Any, player: _SafeAudioPlayer) -> None:
        import queue
        self.tts = tts
        self.player = player
        self._q_mod = queue
        self._text_q: Any = queue.Queue()
        self._audio_q: Any = queue.Queue(maxsize=4)
        self._abort = threading.Event()
        self._synth_thread: Optional[threading.Thread] = None
        self._play_thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._abort.clear()
        self.player.clear_abort()
        self._synth_thread = threading.Thread(target=self._synth_worker, daemon=True, name="kokoro-synth")
        self._play_thread = threading.Thread(target=self._play_worker, daemon=True, name="kokoro-play")
        self._synth_thread.start()
        self._play_thread.start()

    def enqueue(self, sentence: str) -> None:
        s = (sentence or "").strip()
        if s and not self._abort.is_set():
            self._text_q.put(s)

    def finish(self) -> None:
        self._text_q.put(None)
        if self._synth_thread:
            self._synth_thread.join(timeout=8.0)
        if self._play_thread:
            self._play_thread.join(timeout=8.0)

    def _put_audio_safe(self, item: Any) -> None:
        if item is None:
            while True:
                try:
                    self._audio_q.put_nowait(None)
                    return
                except self._q_mod.Full:
                    try:
                        self._audio_q.get_nowait()
                    except self._q_mod.Empty:
                        return
        while not self._abort.is_set():
            try:
                self._audio_q.put(item, timeout=0.08)
                return
            except self._q_mod.Full:
                continue

    def abort(self) -> None:
        self._abort.set()
        self.player.stop()
        for q in (self._text_q, self._audio_q):
            while not q.empty():
                try:
                    q.get_nowait()
                except self._q_mod.Empty:
                    break
        self._text_q.put(None)
        self._put_audio_safe(None)

    def _synth_worker(self) -> None:
        try:
            while True:
                item = self._text_q.get()
                if item is None or self._abort.is_set():
                    break
                try:
                    samples, sr = self.tts.synthesize(item)
                    if not self._abort.is_set() and len(samples) > 0:
                        self._put_audio_safe((samples, sr))
                except Exception as exc:
                    emit({"type": "error", "detail": f"TTS error: {exc}"})
        finally:
            self._put_audio_safe(None)

    def _play_worker(self) -> None:
        import numpy as np
        stream = None
        stream_sr = 0
        locked = False
        try:
            while True:
                item = self._audio_q.get()
                if item is None or self._abort.is_set():
                    break
                samples, sr = item
                if stream is not None and sr != stream_sr:
                    self.player.drain_and_close(stream, stream_sr, tail_sec=0.25)
                    stream = None
                if stream is None:
                    self.player._lock.acquire()
                    locked = True
                    if self._abort.is_set():
                        break
                    self.player.is_speaking.set()
                    stream = self.player.open_stream(sr)
                    stream_sr = sr
                self.player._write_chunked(stream, samples, sr)
                gap = np.zeros(int(sr * 0.06), dtype=np.float32)
                self.player._write_chunked(stream, gap, sr)
        finally:
            if stream is not None:
                self.player.drain_and_close(stream, stream_sr or 24000, tail_sec=0.55)
            self.player.last_spoke_ended_at = time.monotonic()
            self.player.is_speaking.clear()
            if locked:
                self.player._lock.release()


class VisionVoiceAgent:
    def __init__(self) -> None:
        from pixelbro_voice import auth, config
        from pixelbro_voice.audio import VoiceActivityDetector, capture_utterance
        from pixelbro_voice.client import PixelBroClient
        from pixelbro_voice.stt import FasterWhisperSTT
        from pixelbro_voice.tts import KokoroTTS
        try:
            from pixelbro_voice.tts import MALE_VOICES, lang_for_voice
        except ImportError:
            MALE_VOICES = {
                "am_michael": ("en-us", "American male — warm, natural"),
                "am_fenrir": ("en-us", "American male — deep, confident"),
                "am_onyx": ("en-us", "American male — smooth, lower pitch"),
                "am_adam": ("en-us", "American male — crisp"),
                "bm_george": ("en-gb", "British male — Jarvis style"),
            }
            def lang_for_voice(v: str, fallback: str = "en-us") -> str:
                return "en-gb" if (v or "").startswith("b") else "en-us"
        try:
            from pixelbro_voice.wake import BargeInMonitor
        except ImportError:
            BargeInMonitor = _InlineBargeIn

        self.auth = auth
        self.config_mod = config
        self.capture_utterance = capture_utterance
        self.StreamingSpeaker = _SafeStreamingSpeaker
        self.MALE_VOICES = MALE_VOICES
        self.lang_for_voice = lang_for_voice
        self.PixelBroClient = PixelBroClient
        self.KokoroTTS = KokoroTTS

        self.cfg = config.load()
        self.client = PixelBroClient(self.cfg)
        self.player = _SafeAudioPlayer(output_device=self.cfg.get("output_device"))
        self.vad = VoiceActivityDetector(
            sample_rate=int(self.cfg.get("sample_rate") or 16000),
            threshold=float(self.cfg.get("vad_threshold") or 0.5),
            energy_threshold=float(self.cfg.get("energy_threshold") or 0.015),
        )
        self.stt = FasterWhisperSTT(self.cfg)
        self.tts = KokoroTTS(self.cfg)
        self.barge_in_mon = BargeInMonitor(
            sample_rate=int(self.cfg.get("sample_rate") or 16000),
            input_device=self.cfg.get("input_device"),
        )

        self._lock = threading.Lock()
        self._turn_lock = threading.Lock()
        self._speaker: Optional[Any] = None
        self._handsfree = threading.Event()
        self._wake_armed = threading.Event()
        self._barge_in = threading.Event()
        self._gpu_busy = threading.Event()
        self._shutdown = threading.Event()
        self._active_capture_cancel: Optional[threading.Event] = None
        self._manual_pending = 0
        self._state = "standby"
        self._audio_thread: Optional[threading.Thread] = None

        self._last_spoken_text: str = ""
        self._last_spoken_was_ack: bool = False
        self._last_spoke_at: float = 0.0

        self._wake_phrases = tuple(self.cfg.get("wake_phrases") or DEFAULT_WAKE_PHRASES)
        self._sleep_phrases = tuple(self.cfg.get("sleep_phrases") or DEFAULT_SLEEP_PHRASES)
        if bool(self.cfg.get("barge_in_enabled", False)):
            self._barge_in.set()

        self._acks: Dict[str, Tuple[Any, int]] = {}  # "wake" | "sleep" -> (samples, sr)
        self._vision_mode = "smart"  # smart | always | off
        self._frames: Dict[str, Dict[str, Any]] = {
            "camera": {"data": "", "at": 0.0, "active": False},
            "screen": {"data": "", "at": 0.0, "active": False},
        }

    def _stt_device_label(self) -> str:
        dev = getattr(self.stt, "_active_device", "") or getattr(self.stt, "active_device", "")
        return str(dev or "auto").lower()

    def _cancel_active_capture(self) -> None:
        with self._lock:
            ev = self._active_capture_cancel
        if ev is not None:
            ev.set()

    def _set_state(self, state: str) -> None:
        self._state = state
        emit({
            "type": "state",
            "state": state,
            "handsfree": self._handsfree.is_set(),
            "wake_armed": self._wake_armed.is_set(),
            "barge_in": self._barge_in.is_set(),
            "stt_device": self._stt_device_label(),
        })

    def _is_paired(self) -> bool:
        return bool(self.cfg.get("device_id")) or self.auth.is_local_host_url(self.cfg.get("server_url") or "")

    def _emit_ready(self) -> None:
        emit({
            "type": "ready",
            "paired": self._is_paired(),
            "device_id": self.cfg.get("device_id") or "",
            "server_url": self.cfg.get("server_url") or "",
            "voice": self.tts.voice,
            "speed": self.tts.speed,
            "context_ref": self.client.context_ref,
            "vision_mode": self._vision_mode,
            "wake_armed": self._wake_armed.is_set(),
            "barge_in": self._barge_in.is_set(),
            "wake_phrase": "Hey bro",
            "sleep_phrase": "See ya",
            "stt_model": self.stt.model_size,
            "stt_device": self._stt_device_label(),
            "vad_backend": self.vad.backend,
            "voices": [{"id": k, "lang": v[0], "desc": v[1]} for k, v in self.MALE_VOICES.items()],
        })

    def _rebuild_acks(self) -> None:
        """Pre-synthesizes tiny wake/sleep acknowledgements in RAM for 0 ms playback."""
        try:
            wake_audio = self.tts.synthesize("Yeah?")
            sleep_audio = self.tts.synthesize("See ya.")
            with self._lock:
                self._acks["wake"] = wake_audio
                self._acks["sleep"] = sleep_audio
        except Exception:
            pass

    def _play_ack(self, key: str) -> None:
        with self._lock:
            clip = self._acks.get(key)
        if clip and len(clip[0]) > 0:
            self.player.clear_abort()
            self.player.play(clip[0], clip[1], mark_speaking=True, tail_sec=0.35)
            self._last_spoken_text = "Yeah?" if key == "wake" else "See ya."
            self._last_spoken_was_ack = True
            self._last_spoke_at = time.monotonic()

    def _fire_brain_warm(self) -> None:
        with self._lock:
            client = self.client
        if self._is_paired() and hasattr(client, "warm"):
            threading.Thread(target=client.warm, daemon=True, name="brain-warm").start()

    def warmup_background(self) -> None:
        def _run() -> None:
            self._fire_brain_warm()
            try:
                self.tts.ensure_loaded()
                self._rebuild_acks()
            except Exception as exc:
                emit({"type": "error", "detail": f"Kokoro TTS warmup failed: {exc}"})
            try:
                if hasattr(self.stt, "warmup"):
                    self.stt.warmup()
            except Exception as exc:
                emit({"type": "error", "detail": f"Faster-Whisper warmup failed: {exc}"})
            if self._is_paired() and bool(self.cfg.get("wake_armed_on_start", True)):
                self._wake_armed.set()
                self._ensure_audio_loop()
            self._emit_ready()

        threading.Thread(target=_run, daemon=True, name="vision-warmup").start()

    def _select_frames(self, prompt: str, explicit_attach: Optional[List[str]] = None) -> List[Dict[str, str]]:
        now = time.time()
        with self._lock:
            avail = {
                k: v["data"]
                for k, v in self._frames.items()
                if v.get("active") and v.get("data") and (now - float(v.get("at") or 0.0)) <= FRAME_FRESH_SEC
            }
            mode = self._vision_mode

        if not avail:
            return []
        if explicit_attach is not None:
            return [{"label": k, "data": avail[k]} for k in explicit_attach if k in avail]
        if mode == "off":
            return []
        if mode == "always":
            return [{"label": k, "data": avail[k]} for k in ("camera", "screen") if k in avail]

        if not _VISION_ANY_RE.search(prompt or ""):
            return []
        wants_screen = bool(_SCREEN_CUE_RE.search(prompt or ""))
        wants_cam = bool(_CAMERA_CUE_RE.search(prompt or ""))
        chosen: List[str] = []
        if wants_cam and "camera" in avail:
            chosen.append("camera")
        if wants_screen and "screen" in avail:
            chosen.append("screen")
        if not chosen:
            chosen = [k for k in ("camera", "screen") if k in avail]
        return [{"label": k, "data": avail[k]} for k in chosen]

    def _stream_turn_with_images(self, text: str, images: List[Dict[str, str]]):
        import httpx

        with self._lock:
            c = self.client
        c._ensure_auth()
        payload: Dict[str, Any] = {
            "text": text,
            "source": "legion_vision",
            "mode": "voice",
            "context_ref": c.context_ref,
            "detach_heavy": True,
            "stream": True,
        }
        if images:
            payload["images"] = images

        transient = (httpx.RemoteProtocolError, httpx.ReadError, httpx.ConnectError, httpx.WriteError)
        for attempt in range(2):
            yielded = False
            try:
                with c._client.stream("POST", "/api/v1/assistant/turn", json=payload) as resp:
                    c._sync_cookie(resp)
                    if resp.status_code == 401 and attempt == 0 and not c._is_local and c.device_id:
                        c._ensure_auth(force_relogin=True)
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
                            continue
                        yielded = True
                        yield ev
                    return
            except transient:
                if attempt == 0 and not yielded:
                    if hasattr(c, "_reset_client"):
                        c._reset_client()
                    else:
                        try:
                            c._client.close()
                        except Exception:
                            pass
                        c._client = httpx.Client(
                            base_url=c.server_url, verify=c.verify_tls,
                            timeout=httpx.Timeout(connect=10.0, read=120.0, write=15.0, pool=10.0),
                            headers={"User-Agent": self.auth.USER_AGENT},
                        )
                        if c._cookie:
                            c._client.cookies.set(self.auth.COOKIE_NAME, c._cookie)
                    continue
                raise

    def _abort_speech(self) -> None:
        with self._lock:
            sp = self._speaker
        if sp:
            sp.abort()
        else:
            self.player.stop()

    def execute_turn(
        self,
        text: str,
        *,
        speak: bool = True,
        explicit_attach: Optional[List[str]] = None,
        stt_sec: Optional[float] = None,
    ) -> bool:
        """Executes one Brain turn and speaks reply via Kokoro. Returns True if interrupted by barge-in."""
        clean = (text or "").strip()
        if not clean:
            return False
        images = self._select_frames(clean, explicit_attach=explicit_attach)
        attached_labels = [im["label"] for im in images]
        emit({
            "type": "transcript",
            "text": clean,
            "stt_sec": round(stt_sec, 2) if stt_sec is not None else None,
            "attached": attached_labels,
            "stt_device": self._stt_device_label(),
        })
        self._set_state("thinking")

        speaker = None
        barged_in = threading.Event()
        if speak:
            speaker = self.StreamingSpeaker(self.tts, self.player)
            with self._lock:
                self._speaker = speaker
            speaker.start()

        def _on_barge() -> None:
            barged_in.set()
            emit({"type": "wake_event", "event": "barge_in", "detail": "Interrupted speech"})
            self._abort_speech()

        barge_started = False
        t0 = time.monotonic()
        first_at: Optional[float] = None
        done_ev: Dict[str, Any] = {}
        spoken_parts: List[str] = []
        try:
            for ev in self._stream_turn_with_images(clean, images):
                if barged_in.is_set() or self._shutdown.is_set():
                    break
                et = ev.get("type")
                if et == "sentence":
                    sent = str(ev.get("text") or "").strip()
                    if sent:
                        spoken_parts.append(sent)
                        if first_at is None:
                            first_at = time.monotonic() - t0
                            self._set_state("speaking")
                            if speak and self._barge_in.is_set() and not barge_started:
                                barge_started = True
                                self.barge_in_mon.start(_on_barge)
                        emit({"type": "reply_chunk", "text": sent, "first_sec": round(first_at, 2)})
                        if speaker:
                            speaker.enqueue(sent)
                elif et == "accepted":
                    spoken = str(ev.get("spoken") or "").strip()
                    if spoken:
                        spoken_parts.append(spoken)
                        if first_at is None:
                            first_at = time.monotonic() - t0
                            self._set_state("speaking")
                        emit({"type": "reply_chunk", "text": spoken, "first_sec": round(first_at, 2)})
                        if speaker:
                            speaker.enqueue(spoken)
                elif et == "abort":
                    spoken_parts.clear()
                    if speaker:
                        speaker.abort()
                        speaker = self.StreamingSpeaker(self.tts, self.player)
                        with self._lock:
                            self._speaker = speaker
                        speaker.start()
                elif et == "error":
                    detail = str(ev.get("detail") or "Brain error")
                    emit({"type": "error", "detail": detail})
                    if speaker:
                        speaker.enqueue("Sorry, I hit a snag reaching PixelBro.")
                elif et == "done":
                    done_ev = ev
        except Exception as exc:
            emit({"type": "error", "detail": str(exc)})
        finally:
            if speaker:
                speaker.finish()
                with self._lock:
                    if self._speaker is speaker:
                        self._speaker = None
            self.barge_in_mon.stop()
            final_spoken = " ".join(spoken_parts).strip() or str(done_ev.get("spoken") or done_ev.get("reply") or "")
            if speak and final_spoken:
                self._last_spoken_text = final_spoken
                self._last_spoken_was_ack = False
                self._last_spoke_at = time.monotonic()
            emit({
                "type": "reply_done",
                "text": final_spoken,
                "accepted": bool(done_ev.get("accepted")),
                "chat_id": str(done_ev.get("chat_id") or ""),
                "attached": attached_labels,
                "interrupted": barged_in.is_set(),
            })
            self._set_state(self._idle_state())
        return barged_in.is_set()

    def _idle_state(self) -> str:
        if self._handsfree.is_set():
            return "listening"
        if self._wake_armed.is_set():
            return "wake_armed"
        return "standby"

    def _capture_and_transcribe(
        self,
        *,
        state_name: str,
        play_chime: bool,
        silence_ms: int,
        max_record_sec: float,
        timeout_sec: float,
        min_rms: float = 0.0,
    ) -> Tuple[str, float]:
        cancel_ev = threading.Event()
        with self._lock:
            self._active_capture_cancel = cancel_ev
        try:
            # Strict acoustic mute window: NEVER open the mic while PixelBro is speaking OR while
            # speaker hardware buffers + room reverberation are still draining!
            while not cancel_ev.is_set() and not self._shutdown.is_set():
                if self.player.is_speaking.is_set():
                    time.sleep(0.04)
                    continue
                last_end = max(self._last_spoke_at, getattr(self.player, "last_spoke_ended_at", 0.0))
                since = time.monotonic() - last_end
                if since < POST_SPEECH_COOLDOWN_SEC:
                    time.sleep(min(0.04, POST_SPEECH_COOLDOWN_SEC - since))
                    continue
                break
            if cancel_ev.is_set() or self._shutdown.is_set():
                return "", 0.0
            self._set_state(state_name)
            if play_chime and bool(self.cfg.get("chimes_enabled", True)):
                self.player.clear_abort()
                self.player.chime("listen", enabled=True)
                time.sleep(0.06)

            audio = self.capture_utterance(
                self.vad,
                sample_rate=int(self.cfg.get("sample_rate") or 16000),
                input_device=self.cfg.get("input_device"),
                silence_ms=silence_ms,
                pre_roll_ms=int(self.cfg.get("pre_roll_ms") or 280),
                min_speech_ms=int(self.cfg.get("min_speech_ms") or 220),
                max_record_sec=max_record_sec,
                start_timeout_sec=timeout_sec,
                stop_event=cancel_ev,
            )
            if audio is None or cancel_ev.is_set() or self._shutdown.is_set():
                return "", 0.0
            if min_rms > 0.0:
                import numpy as np
                rms = float(np.sqrt(np.mean(audio * audio) + 1e-12))
                if rms < min_rms:
                    return "", 0.0
            if play_chime and bool(self.cfg.get("chimes_enabled", True)):
                threading.Thread(target=self.player.chime, args=("done", True), daemon=True).start()
            if state_name != "wake_armed":
                self._set_state("transcribing")
            t0 = time.monotonic()
            text = self.stt.transcribe(audio)
            return text, time.monotonic() - t0
        finally:
            with self._lock:
                if self._active_capture_cancel is cancel_ev:
                    self._active_capture_cancel = None

    def _ensure_audio_loop(self) -> None:
        with self._lock:
            if self._audio_thread is not None and self._audio_thread.is_alive():
                return
            self._audio_thread = threading.Thread(target=self._audio_loop, daemon=True, name="vision-audio-loop")
            self._audio_thread.start()

    def _audio_loop(self) -> None:
        """Single unified mic loop: handles Wake Standby ('Hey bro') and Hands-Free ('see ya'),
        always yielding immediately to manual Push-to-Talk or text commands."""
        while (self._handsfree.is_set() or self._wake_armed.is_set()) and not self._shutdown.is_set():
            # Yield cleanly whenever a manual Push-to-Talk or text turn is waiting
            if self._manual_pending > 0:
                time.sleep(0.05)
                continue
            if not self._turn_lock.acquire(timeout=0.4):
                continue
            try:
                if self._manual_pending > 0 or self._shutdown.is_set():
                    continue
                if self._handsfree.is_set():
                    text, stt_sec = self._capture_and_transcribe(
                        state_name="listening",
                        play_chime=False,
                        silence_ms=int(self.cfg.get("silence_ms") or 650),
                        max_record_sec=float(self.cfg.get("max_record_sec") or 25.0),
                        timeout_sec=4.0,
                    )
                    if not text or not self._handsfree.is_set():
                        continue
                    # Reject residual speaker echo of PixelBro's own reply
                    since_spoke = time.monotonic() - self._last_spoke_at
                    if is_self_echo(text, self._last_spoken_text, since_spoke, last_was_ack=self._last_spoken_was_ack):
                        continue
                    if match_sleep_phrase(text, self._sleep_phrases):
                        emit({"type": "wake_event", "event": "sleep", "phrase": text})
                        self._handsfree.clear()
                        self._play_ack("sleep")
                        if bool(self.cfg.get("chimes_enabled", True)):
                            self.player.chime("done", enabled=True)
                        self._set_state(self._idle_state())
                        time.sleep(0.2)
                        continue
                    woke, rem = match_wake_phrase(text, self._wake_phrases)
                    if woke:
                        if not rem:
                            self._play_ack("wake")
                            continue
                        text = rem
                    interrupted = self.execute_turn(text, speak=True, stt_sec=stt_sec)
                    time.sleep(0.05 if interrupted else 0.14)
                elif self._wake_armed.is_set():
                    text, stt_sec = self._capture_and_transcribe(
                        state_name="wake_armed",
                        play_chime=False,
                        silence_ms=520,
                        max_record_sec=6.0,
                        timeout_sec=3.0,
                        min_rms=WAKE_MIN_RMS,
                    )
                    if not text or self._handsfree.is_set() or not self._wake_armed.is_set():
                        continue
                    woke, remainder = match_wake_phrase(text, self._wake_phrases)
                    if not woke:
                        continue
                    self._handsfree.set()
                    emit({"type": "wake_event", "event": "wake", "phrase": text, "remainder": remainder})
                    if bool(self.cfg.get("chimes_enabled", True)):
                        self.player.clear_abort()
                        self.player.chime("listen", enabled=True)
                    if remainder:
                        self.execute_turn(remainder, speak=True, stt_sec=stt_sec)
                        time.sleep(0.14)
                    else:
                        # Pre-warm Mac Ollama KV cache right as "Yeah?" plays for sub-second first reply!
                        self._fire_brain_warm()
                        self._play_ack("wake")
                        self._set_state("listening")
                        time.sleep(0.08)
            except Exception as exc:
                emit({"type": "error", "detail": str(exc)})
                time.sleep(0.4)
            finally:
                self._turn_lock.release()
        self._set_state("standby")

    def listen_once(self) -> None:
        with self._lock:
            self._manual_pending += 1
        self._cancel_active_capture()
        acquired = False
        try:
            acquired = self._turn_lock.acquire(timeout=3.0)
            if not acquired:
                return
            text, stt_sec = self._capture_and_transcribe(
                state_name="listening",
                play_chime=True,
                silence_ms=int(self.cfg.get("silence_ms") or 650),
                max_record_sec=float(self.cfg.get("max_record_sec") or 25.0),
                timeout_sec=10.0,
            )
            if not text:
                self._set_state(self._idle_state())
                return
            if self._handsfree.is_set() and match_sleep_phrase(text, self._sleep_phrases):
                emit({"type": "wake_event", "event": "sleep", "phrase": text})
                self._handsfree.clear()
                self._play_ack("sleep")
                self._set_state(self._idle_state())
                return
            self.execute_turn(text, speak=True, stt_sec=stt_sec)
        except Exception as exc:
            emit({"type": "error", "detail": str(exc)})
            self._set_state(self._idle_state())
        finally:
            if acquired:
                self._turn_lock.release()
            with self._lock:
                self._manual_pending = max(0, self._manual_pending - 1)

    def handle_command(self, msg: Dict[str, Any]) -> None:
        cmd = str(msg.get("cmd") or "").strip().lower()
        if cmd == "update_frame":
            kind = str(msg.get("kind") or "").lower()
            if kind in ("camera", "screen"):
                active = bool(msg.get("active", True))
                data = _clean_b64(str(msg.get("data") or "")) if active else ""
                with self._lock:
                    self._frames[kind] = {"data": data, "at": time.time() if data else 0.0, "active": active}
        elif cmd == "start_handsfree":
            self._handsfree.set()
            self._cancel_active_capture()
            self._ensure_audio_loop()
            self._fire_brain_warm()
            self._set_state("listening")
        elif cmd == "stop_handsfree":
            self._handsfree.clear()
            self._cancel_active_capture()
            self._set_state(self._idle_state())
        elif cmd == "set_wake":
            enabled = bool(msg.get("enabled", True))
            self.cfg["wake_armed_on_start"] = enabled
            self.config_mod.save(self.cfg)
            if enabled:
                self._wake_armed.set()
                self._ensure_audio_loop()
            else:
                self._wake_armed.clear()
                if not self._handsfree.is_set():
                    self._cancel_active_capture()
            self._set_state(self._idle_state())
        elif cmd == "set_barge_in":
            enabled = bool(msg.get("enabled", False))
            self.cfg["barge_in_enabled"] = enabled
            self.config_mod.save(self.cfg)
            if enabled:
                self._barge_in.set()
            else:
                self._barge_in.clear()
                self.barge_in_mon.stop()
            self._set_state(self._state)
        elif cmd in ("release_gpu", "gpu_busy"):
            busy = True if cmd == "release_gpu" else bool(msg.get("busy", True))
            if busy:
                self._gpu_busy.set()
                # Force STT onto CPU int8 while GPU Helper / gaming holds the RTX 5070
                self.stt.requested_device = "cpu"
                if hasattr(self.stt, "release_gpu"):
                    threading.Thread(target=self.stt.release_gpu, daemon=True).start()
                elif hasattr(self.stt, "unload"):
                    threading.Thread(target=self.stt.unload, daemon=True).start()
            else:
                self._gpu_busy.clear()
                self.stt.requested_device = str(self.cfg.get("stt_device") or "auto").lower()
                # If STT fell back to CPU while GPU Helper ran, drop CPU model so next turn reclaims CUDA
                if self.stt.requested_device != "cpu" and getattr(self.stt, "_active_device", "") == "cpu":
                    if hasattr(self.stt, "unload"):
                        threading.Thread(target=self.stt.unload, daemon=True).start()
            self._set_state(self._state)
        elif cmd == "listen_once":
            threading.Thread(target=self.listen_once, daemon=True).start()
        elif cmd == "stop_speaking":
            self._abort_speech()
            self._set_state(self._idle_state())
        elif cmd == "text_turn":
            text = str(msg.get("text") or "").strip()
            speak = bool(msg.get("speak", True))
            attach = msg.get("attach")
            if isinstance(attach, list):
                attach = [str(x).lower() for x in attach if str(x).lower() in ("camera", "screen")]
            else:
                attach = None

            def _run_text() -> None:
                with self._lock:
                    self._manual_pending += 1
                self._cancel_active_capture()
                acquired = False
                try:
                    acquired = self._turn_lock.acquire(timeout=15.0)
                    if acquired:
                        self.execute_turn(text, speak=speak, explicit_attach=attach)
                finally:
                    if acquired:
                        self._turn_lock.release()
                    with self._lock:
                        self._manual_pending = max(0, self._manual_pending - 1)

            threading.Thread(target=_run_text, daemon=True).start()
        elif cmd == "settings":
            changed = False
            rebuild_acks = False
            if msg.get("voice"):
                v = str(msg["voice"]).strip()
                self.tts.voice = v
                self.tts.lang = self.lang_for_voice(v, self.tts.lang)
                self.cfg["tts_voice"] = v
                self.cfg["tts_lang"] = self.tts.lang
                changed = True
                rebuild_acks = True
            if msg.get("speed") is not None:
                try:
                    sp = max(0.75, min(1.5, float(msg["speed"])))
                    self.tts.speed = sp
                    self.cfg["tts_speed"] = sp
                    changed = True
                    rebuild_acks = True
                except (TypeError, ValueError):
                    pass
            if msg.get("context_ref"):
                ref = str(msg["context_ref"]).strip()
                with self._lock:
                    self.client.context_ref = ref
                self.cfg["context_ref"] = ref
                changed = True
            if msg.get("vision_mode") in ("smart", "always", "off"):
                with self._lock:
                    self._vision_mode = str(msg["vision_mode"])
            if changed:
                self.config_mod.save(self.cfg)
            if rebuild_acks:
                threading.Thread(target=self._rebuild_acks, daemon=True).start()
            self._emit_ready()
        elif cmd == "pair":
            code = str(msg.get("code") or "").strip()
            server_url = str(msg.get("server_url") or self.cfg.get("server_url") or "").strip()
            try:
                res = self.auth.pair_device(code=code, server_url=server_url, device_name="Legion Vision Module")
                self.cfg = self.config_mod.load()
                new_client = self.PixelBroClient(self.cfg)
                with self._lock:
                    old_client = self.client
                    self.client = new_client
                try:
                    old_client.close()
                except Exception:
                    pass
                self._fire_brain_warm()
                if bool(self.cfg.get("wake_armed_on_start", True)):
                    self._wake_armed.set()
                    self._ensure_audio_loop()
                emit({"type": "paired", "ok": True, "device": res.get("device") or {}})
                self._emit_ready()
            except Exception as exc:
                emit({"type": "paired", "ok": False, "detail": str(exc)})
        elif cmd == "shutdown":
            self._handsfree.clear()
            self._wake_armed.clear()
            self._cancel_active_capture()
            self._shutdown.set()
            self.barge_in_mon.stop()
            self._abort_speech()
            self.stt.close()
            self.client.close()

    def serve_stdio(self) -> None:
        self._emit_ready()
        self.warmup_background()
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
                if isinstance(msg, dict):
                    self.handle_command(msg)
            except Exception as exc:
                emit({"type": "error", "detail": f"Command error: {exc}"})
            if self._shutdown.is_set():
                break


def main() -> int:
    try:
        agent = VisionVoiceAgent()
        agent.serve_stdio()
        return 0
    except Exception as exc:
        emit({"type": "fatal", "detail": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
