"""
Model storage for the Models page: what is on disk, download-now, and remove.

Three kinds of model live in three places:
  - "ollama":    chat/coding/reasoning models, managed by Ollama (its own store and API)
  - "diffusion": image models, in the Hugging Face cache (~/.cache/huggingface/hub/models--org--name)
  - "music":     ACE-Step DiT models, in vendor/ACE-Step-1.5/checkpoints/<model-id>

Image and music models normally download the first time they're used; download() fetches them ahead
of time. remove() refuses to delete a model that a job is currently set to use.
"""

import asyncio
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from .catalog import RECOMMENDED_MODELS
from .database import get_settings, is_valid_model_id
from .music import ACE_DIR
from . import video as video_mod

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HF_HUB_DIR = Path(os.environ.get("HF_HUB_CACHE") or (Path.home() / ".cache" / "huggingface" / "hub"))
ACE_CHECKPOINTS = ACE_DIR / "checkpoints"
ACE_DOWNLOAD_BIN = ACE_DIR / ".venv" / "bin" / "acestep-download"
# Only the swappable DiT models; the shared parts (VAE, text encoder, lyric LM) are never offered for removal.
MUSIC_MODELS = ("acestep-v15-turbo", "acestep-v15-sft", "acestep-v15-base", "acestep-v15-xl-sft", "acestep-v15-xl-base",
                "acestep-v15-xl-turbo")
_HF_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.\-]{0,95}$")
BUILTIN_IMAGE_MODELS = {"pixelbro-blueprint-synth"}

# Same files the image worker loads (fp16 safetensors), so a pre-download is exactly what generation needs.
_DIFFUSION_DOWNLOAD_SCRIPT = (
    "import sys\n"
    "from diffusers import DiffusionPipeline\n"
    "mid = sys.argv[1]\n"
    "try:\n"
    "    DiffusionPipeline.download(mid, variant='fp16', use_safetensors=True)\n"
    "except Exception:\n"
    "    DiffusionPipeline.download(mid, use_safetensors=True)\n"
)

# Only the files the distilled video pipeline loads (not the full 60 GB repo), then the text encoder
_VIDEO_DOWNLOAD_SCRIPT = (
    "import sys\n"
    "from huggingface_hub import snapshot_download\n"
    "dest, gemma, files = sys.argv[1], sys.argv[2], sys.argv[3].split(',')\n"
    "snapshot_download('dgrauet/ltx-2.3-mlx-q4', local_dir=dest, allow_patterns=['*.json', '*.txt', '*.md', 'LICENSE', *files])\n"
    "snapshot_download(gemma)\n"
)

_download_lock = asyncio.Lock()
# The one download that may run at a time. It lives on the server, independent of any page, so closing
# or reloading the app (or an iPhone locking) doesn't cancel it; pages just watch this state.
_download_state: Dict[str, Any] = {}
_download_task: Optional[asyncio.Task] = None


class ModelStoreError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _dir_size(path: Path, follow_links: bool = False) -> int:
    """Bytes in a folder. huggingface_hub 2.x keeps model files in one shared store (hub/blobs/xx/<hash>) and links
    each repo's blobs/ entries to it, so a Hugging Face repo folder holds almost nothing but links: with
    follow_links the link targets are counted too (each file once), which is the repo's real size."""
    total = 0
    seen = set()
    for root, _dirs, files in os.walk(path):
        for f in files:
            fp = Path(root) / f
            try:
                if fp.is_symlink() and not follow_links:
                    continue
                st = fp.stat()  # follows a link to its target
            except OSError:
                continue
            key = (st.st_dev, st.st_ino)
            if key not in seen:
                seen.add(key)
                total += st.st_size
    return total


def _remove_hf_cache_repo(path: Path) -> int:
    """Deletes a cached Hugging Face repo, plus the shared-store files that only it used, and returns the bytes
    freed. Deleting the repo folder alone removes just its links and leaves the weights behind (an earlier
    removal of runwayml/stable-diffusion-v1-5 kept 2.6 GB on disk that way)."""
    try:
        from huggingface_hub import scan_cache_dir

        info = scan_cache_dir(HF_HUB_DIR)
        repo = next((r for r in info.repos if Path(r.repo_path).resolve() == path.resolve()), None)
        if repo is not None and repo.revisions:
            strategy = info.delete_revisions(*[rev.commit_hash for rev in repo.revisions])
            freed = int(strategy.expected_freed_size)
            strategy.execute()  # also sweeps shared blobs nothing else links to
            if path.exists():  # leftovers outside any revision, such as half-finished downloads
                freed += _dir_size(path)
                shutil.rmtree(path, ignore_errors=True)
            return freed
    except Exception:
        pass
    freed = _dir_size(path)  # not a complete cache entry (or no huggingface_hub): plain delete
    shutil.rmtree(path, ignore_errors=True)
    return freed


