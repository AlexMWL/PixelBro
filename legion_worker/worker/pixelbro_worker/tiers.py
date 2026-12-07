"""
Hardware profile -> tier -> the models a Pixel Network device gets and the jobs it may take (2026-11-23).

One file, used everywhere:
  - the installers run it first (`python tiers.py plan`, standard library only, before anything else is installed) to
    decide what to download for THIS machine's architecture, GPU and memory;
  - every device reports `profile()` and `caps()` in its /v1/health, so the server sees what each one can do;
  - the server (backend/device_tiers.py loads this same file) gives better devices better models and never sends a
    job to a device whose hardware can't run it.

Tiers, best first within each kind:
  NVIDIA PC (Windows/Linux): nv-pro (16 GB+ video memory), nv-standard (8 GB), nv-light (4 GB), then cpu-* (no usable
    GPU: text models only, as a backup chat).
  Apple Silicon Mac (unified memory): mac-pro (48 GB+), mac-standard (32 GB: video, XL songs), mac-light (16 GB:
    pictures, songs, smaller chat), mac-minimal (8 GB: small chat and quick pictures).
"""
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional

VERSION = 4  # 2: uncensored models (2026-11-25); 3: LUSTIFY + DMD2 pictures (2026-11-25); 4: Big Lust (men and women)

# Download sizes (GB), used to fit a plan to the free disk space and to show what a device will get
SIZES = {
    "stabilityai/sdxl-turbo": 7.0, "stabilityai/sd-turbo": 2.6, "controlnet": 2.5,
    "Lykon/dreamshaper-xl-lightning": 7.0,  # uncensored SDXL fine-tune (since 2026-11-25)
    "John6666/lustify-sdxl-nsfw-checkpoint-ggwp-v7-sdxl": 7.3,  # adult SDXL fine-tune + DMD2 LoRA (since 2026-11-25)
    "John6666/big-lust-v16-sdxl": 6.9,  # bigASP v2 + LUSTIFY: men and women, DMD2 LoRA (since 2026-11-26)
    "huihui_ai/qwen2.5-abliterate:7b": 4.7, "huihui_ai/qwen2.5-abliterate:14b": 9.0,
    "huihui_ai/deepseek-r1-abliterated:8b": 5.0, "huihui_ai/deepseek-r1-abliterated:14b": 9.0,
    "ace-base": 9.0,  # ACE-Step's shared files (VAE, text encoder) + the turbo model
    "acestep-v15-turbo": 0.0, "acestep-v15-sft": 4.8, "acestep-v15-xl-sft": 9.5,
    "acestep-5Hz-lm-0.6B": 1.3, "acestep-5Hz-lm-1.7B": 3.6, "acestep-5Hz-lm-4B": 8.2,
    "ace-engine": 6.0,  # its Python environment
    "ltx-2.3-mlx-q4": 28.5, "ltx-engine": 1.0,
    "qwen2.5:1.5b": 1.0, "qwen2.5:3b": 1.9, "qwen2.5:7b-instruct": 4.7, "qwen2.5:14b": 9.0,
    "qwen2.5-coder:3b": 1.9, "qwen2.5-coder:7b": 4.7, "qwen2.5-coder:14b": 9.0,
    "deepseek-r1:8b": 5.2, "deepseek-r1:14b": 9.0, "qwen3:4b": 2.5, "qwen3:30b-a3b": 19.0,
    "gemma3:4b": 3.3, "gemma3:12b": 8.1, "gemma3:27b": 17.0, "deepseek-r1:32b": 20.0,
    "torch-cuda": 4.0, "torch-cpu": 1.0, "python": 2.0,
}

# Job names as people see them
JOB_NAMES = {"main": "Chat", "vision": "Picture reading", "standby": "Backup chat", "coding": "Coding",
             "reasoning": "Deep reasoning", "diffusion": "Pictures", "music": "Songs", "video": "Video"}

_NO = lambda why: {"ok": False, "why": why}  # noqa: E731

