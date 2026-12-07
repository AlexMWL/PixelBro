"""Local Streaming Text-to-Speech using Kokoro-82M (`kokoro-onnx`).

Downloads `kokoro-v1.0.onnx` and `voices-v1.0.bin` automatically on first run into
`<data_dir>/models/kokoro/`, and pipelines sentence synthesis with playback so sentence N+1
is synthesized while sentence N is already being spoken aloud.
"""

from __future__ import annotations

import inspect
import logging
import queue
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import numpy as np

from . import config
from .audio import AudioPlayer

log = logging.getLogger("pixelbro_voice.tts")

KOKORO_MODEL_URL = "https://huggingface.co/fastrtc/kokoro-onnx/resolve/main/kokoro-v1.0.onnx"
KOKORO_VOICES_URL = "https://huggingface.co/fastrtc/kokoro-onnx/resolve/main/voices-v1.0.bin"

MALE_VOICES: Dict[str, Tuple[str, str]] = {
    "am_michael": ("en-us", "American male — warm, natural (default)"),
    "am_fenrir": ("en-us", "American male — deep, confident"),
    "am_onyx": ("en-us", "American male — smooth, lower pitch"),
    "am_adam": ("en-us", "American male — crisp, announcer style"),
    "am_echo": ("en-us", "American male — clear, energetic"),
    "am_eric": ("en-us", "American male — conversational"),
    "am_liam": ("en-us", "American male — friendly, relaxed"),
    "bm_george": ("en-gb", "British male — classic Jarvis style"),
    "bm_daniel": ("en-gb", "British male — sharp, articulate"),
    "bm_lewis": ("en-gb", "British male — calm, warm"),
    "bm_fable": ("en-gb", "British male — expressive"),
}


def lang_for_voice(voice: str, fallback: str = "en-us") -> str:
    v = (voice or "").strip().lower()
    if v in MALE_VOICES:
        return MALE_VOICES[v][0]
    if v.startswith("b"):
        return "en-gb"
    if v.startswith("a"):
        return "en-us"
    return fallback


def _split_safe_chunks(text: str, max_chars: int = 260) -> List[str]:
    """Keeps every Kokoro synthesis call well below the 510-phoneme limit so long
    sentences are never truncated at the end."""
    s = re.sub(r"\s+", " ", (text or "").strip())
    if not s:
        return []
    if len(s) <= max_chars:
        return [s]
    parts: List[str] = []
    # Split on clause boundaries first
    clauses = re.split(r"(?<=[,;:\u2014-])\s+", s)
    cur = ""
    for c in clauses:
        if cur and len(cur) + 1 + len(c) > max_chars:
            parts.append(cur.strip())
            cur = c
        else:
            cur = f"{cur} {c}".strip() if cur else c
    if cur:
        parts.append(cur.strip())
    # Hard word-wrap fallback if a single clause is still huge
    out: List[str] = []
    for p in parts:
        if len(p) <= max_chars:
            out.append(p)
        else:
            words = p.split(" ")
            buf = ""
            for w in words:
                if buf and len(buf) + 1 + len(w) > max_chars:
                    out.append(buf)
                    buf = w
                else:
                    buf = f"{buf} {w}".strip() if buf else w
            if buf:
                out.append(buf)
    return out


def _download_file(url: str, dest: Path, label: str) -> None:
    if dest.exists() and dest.stat().st_size > 100_000:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    log.info("Downloading %s -> %s ...", label, dest)
    with httpx.stream("GET", url, follow_redirects=True, timeout=180.0) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("content-length") or 0)
        done = 0
        last_log = 0.0
        with part.open("wb") as f:
            for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                f.write(chunk)
                done += len(chunk)
                now = time.monotonic()
                if total and now - last_log > 2.5:
                    pct = (done / total) * 100.0
                    log.info("  %s: %.1f%% (%.1f / %.1f MB)", label, pct, done / 1e6, total / 1e6)
                    last_log = now
    part.replace(dest)
    log.info("Downloaded %s (%.1f MB).", label, dest.stat().st_size / 1e6)


def ensure_kokoro_models() -> Tuple[Path, Path]:
    base = config.models_dir() / "kokoro"
    model_path = base / "kokoro-v1.0.onnx"
    voices_path = base / "voices-v1.0.bin"
    _download_file(KOKORO_MODEL_URL, model_path, "kokoro-v1.0.onnx")
    _download_file(KOKORO_VOICES_URL, voices_path, "voices-v1.0.bin")
    return model_path, voices_path


