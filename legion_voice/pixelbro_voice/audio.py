"""Microphone capture with Silero VAD (or adaptive RMS fallback), chimes, and speaker playback."""

from __future__ import annotations

import collections
import logging
import queue
import threading
import time
from typing import Any, Deque, List, Optional

import numpy as np

log = logging.getLogger("pixelbro_voice.audio")

VAD_FRAME_SAMPLES = 512  # 32 ms @ 16 kHz (required by Silero VAD v5)


def _import_sounddevice():
    try:
        import sounddevice as sd
        return sd
    except Exception as exc:
        raise RuntimeError(
            "sounddevice is not installed or PortAudio is unavailable. "
            "Install requirements.txt (`pip install sounddevice`)."
        ) from exc


def list_audio_devices() -> str:
    sd = _import_sounddevice()
    return str(sd.query_devices())


def make_chime(kind: str = "listen", sample_rate: int = 24000) -> np.ndarray:
    """Generates a subtle, pleasant chime waveform in float32 (no external WAV files needed)."""
    if kind == "listen":
        notes = [(587.33, 0.075), (880.0, 0.11)]  # gentle rising D5 -> A5
    elif kind == "done":
        notes = [(659.25, 0.06), (523.25, 0.09)]  # soft E5 -> C5
    else:
        notes = [(440.0, 0.09)]

    chunks: List[np.ndarray] = []
    for freq, dur in notes:
        n = int(sample_rate * dur)
        t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float32)
        env = np.maximum(0.0, np.sin(np.pi * np.linspace(0.0, 1.0, n, dtype=np.float32))) ** 1.4
        wave = (0.14 * env * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)
        chunks.append(wave)
        chunks.append(np.zeros(int(sample_rate * 0.015), dtype=np.float32))
    return np.concatenate(chunks)


class VoiceActivityDetector:
    """Silero VAD (ONNX preferred, no heavy PyTorch GPU usage) with automatic RMS energy fallback."""

    def __init__(self, sample_rate: int = 16000, threshold: float = 0.5, energy_threshold: float = 0.015) -> None:
        self.sample_rate = sample_rate
        self.threshold = float(threshold)
        self.energy_threshold = float(energy_threshold)
        self.backend = "energy"
        self._model: Any = None
        self._torch: Any = None
        self._load_silero()

    def _load_silero(self) -> None:
        try:
            from silero_vad import load_silero_vad
            import torch

            # Prefer ONNX backend so Silero VAD runs purely on CPU with tiny overhead
            try:
                self._model = load_silero_vad(onnx=True)
                self.backend = "silero-onnx"
            except Exception:
                self._model = load_silero_vad(onnx=False)
                self.backend = "silero-torch"
            self._torch = torch
            log.info("VAD initialized: %s", self.backend)
        except Exception as exc:
            self._model = None
            self.backend = "energy"
            log.info("Silero VAD unavailable (%s); using RMS energy VAD (threshold=%.4f).", exc, self.energy_threshold)

    def reset(self) -> None:
        if self._model is not None and hasattr(self._model, "reset_states"):
            try:
                self._model.reset_states()
            except Exception:
                pass

    def is_speech(self, frame_f32: np.ndarray) -> bool:
        if self._model is not None and self._torch is not None:
            try:
                tensor = self._torch.from_numpy(frame_f32)
                prob = float(self._model(tensor, self.sample_rate).item())
                return prob >= self.threshold
            except Exception as exc:
                log.warning("Silero VAD frame error (%s); falling back to energy VAD.", exc)
                self._model = None
                self.backend = "energy"
        rms = float(np.sqrt(np.mean(frame_f32 * frame_f32) + 1e-12))
        return rms >= self.energy_threshold