TIERS: Dict[str, Dict[str, Any]] = {
    # ---------------------------------------------------------------- NVIDIA PCs (the worker)
    "nv-pro": {
        "label": "Pro GPU PC", "kind": "worker", "rank": 3,
        "summary": "16 GB+ video memory: XL songs, full-size pictures, 14B text models",
        "image": ["John6666/big-lust-v16-sdxl"], "controlnet": True,
        "music": ["acestep-v15-turbo", "acestep-v15-sft", "acestep-v15-xl-sft"], "planner": "acestep-5Hz-lm-1.7B",
        "text": {"standby": "huihui_ai/qwen2.5-abliterate:14b", "coding": "qwen2.5-coder:14b",
                 "reasoning": "huihui_ai/deepseek-r1-abliterated:14b"},
        "caps": {"diffusion": {"ok": True, "max_px": 1024}, "music": {"ok": True, "max_sec": 300},
                 "standby": {"ok": True}, "coding": {"ok": True}, "reasoning": {"ok": True},
                 "video": _NO("video renders only on an Apple Silicon Mac")},
    },
    "nv-standard": {
        "label": "GPU PC", "kind": "worker", "rank": 2,
        "summary": "8 GB video memory: pictures, songs, 7-8B text models",
        "image": ["John6666/big-lust-v16-sdxl"], "controlnet": True,
        "music": ["acestep-v15-turbo", "acestep-v15-sft"], "planner": "acestep-5Hz-lm-0.6B",
        "text": {"standby": "huihui_ai/qwen2.5-abliterate:7b", "coding": "qwen2.5-coder:7b",
                 "reasoning": "huihui_ai/deepseek-r1-abliterated:8b"},
        "caps": {"diffusion": {"ok": True, "max_px": 1024}, "music": {"ok": True, "max_sec": 240},
                 "standby": {"ok": True}, "coding": {"ok": True}, "reasoning": {"ok": True},
                 "video": _NO("video renders only on an Apple Silicon Mac")},
    },
    "nv-light": {
        "label": "Entry GPU PC", "kind": "worker", "rank": 1,
        "summary": "4-7 GB video memory: quick 512px pictures, short quick songs, 3-4B text models",
        "image": ["stabilityai/sd-turbo"], "controlnet": False,
        "music": ["acestep-v15-turbo"], "planner": "acestep-5Hz-lm-0.6B",
        "text": {"standby": "qwen2.5:3b", "coding": "qwen2.5-coder:3b", "reasoning": "qwen3:4b"},
        "caps": {"diffusion": {"ok": True, "max_px": 512, "no_edit_lines": True}, "music": {"ok": True, "max_sec": 120},
                 "standby": {"ok": True}, "coding": {"ok": True}, "reasoning": {"ok": True},
                 "video": _NO("video renders only on an Apple Silicon Mac")},
    },
    "cpu-standard": {
        "label": "PC without a GPU", "kind": "worker", "rank": 0,
        "summary": "No usable GPU, 16 GB+ memory: backup chat and coding with 3B text models (slow)",
        "image": [], "controlnet": False, "music": [], "planner": "",
        "text": {"standby": "qwen2.5:3b", "coding": "qwen2.5-coder:3b"},
        "caps": {"diffusion": _NO("pictures need a GPU (NVIDIA with 4 GB+ or an Apple Silicon Mac)"),
                 "music": _NO("songs need a GPU (NVIDIA with 4 GB+ or an Apple Silicon Mac with 16 GB+)"),
                 "standby": {"ok": True}, "coding": {"ok": True},
                 "reasoning": _NO("deep reasoning is too slow without a GPU"),
                 "video": _NO("video renders only on an Apple Silicon Mac with 32 GB+")},
    },
    "cpu-minimal": {
        "label": "Small PC without a GPU", "kind": "worker", "rank": 0,
        "summary": "No usable GPU, 8-15 GB memory: backup chat with a 1.5B text model only",
        "image": [], "controlnet": False, "music": [], "planner": "",
        "text": {"standby": "qwen2.5:1.5b"},
        "caps": {"diffusion": _NO("pictures need a GPU (NVIDIA with 4 GB+ or an Apple Silicon Mac)"),
                 "music": _NO("songs need a GPU (NVIDIA with 4 GB+ or an Apple Silicon Mac with 16 GB+)"),
                 "standby": {"ok": True}, "coding": _NO("coding needs 16 GB+ of memory"),
                 "reasoning": _NO("deep reasoning is too slow without a GPU"),
                 "video": _NO("video renders only on an Apple Silicon Mac with 32 GB+")},
    },
    # ---------------------------------------------------------------- Apple Silicon Macs (the Mac node)
    "mac-pro": {
        "label": "Pro Mac", "kind": "mac", "rank": 3,
        "summary": "48 GB+ unified memory: everything, with 27-32B chat and reasoning models, video and XL songs",
        "image": ["John6666/big-lust-v16-sdxl"], "controlnet": False,
        "music": ["acestep-v15-turbo", "acestep-v15-sft", "acestep-v15-xl-sft"], "planner": "acestep-5Hz-lm-4B",
        "text": {"main": "gemma3:27b", "vision": "gemma3:27b", "coding": "qwen3:30b-a3b", "reasoning": "deepseek-r1:32b"},
        "video": "ltx-2.3-mlx-q4",
        "caps": {"main": {"ok": True}, "vision": {"ok": True}, "coding": {"ok": True}, "reasoning": {"ok": True},
                 "diffusion": {"ok": True, "max_px": 1536}, "music": {"ok": True, "max_sec": 300},
                 "video": {"ok": True, "max_sec": 300}},
    },
    "mac-standard": {
        "label": "Mac", "kind": "mac", "rank": 2,
        "summary": "32-47 GB unified memory: chat, pictures, songs (XL included) and video",
        "image": ["John6666/big-lust-v16-sdxl"], "controlnet": False,
        "music": ["acestep-v15-turbo", "acestep-v15-sft", "acestep-v15-xl-sft"], "planner": "acestep-5Hz-lm-4B",
        "text": {"main": "gemma3:12b", "vision": "gemma3:12b", "coding": "qwen3:30b-a3b", "reasoning": "deepseek-r1:14b"},
        "video": "ltx-2.3-mlx-q4",
        "caps": {"main": {"ok": True}, "vision": {"ok": True}, "coding": {"ok": True}, "reasoning": {"ok": True},
                 "diffusion": {"ok": True, "max_px": 1536}, "music": {"ok": True, "max_sec": 300},
                 "video": {"ok": True, "max_sec": 300}},
    },
    "mac-light": {
        "label": "Light Mac", "kind": "mac", "rank": 1,
        "summary": "16-31 GB unified memory: chat with 4-8B models, pictures and songs; no video or XL songs",
        "image": ["John6666/big-lust-v16-sdxl"], "controlnet": False,
        "music": ["acestep-v15-turbo", "acestep-v15-sft"], "planner": "acestep-5Hz-lm-0.6B",
        "text": {"main": "gemma3:4b", "vision": "gemma3:4b", "coding": "qwen2.5-coder:7b", "reasoning": "deepseek-r1:8b"},
        "video": "",
        "caps": {"main": {"ok": True}, "vision": {"ok": True}, "coding": {"ok": True}, "reasoning": {"ok": True},
                 "diffusion": {"ok": True, "max_px": 1024}, "music": {"ok": True, "max_sec": 240},
                 "video": _NO("video needs a Mac with 32 GB+ of memory")},
    },
    "mac-minimal": {
        "label": "Small Mac", "kind": "mac", "rank": 0,
        "summary": "8-15 GB unified memory: small chat model and quick 512px pictures",
        "image": ["stabilityai/sd-turbo"], "controlnet": False, "music": [], "planner": "",
        "text": {"main": "gemma3:4b", "vision": "gemma3:4b"},
        "video": "",
        "caps": {"main": {"ok": True}, "vision": {"ok": True},
                 "coding": _NO("coding needs 16 GB+ of memory"), "reasoning": _NO("deep reasoning needs 16 GB+ of memory"),
                 "diffusion": {"ok": True, "max_px": 512, "no_edit_lines": True},
                 "music": _NO("songs need a Mac with 16 GB+ of memory"),
                 "video": _NO("video needs a Mac with 32 GB+ of memory")},
    },
}


