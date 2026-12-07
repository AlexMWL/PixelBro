"""
What each Pixel Network device's hardware can do, as the server sees it (2026-11-23).

The tiers themselves live in one file shared with the devices and their installers:
legion_worker/worker/pixelbro_worker/tiers.py (loaded here by path; the Mac installer ships it at the same place).
Every device reports its hardware profile and capabilities in /v1/health; devices still on older code (no "caps")
get a profile built from what they do report (GPU memory, system memory), so they are judged the same way.

Used by the routing code:
  - allows(h, job, model_id, length_sec) -> (ok, why): may this device take this job at all?
  - pick_model(h, job, wanted): the model to ask a device for (its own when it lacks the wanted one: a smaller
    device answers with its smaller model instead of failing);
  - rank(h): better devices first when several can take a job.
"""
import importlib.util
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
TIERS_FILE = ROOT / "legion_worker" / "worker" / "pixelbro_worker" / "tiers.py"

_mod = None


def tiers():
    global _mod
    if _mod is None:
        spec = importlib.util.spec_from_file_location("pixelbro_tiers", TIERS_FILE)
        _mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_mod)  # type: ignore[union-attr]
    return _mod


def profile_of(h: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The device's hardware profile: reported, or rebuilt from an older device's health."""
    if not h:
        return None
    if isinstance(h.get("profile"), dict):
        return h["profile"]
    g, s, hw = h.get("gpu") or {}, h.get("system") or {}, h.get("hardware") or {}
    if h.get("kind") == "mac-node":
        mem = float((hw.get("memory") or {}).get("total_gb") or hw.get("ram_total_gb") or 0)
        if not mem:
            return None  # an old Mac node that doesn't say: treat as before (no limits)
        return {"os": "macos", "arch": "arm64", "ram_gb": mem, "gpu": {"vendor": "apple", "vram_gb": mem}}
    if g or s:
        vram = float(g.get("vram_total_gb") or 0)
        return {"os": "windows" if "Windows" in str(s.get("os")) else "linux", "arch": "x86_64",
                "ram_gb": float(s.get("ram_total_gb") or (h.get("ram") or {}).get("total_gb") or 0),
                "gpu": {"vendor": "nvidia" if g.get("backend") == "cuda" or vram else "", "vram_gb": vram}}
    return None


def caps_of(h: Dict[str, Any]) -> Optional[Dict[str, Dict[str, Any]]]:
    if not h:
        return None
    if isinstance(h.get("caps"), dict):
        return h["caps"]
    p = profile_of(h)
    if not p:
        return None
    have = {}
    music = (h.get("music") or {}).get("models")
    if isinstance(music, list):
        have["music"] = music
    img = (h.get("image") or {}).get("models")
    if isinstance(img, list):
        have["image"] = img
    return tiers().caps(p, have or None)


def tier_of(h: Dict[str, Any]) -> str:
    if not h:
        return ""
    if h.get("tier"):
        return str(h["tier"])
    p = profile_of(h)
    return tiers().tier_id(p) if p else ""


def tier_label(h: Dict[str, Any]) -> str:
    t = tier_of(h)
    return tiers().TIERS[t]["label"] if t in tiers().TIERS else ""


def rank(h: Dict[str, Any]) -> int:
    t = tier_of(h)
    return int(tiers().TIERS[t]["rank"]) if t in tiers().TIERS else 1


def allows(h: Dict[str, Any], job: str, model_id: str = "", length_sec: Optional[float] = None) -> Tuple[bool, str]:
    """May this device take the job? ('', True) for devices that don't say (old code without a profile)."""
    caps = caps_of(h)
    if caps is None:
        return True, ""
    c = caps.get(job)
    if not c:
        return True, ""
    if not c.get("ok"):
        return False, str(c.get("why") or f"this device can't do {job}")
    if length_sec and c.get("max_sec") and float(length_sec) > float(c["max_sec"]):
        sec = int(c["max_sec"])
        what = {"music": "songs", "video": "videos"}.get(job, tiers().JOB_NAMES.get(job, job).lower())
        return False, f"its hardware makes {what} up to {sec // 60} min{f' {sec % 60} s' if sec % 60 else ''}"
    if job == "music" and model_id and "-xl-" in model_id and c.get("xl") is False:
        return False, "it can't run the XL song model"
    return True, ""


def has_model(h: Dict[str, Any], job: str, model_id: str) -> bool:
    """Is exactly this model on the device (so no substitution is needed)?"""
    if not model_id:
        return True
    if job == "diffusion":
        img = h.get("image") or {}
        return model_id in (img.get("models") or []) or img.get("model") == model_id
    if job == "music":
        models = (h.get("music") or {}).get("models")
        return model_id in models if isinstance(models, list) else "-xl-" not in model_id
    names = {str(n) for n in (h.get("ollama") or {}).get("models") or []}
    return model_id in names or f"{model_id}:latest" in names


def pick_model(h: Dict[str, Any], job: str, wanted: str) -> str:
    """The model to ask this device for: the wanted one if it has it, else the best one it has for the job."""
    if not h or has_model(h, job, wanted):
        return wanted
    t = tiers().TIERS.get(tier_of(h)) or {}
    if job == "diffusion":
        have = list((h.get("image") or {}).get("models") or [])
        for m in t.get("image") or []:
            if m in have:
                return m
        return have[0] if have else wanted
    if job == "music":
        have = (h.get("music") or {}).get("models")
        if isinstance(have, list) and have:
            for m in ("acestep-v15-sft", "acestep-v15-turbo"):
                if m in have:
                    return m
            return have[0]
        return wanted
    own = (t.get("text") or {}).get(job) or (t.get("text") or {}).get("main" if job == "vision" else "")
    if own and has_model(h, job, own):
        return own
    return wanted


def max_px(h: Dict[str, Any]) -> int:
    c = (caps_of(h) or {}).get("diffusion") or {}
    return int(c.get("max_px") or 0)


def limits_summary(h: Dict[str, Any]) -> Dict[str, Any]:
    """For device cards: tier and per-job yes/no with the reason."""
    caps = caps_of(h) or {}
    names = tiers().JOB_NAMES
    return {"tier": tier_of(h), "tier_label": tier_label(h),
            "jobs": [{"job": j, "name": names[j], "ok": bool(c.get("ok")), "why": c.get("why", ""),
                      "max_sec": c.get("max_sec"), "max_px": c.get("max_px")}
                     for j, c in caps.items() if j in names]}


def best_reason(reasons: List[str]) -> str:
    """One 'why' for the insufficient-hardware reply from the devices' reasons (the most common one)."""
    reasons = [r for r in reasons if r]
    return max(set(reasons), key=reasons.count) if reasons else ""