class AudioPlayer:
    """Thread-safe speaker playback using an explicit PortAudio OutputStream with tail-silence
    draining so Windows audio drivers (WASAPI / MME / Realtek / Bluetooth) never clip the end
    of spoken audio. Supports immediate `stop()` for Slice 2 barge-in."""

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

    def _write_chunked(self, stream: Any, arr: np.ndarray, sample_rate: int) -> None:
        """Writes float32 mono audio in ~40ms slices so `stop()` interrupts promptly."""
        if arr is None or len(arr) == 0 or self._abort.is_set():
            return
        mono = np.ascontiguousarray(arr, dtype=np.float32).reshape(-1, 1)
        step = max(256, int(sample_rate * 0.04))
        for i in range(0, len(mono), step):
            if self._abort.is_set():
                return
            stream.write(mono[i:i + step])

    def open_stream(self, sample_rate: int = 24000) -> Any:
        sd = _import_sounddevice()
        stream = sd.OutputStream(
            samplerate=sample_rate,
            channels=1,
            dtype="float32",
            device=self.output_device,
            latency="high",
        )
        stream.start()
        return stream

    def drain_and_close(self, stream: Any, sample_rate: int = 24000, tail_sec: float = 0.60) -> None:
        """Pushes trailing silence through Windows/Bluetooth hardware buffers before closing."""
        try:
            if not self._abort.is_set() and tail_sec > 0:
                pad = np.zeros(int(sample_rate * tail_sec), dtype=np.float32)
                self._write_chunked(stream, pad, sample_rate)
        except Exception:
            pass
        try:
            stream.stop()
        except Exception:
            pass
        try:
            stream.close()
        except Exception:
            pass

    def play(
        self,
        samples: np.ndarray,
        sample_rate: int,
        mark_speaking: bool = True,
        tail_sec: float = 0.55,
    ) -> None:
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
                if mark_speaking:
                    self.last_spoke_ended_at = time.monotonic()
                    self.is_speaking.clear()

    def chime(self, kind: str = "listen", enabled: bool = True) -> None:
        if not enabled:
            return
        try:
            self.play(make_chime(kind, 24000), 24000, mark_speaking=False, tail_sec=0.12)
        except Exception as exc:
            log.debug("Chime skipped: %s", exc)


def capture_utterance(
    vad: VoiceActivityDetector,
    *,
    sample_rate: int = 16000,
    input_device: Optional[Any] = None,
    silence_ms: int = 850,
    pre_roll_ms: int = 320,
    min_speech_ms: int = 250,
    max_record_sec: float = 25.0,
    start_timeout_sec: float = 10.0,
    stop_event: Optional[threading.Event] = None,
) -> Optional[np.ndarray]:
    """Captures one spoken utterance from the microphone and auto-stops once the speaker finishes.
    Returns float32 mono audio at `sample_rate`, or None if no speech occurred before `start_timeout_sec`."""
    sd = _import_sounddevice()
    vad.reset()

    frame_samples = VAD_FRAME_SAMPLES if sample_rate == 16000 else int(sample_rate * 0.032)
    frame_ms = (frame_samples / float(sample_rate)) * 1000.0
    pre_roll_frames = max(1, int(round(pre_roll_ms / frame_ms)))
    silence_frames_needed = max(2, int(round(silence_ms / frame_ms)))
    min_speech_frames = max(2, int(round(min_speech_ms / frame_ms)))
    max_frames = max(10, int(round((max_record_sec * 1000.0) / frame_ms)))

    q: queue.Queue[np.ndarray] = queue.Queue(maxsize=256)
    pre_roll: Deque[np.ndarray] = collections.deque(maxlen=pre_roll_frames)
    recorded: List[np.ndarray] = []

    def callback(indata: np.ndarray, _frames: int, _time_info: Any, status: Any) -> None:
        if status:
            log.debug("Audio input status: %s", status)
        try:
            q.put_nowait(indata[:, 0].copy())
        except queue.Full:
            pass

    started = False
    speech_frames = 0
    silent_frames = 0
    start_deadline = time.monotonic() + start_timeout_sec

    with sd.InputStream(
        samplerate=sample_rate,
        channels=1,
        dtype="float32",
        blocksize=frame_samples,
        device=input_device,
        callback=callback,
    ):
        while True:
            if stop_event is not None and stop_event.is_set():
                return None
            try:
                frame = q.get(timeout=0.1)
            except queue.Empty:
                if not started and time.monotonic() > start_deadline:
                    return None
                continue

            if len(frame) != frame_samples:
                continue

            speaking = vad.is_speech(frame)
            if not started:
                pre_roll.append(frame)
                if speaking:
                    speech_frames += 1
                    if speech_frames >= 2:  # 2 consecutive speech frames (~64ms) avoids mic clicks
                        started = True
                        recorded.extend(pre_roll)
                        pre_roll.clear()
                        silent_frames = 0
                else:
                    speech_frames = 0
                    if time.monotonic() > start_deadline:
                        return None
            else:
                recorded.append(frame)
                if speaking:
                    speech_frames += 1
                    silent_frames = 0
                else:
                    silent_frames += 1
                    if silent_frames >= silence_frames_needed:
                        break
                if len(recorded) >= max_frames:
                    break

    if not recorded or speech_frames < min_speech_frames:
        return None
    return np.concatenate(recorded).astype(np.float32)