def _hf_dir(repo_id: str) -> Path:
    if not _HF_REPO_RE.fullmatch(repo_id or ""):
        raise ModelStoreError("That isn't a valid Hugging Face model ID (expected owner/name).")
    base = os.path.abspath(str(HF_HUB_DIR))
    full = os.path.normpath(os.path.join(base, "models--" + repo_id.replace("/", "--")))
    if not full.startswith(base + os.sep):
        raise ModelStoreError("Invalid model path.")
    return Path(full)


def _music_dir(model_id: str) -> Path:
    if model_id not in MUSIC_MODELS:
        raise ModelStoreError("Unknown music model.")
    base = os.path.abspath(str(ACE_CHECKPOINTS))
    full = os.path.normpath(os.path.join(base, model_id))
    if not full.startswith(base + os.sep):
        raise ModelStoreError("Invalid music model path.")
    return Path(full)


def _hf_downloaded(repo_id: str) -> bool:
    """True only when a snapshot has the pipeline index AND real UNet weights (a partial download has neither)."""
    base = os.path.abspath(str(HF_HUB_DIR))
    try:
        snaps_str = os.path.normpath(os.path.join(str(_hf_dir(repo_id)), "snapshots"))
    except ModelStoreError:
        return False
    if not snaps_str.startswith(base + os.sep):
        return False
    snaps = Path(snaps_str)
    if not snaps.is_dir():
        return False
    for snap in snaps.iterdir():
        unet = snap / "unet"
        if not (snap / "model_index.json").exists() or not unet.is_dir():
            continue
        for f in unet.iterdir():
            try:
                if f.suffix in (".safetensors", ".bin") and f.resolve().stat().st_size > 50 * 1024**2:
                    return True
            except OSError:
                pass
    return False


def _music_downloaded(model_id: str) -> bool:
    if model_id not in MUSIC_MODELS:
        return False
    base = os.path.abspath(str(ACE_CHECKPOINTS))
    d_str = os.path.normpath(os.path.join(base, model_id))
    if not d_str.startswith(base + os.sep):
        return False
    d = Path(d_str)
    return d.is_dir() and any(p.suffix in (".safetensors", ".bin", ".pt") for p in d.rglob("*") if p.is_file())


def _expected_bytes(kind: str, model_id: str) -> int:
    for entry in RECOMMENDED_MODELS.get(kind if kind in ("diffusion", "music", "video") else "music", []):
        if entry["id"] == model_id and entry.get("size_gb"):
            return int(entry["size_gb"] * 1024**3)
    return 0


def roles_using(kind: str, model_id: str) -> List[str]:
    """Jobs (settings slots) currently configured to use this model."""
    if kind == "video":
        # Video has a single model, so "in use" would mean it could never be removed. Only a clip that is
        # rendering right now blocks removal; afterwards the Video job just shows "Not downloaded".
        return ["video (rendering now)"] if video_mod.video_engine.busy else []
    models = get_settings().get("models", {})
    out = []
    for slot, cfg in models.items():
        same = str(cfg.get("model_id", "")).replace(":latest", "") == model_id.replace(":latest", "")
        if not same:
            continue
        if kind == "music" and slot == "music":
            out.append(slot)
        elif kind == "diffusion" and slot == "diffusion":
            out.append(slot)
        elif kind == "ollama" and slot not in ("music", "diffusion") and cfg.get("provider") == "ollama":
            out.append(slot)
    return out


def _local_status() -> Dict[str, Any]:
    images = []
    ids = [e["id"] for e in RECOMMENDED_MODELS.get("diffusion", [])]
    configured = get_settings()["models"].get("diffusion", {}).get("model_id", "")
    if configured and configured not in ids:
        ids.append(configured)
    for mid in ids:
        if mid in BUILTIN_IMAGE_MODELS:
            images.append({"id": mid, "downloaded": True, "builtin": True, "size_bytes": 0})
            continue
        downloaded = _hf_downloaded(mid)
        size = 0
        if downloaded:
            try:
                size = _dir_size(_hf_dir(mid) / "blobs", follow_links=True)
            except ModelStoreError:
                pass
        images.append({"id": mid, "downloaded": downloaded, "builtin": False, "size_bytes": size})
    videos = []
    for entry in RECOMMENDED_MODELS.get("video", []):
        mid = entry["id"]
        pack = video_mod.pack_downloaded(mid)
        gemma = video_mod.text_encoder_downloaded()
        size = (_dir_size(video_mod.model_dir(mid)) if video_mod.model_dir(mid).exists() else 0) + (
            _dir_size(video_mod._hf_cache_dir(video_mod.GEMMA_REPO) / "blobs", follow_links=True) if gemma else 0
        )
        videos.append({"id": mid, "downloaded": pack and gemma, "size_bytes": size})
    music = []
    for mid in MUSIC_MODELS:
        downloaded = _music_downloaded(mid)
        music.append({"id": mid, "downloaded": downloaded, "size_bytes": _dir_size(ACE_CHECKPOINTS / mid) if downloaded else 0})
    return {"diffusion": images, "music": music, "video": videos}


