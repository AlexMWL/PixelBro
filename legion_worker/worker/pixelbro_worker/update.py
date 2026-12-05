"""Signed updates sent by the paired Mac (POST /v1/update).

An update is a zip of this package plus a manifest (build number, version, the SHA-256 of every file) signed with
Ed25519. The public key is pinned on this PC by the installer from the folder copied over from the Mac
(update_key.pub); the Mac can never replace it remotely. The private key on the Mac only unlocks with a passphrase
its owner types for each update, so a Mac that's been broken into can't push code without it.

An update is refused when:
  - its signature doesn't match the pinned key;
  - its build number isn't newer than the installed one (an old, signed update can't be replayed);
  - any file is outside this package, of an unexpected type, or doesn't match its hash in the manifest.

Code-only updates swap the package folder (the previous one is kept) and restart. An update that changes the Python
packages (its requirements are part of the signed manifest) is staged instead: the worker restarts, installs the
packages with uv before loading anything else (`finish_staged`), then switches to the new code and restarts again.
Models the code needs are listed in models.json (also signed, inside the package); `ensure_models` downloads any
that are missing, in the background, every time the worker starts. If new code doesn't stay up, the supervisor puts
the previous code back.
"""

import hashlib
import io
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, Optional

from . import config

log = logging.getLogger("pixelbro_worker")

PUBKEY_PATH = config.HOME / "update_key.pub"
STATE_PATH = config.HOME / "update_state.json"
RESTART_FLAG = config.HOME / "restart.flag"
REQUIREMENTS_PATH = config.HOME / "requirements.txt"
STAGED_REQUIREMENTS = config.HOME / "requirements.staged.txt"
INSTALL_LOG = config.LOG_DIR / "update-install.log"
PACKAGE_INSTALL_TIMEOUT = 60 * 60
PKG_DIR = Path(__file__).resolve().parent
NEW_DIR = PKG_DIR.with_name(PKG_DIR.name + ".new")
OLD_DIR = PKG_DIR.with_name(PKG_DIR.name + ".old")
ALLOWED_EXT = {".py", ".html", ".ico", ".txt", ".json", ".css", ".js", ".png", ".svg"}
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_FILES = 200
CONFIRM_AFTER_SEC = 60  # the new code counts as good once it has stayed up this long
MAX_FAILED_STARTS = 2


class UpdateError(Exception):
    pass


def _file_list(pkg: Path) -> Dict[str, str]:
    """{relative posix path: sha256} of the package's own files (no caches, no hidden files)."""
    out: Dict[str, str] = {}
    for p in sorted(pkg.rglob("*")):
        rel = p.relative_to(pkg).as_posix()
        if not p.is_file() or "__pycache__" in rel.split("/") or any(part.startswith(".") for part in rel.split("/")):
            continue
        if p.suffix.lower() in ALLOWED_EXT:
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def code_hash_of(files: Dict[str, str]) -> str:
    return hashlib.sha256("\n".join(f"{k}:{v}" for k, v in sorted(files.items())).encode()).hexdigest()


_hash_cache: Dict[str, str] = {}


def code_hash() -> str:
    """Identifies exactly which code is installed (the Mac compares it with its own copy)."""
    if "v" not in _hash_cache:
        _hash_cache["v"] = code_hash_of(_file_list(PKG_DIR))
    return _hash_cache["v"]


def _state() -> Dict[str, Any]:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(state: Dict[str, Any]) -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_PATH)


def status() -> Dict[str, Any]:
    st = _state()
    return {"supported": True, "packages": True, "key": PUBKEY_PATH.is_file(), "build": int(st.get("build") or 0),
            "code_hash": code_hash(), "last": st.get("last") or {}, "models": models_status()}


def _verify(pub_pem: bytes, signature: bytes, data: bytes) -> bool:
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from cryptography.hazmat.primitives.serialization import load_pem_public_key
    except ImportError:  # only when testing without the package (it's always installed on the PC)
        return _verify_openssl(pub_pem, signature, data)
    key = load_pem_public_key(pub_pem)
    if not isinstance(key, Ed25519PublicKey):
        return False
    try:
        key.verify(signature, data)
        return True
    except InvalidSignature:
        return False


