"""Paths and settings. Everything lives in one folder (on Windows %LOCALAPPDATA%\\PixelBroWorker):

    app\\pixelbro_worker\\   this package            venv\\        its Python environment
    ACE-Step-1.5\\           the music engine         hf\\          Hugging Face model cache (images)
    certs\\                  TLS certificate + key    logs\\        worker.log
    cache\\                  temporary files          config.json  settings, including the pairing code
"""

import json
import os
import secrets
import sys
import threading
from base64 import b32encode
from pathlib import Path
from typing import Any, Dict

DEFAULT_PORT = 6971


def home() -> Path:
    override = os.environ.get("PIXELBRO_WORKER_HOME")
    if override:
        return Path(override).resolve()
    return Path(__file__).resolve().parents[2]  # <home>\app\pixelbro_worker\config.py


HOME = home()
CONFIG_PATH = HOME / "config.json"
CERT_DIR = HOME / "certs"
CERT_PATH = CERT_DIR / "worker.pem"
KEY_PATH = CERT_DIR / "worker.key"
CLIENT_CERT_PATH = CERT_DIR / "mac_client.pem"  # the paired Mac's own certificate: only it may connect
LOG_DIR = HOME / "logs"
CACHE_DIR = HOME / "cache"
HF_DIR = HOME / "hf"
STOP_FLAG = HOME / "stop.flag"
IS_WINDOWS = sys.platform == "win32"

# Model downloads and caches stay inside the worker's folder
os.environ.setdefault("HF_HOME", str(HF_DIR))
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

DEFAULTS: Dict[str, Any] = {
    "name": "Legion",
    "port": DEFAULT_PORT,
    "ui_port": 6970,  # the local dashboard (this PC only)
    "token": "",
    "ace_dir": str(HOME / "ACE-Step-1.5"),
    # 6-8 GB cards: the 0.6B planner with the plain PyTorch backend (ACE-Step's own recommendation)
    "ace_lm_model": "acestep-5Hz-lm-0.6B",
    "ace_lm_backend": "pt",
    "ace_port": 8001,
    "ollama_url": "http://127.0.0.1:11434",
    # Image models the Mac may ask for; others are refused unless allow_model_downloads is on
    "image_models": ["stabilityai/sdxl-turbo", "stable-diffusion-v1-5/stable-diffusion-v1-5"],
    "allow_model_downloads": False,
    "idle_unload_min": 5,
    "paused": False,
}

_lock = threading.Lock()


def new_token() -> str:
    """A pairing code: 20 random bytes as 32 base32 characters (shown in groups of four)."""
    return b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def normalize_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def pretty_code(token: str) -> str:
    return "-".join(token[i:i + 4] for i in range(0, len(token), 4))


def load() -> Dict[str, Any]:
    with _lock:
        data: Dict[str, Any] = {}
        if CONFIG_PATH.exists():
            try:
                data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
        return {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS}}


def save(cfg: Dict[str, Any]) -> None:
    with _lock:
        HOME.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({k: cfg[k] for k in DEFAULTS if k in cfg}, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG_PATH)
        if not IS_WINDOWS:
            os.chmod(CONFIG_PATH, 0o600)  # Windows: the user's AppData folder is already private to them


def update(**changes: Any) -> Dict[str, Any]:
    cfg = load()
    cfg.update(changes)
    save(cfg)
    return cfg


def ensure_dirs() -> None:
    for d in (CERT_DIR, LOG_DIR, CACHE_DIR, HF_DIR):
        d.mkdir(parents=True, exist_ok=True)
