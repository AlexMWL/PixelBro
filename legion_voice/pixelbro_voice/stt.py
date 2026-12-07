"""Local Speech-to-Text using Faster-Whisper (RTX 5070 CUDA with automatic CPU int8 fallback
and idle VRAM unloading so games and legion_worker jobs always get the GPU back)."""

from __future__ import annotations

import gc
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from . import worker_guard

log = logging.getLogger("pixelbro_voice.stt")
_DLL_HANDLES: List[Any] = []
_CUDA_DLLS_REGISTERED = False


def _register_windows_cuda_dlls() -> None:
    """Adds pip-installed `nvidia/*/bin` folders (cublas64_12.dll, cudnn64_9.dll, etc.)
    to the Windows DLL search path so CTranslate2/Faster-Whisper loads CUDA cleanly from the venv."""
    global _CUDA_DLLS_REGISTERED
    if _CUDA_DLLS_REGISTERED or sys.platform != "win32":
        return
    _CUDA_DLLS_REGISTERED = True
    seen = set()
    extra_paths: List[str] = []
    for base in list(sys.path):
        if not base:
            continue
        nvidia_dir = Path(base) / "nvidia"
        if not nvidia_dir.is_dir():
            continue
        for sub in nvidia_dir.iterdir():
            for cand in (sub / "bin", sub / "lib"):
                if cand.is_dir():
                    s = str(cand.resolve())
                    if s not in seen:
                        seen.add(s)
                        extra_paths.append(s)
                        try:
                            _DLL_HANDLES.append(os.add_dll_directory(s))
                        except Exception:
                            pass
    if extra_paths:
        os.environ["PATH"] = os.pathsep.join(extra_paths) + os.pathsep + os.environ.get("PATH", "")
        log.debug("Registered Windows CUDA DLL paths: %s", extra_paths)


def _cuda_available() -> bool:
    _register_windows_cuda_dlls()
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        pass
    try:
        import torch
        return bool(torch.cuda.is_available())
    except Exception:
        return False