def _verify_openssl(pub_pem: bytes, signature: bytes, data: bytes) -> bool:
    exe = shutil.which("openssl")
    if not exe:
        return False
    with tempfile.TemporaryDirectory() as d:
        paths = {}
        for name, blob in (("pub.pem", pub_pem), ("sig", signature), ("data", data)):
            paths[name] = os.path.join(d, name)
            Path(paths[name]).write_bytes(blob)
        r = subprocess.run([exe, "pkeyutl", "-verify", "-pubin", "-inkey", paths["pub.pem"], "-rawin",
                            "-in", paths["data"], "-sigfile", paths["sig"]], capture_output=True, timeout=30)
        return r.returncode == 0


def _safe_rel(name: str) -> Optional[str]:
    if not name or name.startswith(("/", "\\")) or "\\" in name or ":" in name:
        return None
    parts = name.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts) or "__pycache__" in parts:
        return None
    if Path(name).suffix.lower() not in ALLOWED_EXT:
        return None
    return name


def apply(manifest: bytes, signature: bytes, package: bytes) -> Dict[str, Any]:
    """Checks a signed update and installs it into place. The caller restarts the worker afterwards."""
    if not PUBKEY_PATH.is_file():
        raise UpdateError("This PC has no update key yet. Set an update passphrase on the Mac, then copy the "
                          "legion_worker folder over and run the installer once.")
    if not _verify(PUBKEY_PATH.read_bytes(), signature, manifest):
        raise UpdateError("The update's signature doesn't match this PC's update key. Nothing was changed.")
    try:
        m = json.loads(manifest)
        build = int(m["build"])
        files = {str(k): str(v).lower() for k, v in dict(m["files"]).items()}
        version = str(m.get("version") or "")[:20]
    except (ValueError, KeyError, TypeError):
        raise UpdateError("The update's manifest isn't readable.")
    current = int(_state().get("build") or 0)
    if build <= current:
        raise UpdateError(f"That update (build {build}) isn't newer than what's installed (build {current}).")
    if not files or len(files) > MAX_FILES or any(_safe_rel(k) != k for k in files) or "__init__.py" not in files:
        raise UpdateError("The update lists files it isn't allowed to install.")
    want_req = str(m.get("requirements") or "")
    req_text = str(m.get("requirements_text") or "")
    have_req = hashlib.sha256(REQUIREMENTS_PATH.read_bytes()).hexdigest() if REQUIREMENTS_PATH.is_file() else ""
    needs_packages = bool(want_req and want_req != have_req)
    if needs_packages and (not req_text or hashlib.sha256(req_text.encode()).hexdigest() != want_req):
        raise UpdateError("This update needs different Python packages but doesn't carry its package list.")

    blobs: Dict[str, bytes] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(package)) as z:
            for info in z.infolist():
                if info.is_dir():
                    continue
                rel = _safe_rel(info.filename)
                if rel is None or rel not in files or info.file_size > MAX_FILE_BYTES:
                    raise UpdateError(f"The update contains a file it isn't allowed to: {info.filename[:80]}")
                data = z.read(info)
                if len(data) > MAX_FILE_BYTES or hashlib.sha256(data).hexdigest() != files[rel]:
                    raise UpdateError(f"{rel} doesn't match the signed manifest.")
                blobs[rel] = data
    except zipfile.BadZipFile:
        raise UpdateError("The update package isn't a valid zip.")
    missing = set(files) - set(blobs)
    if missing:
        raise UpdateError(f"The update is missing {len(missing)} file(s), e.g. {sorted(missing)[0]}.")

    if NEW_DIR.exists():
        shutil.rmtree(NEW_DIR)
    for rel, data in blobs.items():
        dest = NEW_DIR / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    if needs_packages:
        # Packages in use can't be replaced (Windows locks their files): install them on the next start, before
        # anything imports them
        STAGED_REQUIREMENTS.write_text(req_text, encoding="utf-8")
        st = _state()
        st["staged"] = {"build": build, "version": version, "previous_build": current, "at": int(time.time())}
        st["last"] = {"result": "installing packages", "build": build, "version": version, "at": int(time.time())}
        _save_state(st)
        log.info("update to build %s (%s) staged: new Python packages install on restart", build, version or "?")
        return {"ok": True, "build": build, "version": version, "packages": True}
    _swap_in(build, version, current)
    log.info("update to build %s (%s) installed; restarting", build, version or "?")
    return {"ok": True, "build": build, "version": version}


def _swap_in(build: int, version: str, previous: int) -> None:
    if OLD_DIR.exists():
        shutil.rmtree(OLD_DIR)
    os.replace(PKG_DIR, OLD_DIR)
    os.replace(NEW_DIR, PKG_DIR)
    st = _state()
    st.pop("staged", None)
    st.update({"build": build, "previous_build": previous, "pending": True, "failed_starts": 0,
               "installed_at": time.time(),
               "last": {"result": "installed", "build": build, "version": version, "at": int(time.time())}})
    _save_state(st)