async def storage_status() -> Dict[str, Any]:
    return await asyncio.to_thread(_local_status)


def download_status() -> Dict[str, Any]:
    return dict(_download_state)


def _apply_progress(line: str) -> None:
    try:
        obj = json.loads(line)
    except ValueError:
        return
    if obj.get("error"):
        _download_state.update(error=str(obj["error"])[:400])
    if obj.get("status"):
        _download_state["status"] = str(obj["status"])[:120]
    if obj.get("completed") and obj.get("total"):
        _download_state.update(completed=int(obj["completed"]), total=int(obj["total"]))


async def _run_subprocess(cmd: List[str], watch_dir, expected: int, cwd: Optional[str] = None) -> None:
    """Runs a downloader, reporting progress as its target folder grows."""
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=cwd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )
    tail: List[str] = []

    async def read_stderr() -> None:
        assert proc.stderr is not None
        async for raw in proc.stderr:
            line = raw.decode("utf-8", "replace").strip()
            if line:
                tail.append(line[-300:])
                del tail[:-8]

    reader = asyncio.create_task(read_stderr())
    while proc.returncode is None:
        try:
            await asyncio.wait_for(proc.wait(), timeout=1.5)
        except asyncio.TimeoutError:
            pass
        dirs = watch_dir if isinstance(watch_dir, (list, tuple)) else [watch_dir]
        done = sum([await asyncio.to_thread(_dir_size, d, True) for d in dirs if d.exists()])
        if expected:
            _download_state.update(status="downloading", completed=min(done, int(expected * 0.99)), total=expected)
        else:
            _download_state.update(status=f"downloading ({done / 1024**3:.1f} GB so far)")
    await reader
    if proc.returncode != 0:
        reason = next((l for l in reversed(tail) if "error" in l.lower()), tail[-1] if tail else "")
        _download_state["error"] = f"Download failed (exit {proc.returncode}). {reason}".strip()[:400]


async def _download_job(kind: str, model_id: str, pull_ollama, on_done=None) -> None:
    try:
        if kind == "ollama":
            async for line in pull_ollama(model_id):
                _apply_progress(line)
        elif kind == "diffusion":
            python_exe = PROJECT_ROOT / ".venv" / "bin" / "python"
            cmd = [str(python_exe if python_exe.exists() else sys.executable), "-c", _DIFFUSION_DOWNLOAD_SCRIPT, model_id]
            await _run_subprocess(cmd, _hf_dir(model_id), _expected_bytes(kind, model_id))
            if not _download_state.get("error") and not _hf_downloaded(model_id):
                _download_state["error"] = "The download finished but the model weights are missing."
        elif kind == "video":
            py = video_mod.LTX_DIR / ".venv" / "bin" / "python"
            cmd = [str(py), "-c", _VIDEO_DOWNLOAD_SCRIPT, str(video_mod.model_dir(model_id)), video_mod.GEMMA_REPO,
                   ",".join(video_mod.REQUIRED_PACK_FILES)]
            await _run_subprocess(
                cmd, [video_mod.model_dir(model_id), video_mod._hf_cache_dir(video_mod.GEMMA_REPO)],
                _expected_bytes(kind, model_id), cwd=str(video_mod.LTX_DIR),
            )
            if not _download_state.get("error") and not (video_mod.pack_downloaded(model_id) and video_mod.text_encoder_downloaded()):
                _download_state["error"] = "The download finished but some video model files are missing."
        elif kind == "music":
            cmd = [str(ACE_DOWNLOAD_BIN), "--model", model_id, "--skip-main", "--dir", str(ACE_CHECKPOINTS)]
            await _run_subprocess(cmd, ACE_CHECKPOINTS / model_id, _expected_bytes(kind, model_id), cwd=str(ACE_DIR))
    except Exception as exc:  # report, never crash the server
        _download_state["error"] = f"{type(exc).__name__}: {exc}"[:400]
    finally:
        _download_state.update(done=True, status="error" if _download_state.get("error") else "success")
        if _download_lock.locked():
            _download_lock.release()
        if on_done:
            try:
                await on_done(download_status())
            except Exception:
                pass