# ------------------------------------------------------------------ the hardware
def _run(cmd: List[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=8,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
    except Exception:
        return ""


def _ram_gb() -> float:
    try:
        if sys.platform == "darwin":
            return int(_run(["sysctl", "-n", "hw.memsize"]) or 0) / 1024**3
        if sys.platform == "win32":
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]
            ms = MS()
            ms.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
            return ms.ullTotalPhys / 1024**3
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) / 1024**2
    except Exception:
        pass
    return 0.0


def _cpu() -> str:
    if sys.platform == "darwin":
        return _run(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.processor()
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
        except Exception:
            return platform.processor()
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "CPU"


def _nvidia() -> Optional[Dict[str, Any]]:
    smi = shutil.which("nvidia-smi")
    if not smi and sys.platform == "win32":
        for c in (os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe"),
                  os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "NVIDIA Corporation", "NVSMI", "nvidia-smi.exe")):
            if os.path.isfile(c):
                smi = c
                break
    if not smi:
        return None
    out = _run([smi, "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"])
    best = None
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        try:
            vram = round(float(parts[1]) / 1024, 1)
        except ValueError:
            continue
        if not best or vram > best["vram_gb"]:
            best = {"vendor": "nvidia", "name": parts[0], "vram_gb": vram, "driver": parts[2], "backend": "cuda"}
    return best


def disk_free_gb(path: str) -> float:
    p = os.path.abspath(path)
    while p and not os.path.exists(p):
        p = os.path.dirname(p)
    try:
        return round(shutil.disk_usage(p or "/").free / 1024**3, 1)
    except OSError:
        return 0.0