def _find_uv() -> Optional[str]:
    home = Path.home()
    for c in (home / ".local" / "bin" / "uv.exe", Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "uv.exe",
              home / ".cargo" / "bin" / "uv.exe", home / ".local" / "bin" / "uv"):
        if c.is_file():
            return str(c)
    return shutil.which("uv")


def finish_staged() -> bool:
    """At the start of `serve`, before anything heavy is imported: installs a staged update's Python packages, then
    swaps its code in. True when the caller should exit so the supervisor starts the new code."""
    st = _state()
    staged = st.get("staged")
    if not staged:
        return False

    def give_up(why: str) -> bool:
        st2 = _state()
        st2.pop("staged", None)
        st2["last"] = {"result": "failed", "build": staged.get("build"), "why": why, "at": int(time.time())}
        _save_state(st2)
        shutil.rmtree(NEW_DIR, ignore_errors=True)
        STAGED_REQUIREMENTS.unlink(missing_ok=True)
        log.warning("staged update build %s not installed: %s", staged.get("build"), why)
        return False

    if not NEW_DIR.is_dir() or not STAGED_REQUIREMENTS.is_file():
        return give_up("its files went missing")
    uv = _find_uv()
    if not uv:
        return give_up("uv (the package installer) wasn't found")
    log.info("installing the Python packages for update build %s", staged.get("build"))
    INSTALL_LOG.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(INSTALL_LOG, "a", encoding="utf-8", errors="replace") as out:
            out.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} build {staged.get('build')} ===\n")
            out.flush()
            r = subprocess.run([uv, "pip", "install", "--python", sys.executable, "-r", str(STAGED_REQUIREMENTS)],
                               stdout=out, stderr=subprocess.STDOUT, timeout=PACKAGE_INSTALL_TIMEOUT,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        return give_up(f"the package install didn't run ({exc})")
    if r.returncode != 0:
        return give_up("the package install failed (see logs/update-install.log)")
    os.replace(STAGED_REQUIREMENTS, REQUIREMENTS_PATH)
    _swap_in(int(staged.get("build") or 0), str(staged.get("version") or ""), int(staged.get("previous_build") or 0))
    log.info("packages installed; switching to update build %s", staged.get("build"))
    return True


# ------------------------------------------------------------------ models the code needs (models.json)
MODELS_FILE = PKG_DIR / "models.json"
_models: Dict[str, Any] = {"state": "idle", "current": "", "done": [], "error": ""}


def models_status() -> Dict[str, Any]:
    return dict(_models)


def ensure_models_in_background() -> None:
    threading.Thread(target=_ensure_models, name="model-downloads", daemon=True).start()


def _ensure_models() -> None:
    """Downloads the models this PC's hardware tier calls for (tiers.py) that aren't here yet: image models and the
    ControlNet from Hugging Face, song models through ACE-Step's downloader, text models through the local Ollama.
    Already-present models cost nothing. models.json (from an update) can only add to an older worker's list; on a
    tiered worker the tier decides, so an update never pushes 14B models onto a 4 GB card."""
    from . import tiers

    pl = tiers.plan(tiers.profile(str(config.home())))
    if pl.get("ok"):
        want = {"image": pl["image"], "controlnet": pl["controlnet"], "ollama": sorted(set(pl["text"].values())),
                "music": pl["music"], "planner": pl["planner"]}
    else:
        try:
            want = json.loads(MODELS_FILE.read_text(encoding="utf-8")) if MODELS_FILE.is_file() else {}
        except (OSError, ValueError):
            want = {}
    if not want:
        return
    try:
        _ensure_music(want)
    except Exception as exc:
        log.warning("song model check failed: %s", exc)
    _models.update(state="checking", error="")
    try:
        from huggingface_hub import hf_hub_download, snapshot_download

        cfg = config.load()
        for repo in [str(r) for r in want.get("image") or []]:
            try:
                snapshot_download(repo, allow_patterns=["model_index.json"], local_files_only=True)
                present = True
            except Exception:
                present = False
            if not present:
                _models.update(state="downloading", current=repo)
                log.info("downloading image model %s (listed by an update)", repo)
                from .image import download_image_model

                download_image_model(repo)
            else:
                from .image import DMD_LORA, _is_dmd

                if _is_dmd(repo):
                    hf_hub_download(*DMD_LORA)  # the 8-step LoRA (a no-op once cached)
            if repo not in cfg.get("image_models", []):
                config.update(image_models=list(cfg.get("image_models", [])) + [repo])
                cfg = config.load()
            _models["done"].append(repo)
        if want.get("controlnet"):
            from .image import CONTROLNET_FILES, CONTROLNET_REPO, controlnet_files

            if controlnet_files() is None:
                _models.update(state="downloading", current=CONTROLNET_REPO)
                log.info("downloading the picture-editing ControlNet (listed by an update)")
                for f in CONTROLNET_FILES:
                    hf_hub_download(CONTROLNET_REPO, f)
            _models["done"].append(CONTROLNET_REPO)
        names = [str(n) for n in want.get("ollama") or []]
        if names:
            import httpx

            from . import ollama

            base = ollama.base()
            try:
                have = {m.get("name") for m in httpx.get(f"{base}/api/tags", timeout=10).json().get("models", [])}
            except Exception:
                have = None  # Ollama isn't running: try again next start
            for name in names if have is not None else []:
                if name in have or f"{name}:latest" in have:
                    continue
                _models.update(state="downloading", current=name)
                log.info("pulling Ollama model %s (listed by an update)", name)
                httpx.post(f"{base}/api/pull", json={"model": name, "stream": False}, timeout=None).raise_for_status()
                _models["done"].append(name)
        _models.update(state="done", current="")
    except Exception as exc:
        _models.update(state="failed", error=str(exc)[:300])
        log.warning("downloading a model failed: %s", exc)


def _ensure_music(want: Dict[str, Any]) -> None:
    """The tier's song models and planner, when ACE-Step itself is installed (the installer sets it up)."""
    music, planner = [str(m) for m in want.get("music") or []], str(want.get("planner") or "")
    if not music:
        return
    cfg = config.load()
    ace = Path(cfg["ace_dir"])
    dl = ace / ".venv" / ("Scripts/acestep-download.exe" if config.IS_WINDOWS else "bin/acestep-download")
    if not dl.exists():
        return
    ck = ace / "checkpoints"
    env = {**os.environ, "ACESTEP_PROJECT_ROOT": str(ace)}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    for m in [x for x in music if x != "acestep-v15-turbo"] + ([planner] if planner else []):
        if (ck / m).is_dir():
            continue
        _models.update(state="downloading", current=m)
        log.info("downloading song model %s (this PC's tier)", m)
        subprocess.run([str(dl), "--model", m, "--skip-main"], cwd=str(ace), env=env, check=True, creationflags=flags)
        _models["done"].append(m)
    if planner and (ck / planner).is_dir() and cfg.get("ace_lm_model") != planner:
        config.update(ace_lm_model=planner)


def request_restart() -> None:
    RESTART_FLAG.write_text(str(time.time()))


# ------------------------------------------------------------------ used by the supervisor (`supervise`)
def _judges_update(st: Dict[str, Any], started: float) -> bool:
    """Only a process started after the update was installed says anything about the new code."""
    return bool(st.get("pending")) and started > float(st.get("installed_at") or 0)


def note_start_result(started: float) -> None:
    """After the service exits: a fresh update that keeps dying within a minute is rolled back."""
    st = _state()
    if not _judges_update(st, started):
        return
    if time.time() - started >= CONFIRM_AFTER_SEC:
        confirm(started)
        return
    st["failed_starts"] = int(st.get("failed_starts") or 0) + 1
    _save_state(st)
    if st["failed_starts"] >= MAX_FAILED_STARTS:
        rollback("the new code kept stopping right after it started")


def confirm(started: float) -> None:
    st = _state()
    if _judges_update(st, started):
        st.update(pending=False, failed_starts=0)
        _save_state(st)
        if OLD_DIR.exists():
            shutil.rmtree(OLD_DIR, ignore_errors=True)
        log.info("update build %s confirmed", st.get("build"))


def rollback(why: str) -> None:
    st = _state()
    if not OLD_DIR.exists():
        st.update(pending=False)
        _save_state(st)
        return
    bad = PKG_DIR.with_name(PKG_DIR.name + ".failed")
    if bad.exists():
        shutil.rmtree(bad, ignore_errors=True)
    os.replace(PKG_DIR, bad)
    os.replace(OLD_DIR, PKG_DIR)
    failed = st.get("build")
    # The failed build stays "used": the same package can't be sent again, only a newer one
    st.update(pending=False, failed_starts=0,
              last={"result": "rolled back", "build": failed, "why": why, "at": int(time.time())})
    _save_state(st)
    log.warning("update build %s rolled back: %s", failed, why)
