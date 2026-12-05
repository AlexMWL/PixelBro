"""
Can the Pixel Network do this job at all, right now? Checked before a heavy job (picture, song, video, movie,
coding, deep reasoning) is accepted, so PixelBro says so plainly instead of queueing work no device can run or
quietly shrinking a request beyond what the hardware supports.

Two kinds of "no":
  - nothing able to run it is online (videos need the Mac: LTX runs only on Apple Silicon),
  - the request itself is bigger than any device here can make (a 20-minute song, a 4K or hour-long video).
"""
import re
from typing import Any, Dict, Optional

INSUFFICIENT = "I can't currently perform that task due to insufficient Pixel Network hardware resources"

MAX_SONG_SEC = 300  # Models › Song's limit; the XL model on a 32 GB Mac
MAX_VIDEO_SEC = 300  # a movie (stitched clips); see backend/movie.py MAX_MOVIE_SEC
MAX_VIDEO_RES = "960x544"

_BIG_RES_RE = re.compile(r"\b(4k|8k|uhd|2160p|1440p|1080p|full\s*hd|ultra\s*hd)\b", re.I)


def message(detail: str) -> str:
    return f"{INSUFFICIENT}: {detail}"


def _over_limit(slot: str, prompt: str, length_sec: Optional[float]) -> Optional[str]:
    if slot == "music" and length_sec and length_sec > MAX_SONG_SEC:
        return f"the longest song the network can make is {MAX_SONG_SEC // 60} minutes."
    if slot == "video":
        if length_sec and length_sec > MAX_VIDEO_SEC:
            return f"the longest film it can render is {MAX_VIDEO_SEC // 60} minutes."
        if _BIG_RES_RE.search(prompt or ""):
            return f"the Mac renders video at up to {MAX_VIDEO_RES}, not that resolution."
    return None


async def check(slot: str, prompt: str, length_sec: Optional[float], models_cfg: Dict[str, Any], private: bool,
                profile_id: str = "") -> Optional[str]:
    """None when the job can go ahead, else the sentence to answer with."""
    over = _over_limit(slot, prompt, length_sec)
    if over:
        return message(over)
    from . import cluster

    if not cluster.is_brain():
        return None  # PixelBro runs on the Mac itself: it is the hardware
    from . import legion

    model_id = str((models_cfg.get(slot) or {}).get("model_id") or "")
    length = length_sec if slot in ("music", "video") else None
    # A Mac whose hardware tier can do this job (backend/device_tiers.py), then a GPU helper that can
    if await cluster.online_mac(slot, model_id if slot != "music" else "", length):
        if slot == "video":
            mac = await cluster.online_mac("video", model_id, length)
            from . import network

            h = (await network.health(mac)) if mac else None
            if h and not (h.get("video") or {}).get("ready", True):
                return message("the Mac doesn't have the video model installed (Models › Video).")
        return None
    mac_why = await cluster.mac_why_not(slot, model_id, length)
    if slot == "video":
        if mac_why:
            return message(f"no Mac here can render it: {mac_why}.")
        return message("videos render only on a Mac (Apple Silicon), and no Mac is online right now.")
    if slot in ("music", "diffusion", "coding", "reasoning"):
        if await legion.ready_for(slot, private=private, model_id=model_id if slot == "diffusion" else "", length_sec=length):
            return None
        if slot == "diffusion" and profile_id:
            from . import phone

            if phone.idle("image", profile_id):
                return None
        why = mac_why or await legion.why_not(slot, "", length)
        what = {"music": "make songs", "diffusion": "draw pictures", "coding": "run the coding model",
                "reasoning": "run the deep reasoning model"}[slot]
        if why:
            return message(f"no device online can {what} like that: {why}.")
        return message(f"no device that can {what} is online right now.")
    return None