class FasterWhisperSTT:
    def __init__(self, cfg: Dict[str, Any]) -> None:
        self.model_size = str(cfg.get("stt_model") or "small.en")
        self.requested_device = str(cfg.get("stt_device") or "auto").lower()
        self.requested_compute = str(cfg.get("stt_compute_type") or "auto").lower()
        self.language = str(cfg.get("stt_language") or "en") or None
        self.idle_unload_sec = max(0, int(cfg.get("stt_idle_unload_sec") or 300))
        self.worker_status_url = str(cfg.get("worker_status_url") or "")
        self.respect_worker_gpu = bool(cfg.get("respect_worker_gpu", True))

        self._lock = threading.Lock()
        self._model: Any = None
        self._active_device: str = ""
        self._last_used: float = 0.0
        self._cuda_cooldown_until: float = 0.0
        self._stop_reaper = threading.Event()
        if self.idle_unload_sec > 0:
            t = threading.Thread(target=self._reaper_loop, daemon=True, name="stt-vram-reaper")
            t.start()

    @property
    def active_device(self) -> str:
        return self._active_device or ("cuda" if self.requested_device != "cpu" and _cuda_available() else "cpu")

    def _pick_device(self) -> Tuple[str, str]:
        if self.requested_device == "cpu" or time.monotonic() < self._cuda_cooldown_until:
            ct = "int8" if self.requested_compute == "auto" else self.requested_compute
            return "cpu", ct
        prefer_cpu = self.respect_worker_gpu and worker_guard.should_prefer_cpu(self.worker_status_url)
        if not prefer_cpu and (self.requested_device == "cuda" or (self.requested_device == "auto" and _cuda_available())):
            ct = "float16" if self.requested_compute == "auto" else self.requested_compute
            return "cuda", ct
        ct = "int8" if self.requested_compute == "auto" else self.requested_compute
        return "cpu", ct

    def _load_whisper(self, device: str, compute_type: str) -> Any:
        _register_windows_cuda_dlls()
        from faster_whisper import WhisperModel

        # Prefer local cache first so reloads never block on HuggingFace network checks
        try:
            return WhisperModel(self.model_size, device=device, compute_type=compute_type, local_files_only=True)
        except Exception:
            return WhisperModel(self.model_size, device=device, compute_type=compute_type)

    def _ensure_loaded(self) -> Any:
        target_device, target_compute = self._pick_device()
        # If worker switched to paused/busy while we hold VRAM, unload CUDA and switch to CPU
        if self._model is not None and self._active_device == "cuda" and target_device == "cpu":
            self._unload_unlocked()

        if self._model is None:
            t0 = time.monotonic()
            try:
                log.info("Loading Faster-Whisper '%s' on %s (%s)...", self.model_size, target_device, target_compute)
                self._model = self._load_whisper(target_device, target_compute)
                self._active_device = target_device
            except Exception as exc:
                if target_device == "cuda":
                    log.warning("CUDA Faster-Whisper failed (%s); falling back to CPU int8.", exc)
                    self._model = self._load_whisper("cpu", "int8")
                    self._active_device = "cpu"
                else:
                    raise
            log.info("Faster-Whisper ready on %s in %.2fs.", self._active_device, time.monotonic() - t0)
        self._last_used = time.monotonic()
        return self._model

    def _unload_unlocked(self) -> None:
        if self._model is None:
            return
        dev = self._active_device
        self._model = None
        self._active_device = ""
        gc.collect()
        if dev == "cuda":
            try:
                import torch
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass
        log.info("Unloaded idle Faster-Whisper (%s) to free memory.", dev)

    def warmup(self) -> None:
        """Preloads Faster-Whisper into GPU/CPU memory so the first spoken turn has zero cold-start lag."""
        with self._lock:
            self._ensure_loaded()

    def release_gpu(self) -> None:
        """Immediately frees CUDA VRAM (called when legion_worker enters Pause/Gaming or starts a heavy GPU job)."""
        worker_guard.invalidate_cache()
        with self._lock:
            if self._model is not None and self._active_device == "cuda":
                self._unload_unlocked()

    def unload(self) -> None:
        with self._lock:
            self._unload_unlocked()

    def close(self) -> None:
        self._stop_reaper.set()
        self.unload()

    def _reaper_loop(self) -> None:
        while not self._stop_reaper.wait(15.0):
            with self._lock:
                if self._model is not None and self._active_device == "cuda":
                    if time.monotonic() - self._last_used >= self.idle_unload_sec:
                        self._unload_unlocked()

    def transcribe(self, audio_f32: np.ndarray) -> str:
        """Transcribes 16kHz float32 mono audio to plain text."""
        if audio_f32 is None or len(audio_f32) == 0:
            return ""
        with self._lock:
            model = self._ensure_loaded()
            t0 = time.monotonic()
            transcribe_kw = dict(
                language=self.language,
                beam_size=1,
                vad_filter=False,
                condition_on_previous_text=False,
                no_speech_threshold=0.6,
                log_prob_threshold=-1.0,
                compression_ratio_threshold=2.4,
            )
            try:
                segments, _info = model.transcribe(audio_f32, **transcribe_kw)
                text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
            except Exception as exc:
                if self._active_device == "cuda":
                    log.warning("CUDA transcription failed (%s); cooling down CUDA for 60s and retrying on CPU.", exc)
                    self._unload_unlocked()
                    self._cuda_cooldown_until = time.monotonic() + 60.0
                    model = self._ensure_loaded()
                    segments, _info = model.transcribe(audio_f32, **transcribe_kw)
                    text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
                else:
                    raise
            self._last_used = time.monotonic()
            log.info("STT (%s, %.2fs): %r", self._active_device, time.monotonic() - t0, text)
            return text
