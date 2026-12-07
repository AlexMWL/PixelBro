"""Configuration storage for PixelBro Voice Node."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict

DEFAULT_CONFIG: Dict[str, Any] = {
    "server_url": os.environ.get("PIXELBRO_SERVER_URL", "https://your-server.example:6969"),
    "device_name": "Lenovo Legion Voice",
    "device_id": "",
    "context_ref": "voice",
    "verify_tls": True,
    # Speech-to-Text (Faster-Whisper)
    "stt_model": "small.en",
    "stt_device": "auto",          # auto | cuda | cpu
    "stt_compute_type": "auto",    # auto | float16 | int8_float16 | int8
    "stt_language": "en",
    "stt_idle_unload_sec": 300,    # free RTX 5070 VRAM after 5 idle minutes
    # Text-to-Speech (Kokoro-82M via kokoro-onnx)
    "tts_voice": "am_michael",
    "tts_speed": 1.15,
    "tts_lang": "en-us",
    # Audio & VAD
    "sample_rate": 16000,
    "input_device": None,
    "output_device": None,
    "vad_threshold": 0.5,
    "energy_threshold": 0.015,
    "silence_ms": 650,
    "pre_roll_ms": 280,
    "min_speech_ms": 220,
    "max_record_sec": 25.0,
    "chimes_enabled": True,
    # Slice 2: Wake word ("Hey bro") / sleep phrase ("see ya") / optional barge-in
    "wake_armed_on_start": True,
    "barge_in_enabled": False,
    "wake_phrases": ["hey bro", "hey pixelbro", "hey pixel bro", "wake up bro", "wake up pixelbro"],
    "sleep_phrases": ["see ya", "see you", "cya", "see ya later", "see you later", "bye bro", "stop listening", "go to sleep"],
    # Optional coordination with local PixelBro GPU worker (127.0.0.1:6970)
    "worker_status_url": "http://127.0.0.1:6970/api/status",
    "respect_worker_gpu": True,
}


def data_dir() -> Path:
    env = (os.environ.get("PIXELBRO_VOICE_DIR") or "").strip()
    if env:
        base = Path(env).expanduser()
    elif sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        base = Path(local_app) / "PixelBroVoice"
    else:
        base = Path.home() / ".pixelbro_voice"
    base.mkdir(parents=True, exist_ok=True)
    return base


def config_path() -> Path:
    return data_dir() / "config.json"


def models_dir() -> Path:
    d = data_dir() / "models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load() -> Dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    p = config_path()
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except Exception:
            pass
    return cfg


def save(cfg: Dict[str, Any]) -> Path:
    p = config_path()
    merged = dict(DEFAULT_CONFIG)
    merged.update(cfg)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    return p
