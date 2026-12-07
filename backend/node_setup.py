"""
Setting up a new Mac node from the Mac installer (deploy/mac/installer/install_mac.sh), 2026-11-23.

    python -m backend.node_setup plan [--format=shell]   what this Mac's hardware tier gets (tiers.py)
    python -m backend.node_setup init                     a fresh local settings database, set for this tier
    python -m backend.node_setup pictures                 download the tier's picture models
    python -m backend.node_setup video                    download the tier's video model (when it has one)

`init` refuses to touch an existing database: it is only for a brand-new node folder (PixelBro's own folder keeps its
database, chats and private-chat rules).
"""
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

from . import device_tiers

ROOT = Path(__file__).resolve().parent.parent


def plan() -> Dict[str, Any]:
    t = device_tiers.tiers()
    return t.plan(t.profile(str(ROOT)), str(ROOT))


def cmd_init() -> int:
    from . import database

    if database.DB_PATH.exists():
        print(f"A settings database already exists ({database.DB_PATH.name}); leaving it as it is.")
        return 0
    pl = plan()
    if not pl.get("ok"):
        print(pl.get("why"))
        return 3
    database.init_db()
    settings = database.get_settings()
    models = settings.get("models", {})
    text = pl.get("text") or {}

    def setm(slot: str, **kw: Any) -> None:
        models.setdefault(slot, {}).update(kw)

    if text.get("main"):
        setm("main", model_id=text["main"], provider="ollama")
    if text.get("vision"):
        setm("vision", model_id=text["vision"], provider="ollama")
    for role in ("coding", "reasoning"):
        if text.get(role):
            setm(role, model_id=text[role], provider="ollama")
    if pl.get("image"):
        setm("diffusion", model_id=pl["image"][0], provider="diffusion_mps")
    if pl.get("music"):
        best = "acestep-v15-xl-sft" if "acestep-v15-xl-sft" in pl["music"] else (
            "acestep-v15-sft" if "acestep-v15-sft" in pl["music"] else pl["music"][0])
        setm("music", model_id=best, provider="ace_step")
    if pl.get("video"):
        setm("video", model_id=pl["video"], provider="ltx_mlx")
    settings["models"] = models
    database.save_settings(settings)
    print(f"Settings made for this Mac's tier: {pl['label']}.")
    return 0


def cmd_pictures() -> int:
    from . import model_store

    py = ROOT / ".venv" / "bin" / "python"
    for repo in plan().get("image") or []:
        if model_store._hf_downloaded(repo):
            print(f"{repo}: already here")
            continue
        print(f"Downloading {repo}...", flush=True)
        rc = subprocess.run([str(py), "-c", model_store._DIFFUSION_DOWNLOAD_SCRIPT, repo]).returncode
        if rc != 0 or not model_store._hf_downloaded(repo):
            print(f"Downloading {repo} failed.")
            return 1
    return 0


def cmd_video() -> int:
    from . import model_store
    from . import video as video_mod

    model = plan().get("video") or ""
    if not model:
        print("This Mac's tier has no video model.")
        return 0
    if video_mod.pack_downloaded(model) and video_mod.text_encoder_downloaded():
        print(f"{model}: already here")
        return 0
    py = video_mod.LTX_DIR / ".venv" / "bin" / "python"
    print(f"Downloading {model} (about 28 GB)...", flush=True)
    rc = subprocess.run([str(py), "-c", model_store._VIDEO_DOWNLOAD_SCRIPT, str(video_mod.model_dir(model)),
                         video_mod.GEMMA_REPO, ",".join(video_mod.REQUIRED_PACK_FILES)], cwd=str(video_mod.LTX_DIR)).returncode
    ok = rc == 0 and video_mod.pack_downloaded(model) and video_mod.text_encoder_downloaded()
    print("Done." if ok else "Downloading the video model failed.")
    return 0 if ok else 1


def main(argv: list) -> int:
    cmd = argv[0] if argv else "plan"
    if cmd == "plan":
        pl = plan()
        if "--format=shell" in argv:
            print(device_tiers.tiers()._shell(pl))
        else:
            print(json.dumps(pl, indent=1))
        return 0 if pl.get("ok") else 3
    return {"init": cmd_init, "pictures": cmd_pictures, "video": cmd_video}.get(cmd, lambda: 2)()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