async def start_download(kind: str, model_id: str, pull_ollama, on_done=None) -> Dict[str, Any]:
    """Validate and start a background download. Raises ModelStoreError if refused."""
    global _download_task
    if kind == "ollama":
        if not is_valid_model_id(model_id):
            raise ModelStoreError("Invalid model name.")
    elif kind == "diffusion":
        if model_id in BUILTIN_IMAGE_MODELS:
            raise ModelStoreError("The built-in renderer doesn't need downloading.")
        _hf_dir(model_id)  # validates the ID
    elif kind == "music":
        if model_id not in MUSIC_MODELS:
            raise ModelStoreError("Unknown music model.")
        if not ACE_DOWNLOAD_BIN.exists():
            raise ModelStoreError("ACE-Step isn't installed.")
    elif kind == "video":
        if model_id not in {e["id"] for e in RECOMMENDED_MODELS.get("video", [])}:
            raise ModelStoreError("Unknown video model.")
        if not video_mod.installed():
            raise ModelStoreError("The ltx-2-mlx engine isn't installed.")
    else:
        raise ModelStoreError("Unknown model type.")
    if _download_lock.locked():
        cur = _download_state.get("model_id", "another model")
        raise ModelStoreError(f"Already downloading {cur}. Wait for it to finish.", 409)
    await _download_lock.acquire()
    _download_state.clear()
    _download_state.update(kind=kind, model_id=model_id, status="starting", completed=0, total=0, error="", done=False)
    _download_task = asyncio.create_task(_download_job(kind, model_id, pull_ollama, on_done))
    return download_status()


async def remove(kind: str, model_id: str, ollama_host: str, client_kwargs: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Delete a downloaded model. Refused while any job is set to use it."""
    users = roles_using(kind, model_id)
    if users:
        raise ModelStoreError(f"In use by: {', '.join(users)}. Switch that job to another model first.", 409)
    if _download_lock.locked():
        raise ModelStoreError("A download is running. Try again when it finishes.", 409)

    if kind == "ollama":
        if not is_valid_model_id(model_id):
            raise ModelStoreError("Invalid model name.")
        async with httpx.AsyncClient(timeout=30.0, **(client_kwargs or {})) as client:
            r = await client.request("DELETE", f"{ollama_host}/api/delete", json={"model": model_id, "name": model_id})
        if r.status_code == 404:
            raise ModelStoreError("Ollama doesn't have that model.", 404)
        if r.status_code >= 400:
            raise ModelStoreError(f"Ollama refused to delete it (HTTP {r.status_code}).", 502)
        return {"ok": True, "freed_bytes": None}

    if kind == "diffusion":
        if model_id in BUILTIN_IMAGE_MODELS:
            raise ModelStoreError("The built-in renderer can't be removed.")
        allowed_base = os.path.abspath(str(HF_HUB_DIR))
        path_str = os.path.normpath(str(_hf_dir(model_id)))
    elif kind == "music":
        allowed_base = os.path.abspath(str(ACE_CHECKPOINTS))
        path_str = os.path.normpath(str(_music_dir(model_id)))
    elif kind == "video":
        if model_id not in {e["id"] for e in RECOMMENDED_MODELS.get("video", [])}:
            raise ModelStoreError("Unknown video model.")
        # The video pack (a plain folder) plus its Gemma text encoder (a Hugging Face cache repo, used by nothing
        # else in PixelBro)
        vid_base = os.path.abspath(str(video_mod.LTX_MODELS_DIR))
        pack_str = os.path.normpath(os.path.join(vid_base, model_id))
        if not pack_str.startswith(vid_base + os.sep):
            raise ModelStoreError("Invalid video model path.")
        pack = Path(pack_str)
        gemma = video_mod._hf_cache_dir(video_mod.GEMMA_REPO)
        if not pack.exists() and not gemma.exists():
            raise ModelStoreError("That model isn't downloaded.", 404)
        freed = 0
        if pack.exists():
            freed += await asyncio.to_thread(_dir_size, pack)
            await asyncio.to_thread(shutil.rmtree, pack)
        if gemma.exists():
            freed += await asyncio.to_thread(_remove_hf_cache_repo, gemma)
        return {"ok": True, "freed_bytes": freed}
    else:
        raise ModelStoreError("Unknown model type.")
    if not path_str.startswith(allowed_base + os.sep):
        raise ModelStoreError("Invalid model path.")
    path = Path(path_str)
    if not path.exists():
        raise ModelStoreError("That model isn't downloaded.", 404)
    if kind == "diffusion":
        return {"ok": True, "freed_bytes": await asyncio.to_thread(_remove_hf_cache_repo, path)}
    freed = await asyncio.to_thread(_dir_size, path)
    await asyncio.to_thread(shutil.rmtree, path)
    return {"ok": True, "freed_bytes": freed}
