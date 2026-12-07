"""
Quick or detailed songs and videos.

Models › Song and Models › Video each have a default ("speed": "detailed" or "quick"); a request can override it
with its own words ("a quick song about...", "a detailed, high-quality video of..."). Detailed uses the settings as
they are (for songs, the 4B XL model at 50 steps: ~20 min for 3 minutes of music). Quick trades quality for time:
  songs  - the 2B turbo model at 8 steps (also runs on the Legion), at most 60 s unless a length is asked for;
  videos - 512x320 and at most 5 s per clip unless a length is asked for.
"""
import re
from typing import Any, Dict, Optional, Tuple

MODES = ("detailed", "quick")
QUICK_SONG_MODEL = "acestep-v15-turbo"
QUICK_SONG_SEC = 60
QUICK_VIDEO_SEC = 5
QUICK_VIDEO_RES = "512x320"

_QUICK_RE = re.compile(r"\b(quick(?:ly)?|fast|rough|simple|short\s+and\s+sweet|low[- ]quality|draft|sketch(?:y)?)\b", re.I)
_DETAILED_RE = re.compile(r"\b(detailed|high[- ]quality|hq|studio[- ]quality|polished|best[- ]quality|full[- ]quality|"
                          r"take\s+your\s+time|professional)\b", re.I)


def mode_for(slot: str, prompt: str, slot_cfg: Dict[str, Any]) -> str:
    if _QUICK_RE.search(prompt or ""):
        return "quick"
    if _DETAILED_RE.search(prompt or ""):
        return "detailed"
    m = str(slot_cfg.get("speed") or "detailed")
    return m if m in MODES else "detailed"


def apply(models_cfg: Dict[str, Any], slot: str, prompt: str, explicit_length: Optional[float]) -> Tuple[Dict[str, Any], str]:
    """(models_cfg with the song or video slot set for the mode, mode). Other slots pass through untouched."""
    if slot not in ("music", "video") or slot not in models_cfg:
        return models_cfg, ""
    cfg = dict(models_cfg[slot])
    mode = mode_for(slot, prompt, cfg)
    if mode == "quick":
        if slot == "music":
            cfg["model_id"] = QUICK_SONG_MODEL
            cfg["inference_steps"] = 8
            if not explicit_length:
                cfg["duration_sec"] = min(int(cfg.get("duration_sec") or QUICK_SONG_SEC), QUICK_SONG_SEC)
        else:
            cfg["resolution"] = QUICK_VIDEO_RES
            if not explicit_length:
                cfg["duration_sec"] = min(int(cfg.get("duration_sec") or QUICK_VIDEO_SEC), QUICK_VIDEO_SEC)
    cfg["_mode"] = mode
    return {**models_cfg, slot: cfg}, mode