def profile(install_dir: str = "") -> Dict[str, Any]:
    """What this machine is: OS, architecture, CPU, memory, GPU and free disk where PixelBro installs."""
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else ("x86_64" if machine in ("x86_64", "amd64") else machine)
    osname = {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux" if sys.platform.startswith("linux") else sys.platform)
    ram = round(_ram_gb(), 1)
    gpu: Dict[str, Any] = {"vendor": "", "name": "", "vram_gb": 0.0, "backend": ""}
    if osname == "macos" and arch == "arm64":
        chip = _run(["sysctl", "-n", "machdep.cpu.brand_string"])
        gpu = {"vendor": "apple", "name": f"{chip} GPU" if chip else "Apple GPU", "vram_gb": ram, "backend": "mps"}
    else:
        gpu = _nvidia() or gpu
    return {"v": VERSION, "os": osname, "arch": arch, "os_version": platform.release(), "cpu": _cpu(),
            "cores": os.cpu_count() or 0, "ram_gb": ram, "gpu": gpu,
            "disk_free_gb": disk_free_gb(install_dir or os.path.expanduser("~"))}


# ------------------------------------------------------------------ tier, plan, caps
def tier_id(p: Dict[str, Any]) -> str:
    """The tier for a profile ('' when PixelBro can't use this machine at all)."""
    ram = float(p.get("ram_gb") or 0)
    g = p.get("gpu") or {}
    if p.get("os") == "macos":
        if p.get("arch") != "arm64":
            return ""  # Intel Macs: no MLX/MPS engines
        return "mac-pro" if ram >= 47 else "mac-standard" if ram >= 31 else "mac-light" if ram >= 15 else "mac-minimal" if ram >= 7.5 else ""
    vram = float(g.get("vram_gb") or 0) if g.get("vendor") == "nvidia" else 0.0
    if vram >= 15.5 and ram >= 31:
        return "nv-pro"
    if vram >= 7.5 and ram >= 15:
        return "nv-standard"
    if vram >= 3.5 and ram >= 7.5:
        return "nv-light"
    if ram >= 15:
        return "cpu-standard"
    if ram >= 7.5:
        return "cpu-minimal"
    return ""


def why_unsupported(p: Dict[str, Any]) -> str:
    if p.get("os") == "macos" and p.get("arch") != "arm64":
        return "Intel Macs can't run PixelBro's Mac engines (they need Apple Silicon: M1 or newer)."
    return f"This machine has {p.get('ram_gb')} GB of memory; PixelBro needs at least 8 GB."


def plan(p: Dict[str, Any], install_dir: str = "") -> Dict[str, Any]:
    """The models to download for this machine, trimmed to fit its free disk space (optional items go first)."""
    tid = tier_id(p)
    if not tid:
        return {"tier": "", "ok": False, "why": why_unsupported(p)}
    t = TIERS[tid]
    out: Dict[str, Any] = {
        "tier": tid, "label": t["label"], "kind": t["kind"], "summary": t["summary"], "ok": True,
        "image": list(t["image"]), "controlnet": bool(t["controlnet"]), "music": list(t["music"]),
        "planner": t["planner"], "text": dict(t["text"]), "video": t.get("video", ""),
        "gpu_torch": "cuda" if (p.get("gpu") or {}).get("vendor") == "nvidia" and tid.startswith("nv-") else
                     ("mps" if t["kind"] == "mac" else "cpu"),
        "dropped": [],
    }
    free = float(p.get("disk_free_gb") or 0)
    # Optional items in the order they're dropped when the disk is short
    for _ in range(12):
        need = estimate_gb(out)
        if not free or need + 5 <= free:
            break
        if out["video"]:
            out["dropped"].append("video model (28 GB)")
            out["video"] = ""
        elif "acestep-v15-xl-sft" in out["music"]:
            out["music"].remove("acestep-v15-xl-sft")
            out["dropped"].append("XL song model")
        elif out["text"].get("coding") and out["text"].get("coding") != out["text"].get("main"):
            out["dropped"].append(f"coding model ({out['text'].pop('coding')})")
        elif out["text"].get("reasoning"):
            out["dropped"].append(f"deep reasoning model ({out['text'].pop('reasoning')})")
        elif out["controlnet"]:
            out["controlnet"] = False
            out["dropped"].append("picture-editing ControlNet")
        elif "acestep-v15-sft" in out["music"]:
            out["music"].remove("acestep-v15-sft")
            out["dropped"].append("SFT song model")
        elif out["music"]:
            out["music"], out["planner"] = [], ""
            out["dropped"].append("songs")
        else:
            break
    out["download_gb"] = round(estimate_gb(out), 1)
    out["fits"] = not free or out["download_gb"] + 5 <= free
    return out


def estimate_gb(pl: Dict[str, Any]) -> float:
    gb = SIZES["python"] + SIZES["torch-cuda" if pl.get("gpu_torch") == "cuda" else "torch-cpu"]
    gb += sum(SIZES.get(m, 3.0) for m in pl.get("image") or [])
    gb += SIZES["controlnet"] if pl.get("controlnet") else 0
    if pl.get("music"):
        gb += SIZES["ace-engine"] + SIZES["ace-base"] + sum(SIZES.get(m, 5.0) for m in pl["music"])
        gb += SIZES.get(pl.get("planner") or "", 0)
    gb += sum(SIZES.get(m, 5.0) for m in set((pl.get("text") or {}).values()))
    if pl.get("video"):
        gb += SIZES.get(pl["video"], 28.5) + SIZES["ltx-engine"]
    return gb


def caps(p: Dict[str, Any], have: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
    """Per job: can this machine's hardware run it ({"ok", "why", limits}). `have` (what is actually installed:
    {"music": [...], "image": [...]}) narrows the song and picture models to the ones on the disk."""
    tid = tier_id(p)
    if not tid:
        return {r: _NO(why_unsupported(p)) for r in JOB_NAMES}
    t = TIERS[tid]
    out: Dict[str, Dict[str, Any]] = {}
    for role in JOB_NAMES:
        c = dict(t["caps"].get(role) or _NO(f"{JOB_NAMES[role].lower()} isn't a job for this kind of device"))
        if role == "music" and c.get("ok"):
            allowed = list(t["music"])
            if have and isinstance(have.get("music"), list):
                allowed = [m for m in allowed if m in have["music"]] or list(have["music"])
            c["models"] = allowed
            c["xl"] = any("-xl-" in m for m in allowed)
        if role == "diffusion" and c.get("ok"):
            c["models"] = list(have.get("image") or t["image"]) if have else list(t["image"])
        out[role] = c
    return out


def describe(p: Dict[str, Any]) -> Dict[str, Any]:
    """Profile + tier + caps in one dict, for /v1/health."""
    tid = tier_id(p)
    return {"profile": p, "tier": tid, "tier_label": TIERS[tid]["label"] if tid else "Not supported",
            "tier_rank": TIERS[tid]["rank"] if tid else -1}


# ------------------------------------------------------------------ CLI for the installers
def _shell(pl: Dict[str, Any]) -> str:
    """bash/zsh variable assignments (values are fixed model names from this file, quoted anyway)."""
    def q(v: str) -> str:
        return "'" + str(v).replace("'", "") + "'"
    text = pl.get("text") or {}
    lines = [f"TIER={q(pl.get('tier', ''))}", f"TIER_LABEL={q(pl.get('label', ''))}", f"TIER_OK={1 if pl.get('ok') else 0}",
             f"TIER_WHY={q(pl.get('why', ''))}", f"GPU_TORCH={q(pl.get('gpu_torch', 'cpu'))}",
             f"IMAGE_MODELS=({' '.join(q(m) for m in pl.get('image') or [])})",
             f"CONTROLNET={1 if pl.get('controlnet') else 0}",
             f"MUSIC_MODELS=({' '.join(q(m) for m in pl.get('music') or [])})", f"PLANNER={q(pl.get('planner', ''))}",
             f"OLLAMA_MODELS=({' '.join(q(m) for m in sorted(set(text.values())))})",
             f"VIDEO_MODEL={q(pl.get('video', ''))}", f"DOWNLOAD_GB={q(pl.get('download_gb', 0))}",
             f"PLAN_FITS={1 if pl.get('fits', True) else 0}",
             f"DROPPED={q('; '.join(pl.get('dropped') or []))}"]
    return "\n".join(lines)


def main(argv: List[str]) -> int:
    cmd = argv[0] if argv else "plan"
    install_dir = ""
    fmt = "json"
    for a in argv[1:]:
        if a.startswith("--dir="):
            install_dir = a.split("=", 1)[1]
        elif a.startswith("--format="):
            fmt = a.split("=", 1)[1]
    p = profile(install_dir)
    if cmd == "profile":
        print(json.dumps({**describe(p), "caps": caps(p)}, indent=1))
        return 0
    pl = plan(p, install_dir)
    if fmt == "shell":
        print(_shell(pl))
    else:
        print(json.dumps({**pl, "profile": p}, indent=1))
    return 0 if pl.get("ok") else 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