class KokoroTTS:
    def __init__(self, cfg: Dict[str, Any]) -> None:
        self.voice = str(cfg.get("tts_voice") or "am_michael")
        self.speed = float(cfg.get("tts_speed") or 1.15)
        self.lang = lang_for_voice(self.voice, str(cfg.get("tts_lang") or "en-us"))
        self._kokoro: Any = None
        self._supports_trim: Optional[bool] = None
        self._lock = threading.Lock()

    def ensure_loaded(self) -> Any:
        with self._lock:
            if self._kokoro is None:
                from kokoro_onnx import Kokoro

                model_path, voices_path = ensure_kokoro_models()
                t0 = time.monotonic()
                self._kokoro = Kokoro(str(model_path), str(voices_path))
                try:
                    sig = inspect.signature(self._kokoro.create)
                    self._supports_trim = "trim" in sig.parameters
                except Exception:
                    self._supports_trim = False
                log.info("Kokoro-82M ready (voice=%s, lang=%s) in %.2fs.", self.voice, self.lang, time.monotonic() - t0)
            return self._kokoro

    def synthesize(self, text: str) -> Tuple[np.ndarray, int]:
        chunks = _split_safe_chunks(text)
        if not chunks:
            return np.zeros(0, dtype=np.float32), 24000
        kokoro = self.ensure_loaded()
        kwargs: Dict[str, Any] = {
            "voice": self.voice,
            "speed": self.speed,
            "lang": self.lang,
        }
        if self._supports_trim:
            kwargs["trim"] = False

        arrays: List[np.ndarray] = []
        sr = 24000
        for idx, chunk in enumerate(chunks):
            samples, chunk_sr = kokoro.create(chunk, **kwargs)
            sr = int(chunk_sr)
            arr = np.asarray(samples, dtype=np.float32)
            if len(arr) > 0:
                arrays.append(arr)
                if idx < len(chunks) - 1:
                    arrays.append(np.zeros(int(sr * 0.08), dtype=np.float32))
        if not arrays:
            return np.zeros(0, dtype=np.float32), sr
        return np.concatenate(arrays).astype(np.float32), sr


class StreamingSpeaker:
    """Two-stage threaded pipeline:
    1. Synthesizer thread turns queued sentences into audio via Kokoro-82M.
    2. Playback thread holds ONE persistent OutputStream for the entire reply (no stream
       teardown between sentences) and drains trailing silence at the end so Windows audio
       buffers never cut off the final words.
    """

    def __init__(self, tts: KokoroTTS, player: AudioPlayer) -> None:
        self.tts = tts
        self.player = player
        self._text_q: queue.Queue[Optional[str]] = queue.Queue()
        self._audio_q: queue.Queue[Optional[Tuple[np.ndarray, int]]] = queue.Queue(maxsize=4)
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
        """Signals no more sentences are coming and waits cleanly for playback to finish."""
        self._text_q.put(None)
        if self._synth_thread:
            self._synth_thread.join(timeout=8.0)
        if self._play_thread:
            self._play_thread.join(timeout=8.0)

    def _put_audio_safe(self, item: Optional[Tuple[np.ndarray, int]]) -> None:
        """Non-deadlocking bounded queue push: exits immediately if aborted."""
        if item is None:
            while True:
                try:
                    self._audio_q.put_nowait(None)
                    return
                except queue.Full:
                    try:
                        self._audio_q.get_nowait()
                    except queue.Empty:
                        return
        while not self._abort.is_set():
            try:
                self._audio_q.put(item, timeout=0.08)
                return
            except queue.Full:
                continue

    def abort(self) -> None:
        """Immediately stops speech (e.g. mid-stream abort or Slice 2 barge-in)."""
        self._abort.set()
        self.player.stop()
        while not self._text_q.empty():
            try:
                self._text_q.get_nowait()
            except queue.Empty:
                break
        while not self._audio_q.empty():
            try:
                self._audio_q.get_nowait()
            except queue.Empty:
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
                    log.error("Kokoro synthesis failed for %r: %s", item[:60], exc)
        finally:
            self._put_audio_safe(None)

    def _play_worker(self) -> None:
        use_persistent = hasattr(self.player, "open_stream") and hasattr(self.player, "_write_chunked")
        if not use_persistent:
            while True:
                item = self._audio_q.get()
                if item is None or self._abort.is_set():
                    break
                samples, sr = item
                self.player.play(samples, sr, mark_speaking=True)
            return

        stream = None
        stream_sr = 0
        lock = getattr(self.player, "_lock", None)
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
                    if lock is not None and not locked:
                        lock.acquire()
                        locked = True
                    if self._abort.is_set():
                        break
                    self.player.is_speaking.set()
                    stream = self.player.open_stream(sr)
                    stream_sr = sr
                self.player._write_chunked(stream, samples, sr)
                # Tight conversational pause between clauses/sentences inside the same stream
                gap = np.zeros(int(sr * 0.06), dtype=np.float32)
                self.player._write_chunked(stream, gap, sr)
        finally:
            if stream is not None:
                self.player.drain_and_close(stream, stream_sr or 24000, tail_sec=0.55)
            if hasattr(self.player, "last_spoke_ended_at"):
                self.player.last_spoke_ended_at = time.monotonic()
            self.player.is_speaking.clear()
            if locked and lock is not None:
                lock.release()
