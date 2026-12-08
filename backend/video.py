"""
Local video generation with LTX-2.3 (int4) on Apple Silicon, via the MIT-licensed MLX port in
vendor/ltx-2-mlx (its own Python environment, like ACE-Step for music).

Each request is one `ltx-2-mlx generate --distilled` run: it loads the Gemma text encoder, encodes the
prompt, frees it, renders the clip with the distilled transformer (half resolution, then a 2x spatial
upscale) and writes an MP4 with matching stereo audio. Nothing stays in memory afterwards, so there is
no idle server to shut down. Runs are offline: weights must already be downloaded (Models > Storage).
"""

import asyncio
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LTX_DIR = PROJECT_ROOT / "vendor" / "ltx-2-mlx"
LTX_BIN = LTX_DIR / ".venv" / "bin" / "ltx-2-mlx"
LTX_PYTHON = LTX_DIR / ".venv" / "bin" / "python"
# Live draft: the engine's stepwise preview on every denoising step of both passes (see ltx_preview_launcher.py).
# Each step decodes a window from the middle of the clip as an animated WebP, from step 1 (the rough layout, about
# 45 s in) to the last full-resolution step; the newest one is published at the same URL as it is written.
PREVIEW_LAUNCHER = Path(__file__).resolve().parent / "ltx_preview_launcher.py"
PREVIEW_WORK_DIR = PROJECT_ROOT / "cache" / "video_preview"  # outside static/: only the newest draft is published
# Pass-1 window: 4 latent frames = 25 frames (~1 s of motion); pass 2 uses 2 (9 frames). With WebP quality 75
# (ltx_preview_launcher.py) a draft is 0.3-0.6 MB, light enough to stream to phones on mobile data.
PREVIEW_LATENT_FRAMES = 4
_DRAFT_NAME_RE = re.compile(r"_s(\d)_step(\d+)of(\d+)\.webp$")
LTX_MODELS_DIR = LTX_DIR / "models"
GEMMA_REPO = "mlx-community/gemma-3-12b-it-4bit"
GENERATED_VIDEO_DIR = PROJECT_ROOT / "static" / "generated_video"
FRAME_RATE = 24
RUN_TIMEOUT_SEC = 60 * 60  # an M1 Pro takes minutes per clip; an hour means something is stuck
FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"

# Speed-ups documented by ltx-2-mlx (docs/PIPELINES.md, "Speed"), both on by default:
# - float16 attention/feed-forward inside the DiT (the residual stream stays float32; a step that comes out
#   non-finite is recomputed in float32 automatically)
# - block-sparse self-attention in the distilled stage 2 (NVIDIA's Sol-Attn routing, the thresholds NVIDIA
#   ships for LTX). It only engages above 4,096 stage-2 tokens (about 5 s at 704x448), so short clips are unchanged
#   and long clips, where stage 2's attention dominates, gain the most. Output changes very slightly.
FAST_COMPUTE_ENV = {"LTX2_COMPUTE_DTYPE": "float16"}
SPARSE_STAGE2_ENV = {"LTX2_SOL_TAU": "1.0,1.25,1.5"}

# Realism. LTX drifts toward a glossy CGI / cartoon look unless the prompt pins down real footage, so unless the
# request asks for a stylized medium: the prompt ends with a live-action camera description, and fresh shots get a
# negative prompt through NAG (Normalized Attention Guidance: the distilled pipeline has no CFG, NAG adds one extra
# cross-attention per call, about +14 % per step; video only, so the soundtrack is untouched). Extending a clip
# can't take a negative prompt; there the clip it continues already sets the look.
STYLIZED_RE = re.compile(  # names of a medium, not things that merely appear in a scene ("a man painting a fence")
    r"\b(cartoons?|animated|animation|anime|manga|pixar|claymation|stop[- ]motion|illustrat(?:ed|ion)|watercolou?r|"
    r"oil[- ]painting|comic[- ]book|cel[- ]shaded|3d[- ]render(?:ed)?|cgi|low[- ]poly|pixel[- ]art|voxel|hand[- ]drawn|"
    r"in the style of (?:a |an )?(?:painting|drawing|sketch|video game))\b", re.IGNORECASE)
REALISM_NEGATIVE = (
    "cartoon, animation, anime, illustration, drawing, painting, 3D render, CGI, video game graphics, plastic toy look, "
    "waxy smooth skin, airbrushed, oversaturated colors, artificial lighting, flat lighting, blurry, low detail, "
    "distorted faces, deformed hands, warped proportions, glossy CG render, unnatural morphing, flickering, text, watermark"
)
REALISM_SUFFIX = (
    " Photorealistic live-action footage filmed on a real cinema camera: natural light and true-to-life color, real-world "
    "textures (skin pores, fabric weave, dust, wet surfaces), subtle film grain, realistic motion and physics."
)
_REAL_HINT_RE = re.compile(r"\b(photoreal\w*|live[- ]action|real footage|documentary footage|filmed on)\b", re.IGNORECASE)


# Adult scenes. LTX-2.3 was trained without explicit material, so a sexual prompt gets two community LoRAs (adult
# anatomy and motion), attached as run-time adapters (LTX2_LORA_MODE=unfused: fusing into the int4 weights would
# re-quantize away most of a LoRA's update). Fresh clips only; an extended clip already carries its look. Ordinary
# clips never load them. Files live in vendor/ltx-2-mlx/loras.
ADULT_LORA_DIR = LTX_DIR / "loras"
ADULTS_ONLY_NEGATIVE = "child, minor, underage, teen, young-looking, childlike"  # NAG negative on adult clips
ADULT_LORAS = (
    ("nsfw-helper-multi-concept-experimental-ltx-2.3.safetensors", 0.55),  # chfm: explicit concepts and anatomy (0.8 overrode the prompt)
    ("LTX2.3-NSFWMOTION_00750.safetensors", 0.45),  # lynaNSFW: explicit motion (author uses 0.7 on the distilled model)
)


def adult_loras(prompt: str) -> list:
    """The `--lora PATH STRENGTH` arguments for a sexual prompt (only the files that are present), else []."""
    from . import content_guard

    if not content_guard.is_sexual(prompt):
        return []
    out: list = []
    for name, strength in ADULT_LORAS:
        path = ADULT_LORA_DIR / name
        if path.is_file():
            out += ["--lora", str(path), str(strength)]
    return out


def realism(prompt: str) -> bool:
    """Should this clip be pushed toward real footage? Yes, unless the prompt asks for a stylized medium."""
    return not STYLIZED_RE.search(prompt or "")


# Finishing pass. Real cameras record grain and a gentler tone curve; LTX renders come out too clean and punchy
# (glossy surfaces, crushed blacks), which reads as CGI, and the engine's own file is only ~0.6 Mbps (blocky on a
# phone). Realistic clips get a light film grade (black point lifted a touch, slightly lower contrast and
# saturation) and fine moving grain; every clip gets a high-quality encode.
FILM_LOOK = ("curves=all='0/0.025 0.5/0.505 1/0.985',eq=contrast=0.97:saturation=0.9,"
             "noise=c0s=7:c0f=t+u:c1s=2:c1f=t+u:c2s=2:c2f=t+u")
CLIP_ENCODE = ["-c:v", "libx264", "-preset", "slow", "-crf", "17", "-pix_fmt", "yuv420p", "-profile:v", "high",
               "-movflags", "+faststart"]


async def finish_clip(path: Path, realistic: bool, timeout: float = 900) -> bool:
    """Re-encodes a finished clip in place (the film look when it's meant to look real). False leaves it as it was."""
    tmp = path.with_name(f"{path.stem}.finishing.mp4")
    vf = ",".join(["setsar=1", *([FILM_LOOK] if realistic else [])])
    try:
        p = await asyncio.create_subprocess_exec(
            FFMPEG, "-y", "-loglevel", "error", "-i", str(path), "-vf", vf, *CLIP_ENCODE, "-c:a", "copy", str(tmp),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, err = await asyncio.wait_for(p.communicate(), timeout=timeout)
        if p.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 10_000:
            print(f"[video] finishing skipped: {(err or b'').decode('utf-8', 'replace')[-200:]}", flush=True)
            tmp.unlink(missing_ok=True)
            return False
        os.replace(tmp, path)
        return True
    except (Exception, asyncio.CancelledError) as exc:
        tmp.unlink(missing_ok=True)
        if isinstance(exc, asyncio.CancelledError):
            raise
        return False


# Files the distilled pipeline needs from the int4 pack (the full repo also has dev/LoRA files we skip)
REQUIRED_PACK_FILES = (
    "transformer-distilled-1.1.safetensors",
    "connector.safetensors",
    "vae_decoder.safetensors",
    "vae_encoder.safetensors",
    "vocoder.safetensors",
    "audio_vae.safetensors",
    "spatial_upscaler_x2_v1_1.safetensors",
)


_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


def model_dir(model_id: str) -> Path:
    if not _MODEL_ID_RE.fullmatch(model_id or "") or ".." in model_id:
        raise ValueError("Invalid video model ID.")
    base = os.path.abspath(str(LTX_MODELS_DIR))
    full = os.path.normpath(os.path.join(base, model_id))
    if not full.startswith(base + os.sep):
        raise ValueError("Invalid video model ID.")
    return Path(full)


def _hf_cache_dir(repo: str) -> Path:
    hub = Path(os.environ.get("HF_HUB_CACHE") or (Path.home() / ".cache" / "huggingface" / "hub"))
    return hub / ("models--" + repo.replace("/", "--"))


def text_encoder_downloaded() -> bool:
    snaps = _hf_cache_dir(GEMMA_REPO) / "snapshots"
    return snaps.is_dir() and any(any(s.glob("*.safetensors")) for s in snaps.iterdir())


def pack_downloaded(model_id: str) -> bool:
    if not _MODEL_ID_RE.fullmatch(model_id or "") or ".." in model_id:
        return False
    base = os.path.abspath(str(LTX_MODELS_DIR))
    d_str = os.path.normpath(os.path.join(base, model_id))
    if not d_str.startswith(base + os.sep):
        return False
    for f in REQUIRED_PACK_FILES:
        fp = os.path.normpath(os.path.join(d_str, f))
        if not fp.startswith(base + os.sep):
            return False
        if not os.path.exists(fp) or os.stat(fp).st_size <= 0:
            return False
    return True


def installed() -> bool:
    return LTX_BIN.exists()


def ready(model_id: str) -> bool:
    return installed() and pack_downloaded(model_id) and text_encoder_downloaded() and Path(FFMPEG).exists()


def frames_for(duration_sec: float, frame_rate: int = FRAME_RATE) -> int:
    """LTX needs 8k+1 frames; 4 s at 24 fps -> 97."""
    k = max(2, round(duration_sec * frame_rate / 8))
    return 8 * k + 1


class VideoEngine:
    def __init__(self) -> None:
        self._proc: Optional[asyncio.subprocess.Process] = None

    @property
    def busy(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    def resident_info(self) -> Optional[Dict[str, Any]]:
        """For the HUD's resident-models list while a clip renders."""
        if not self.busy:
            return None
        mem = 0.0
        try:
            import psutil

            p = psutil.Process(self._proc.pid)
            mem = sum(c.memory_info().rss for c in [p, *p.children(recursive=True)]) / 1024**3
        except Exception:
            pass
        return {"name": "LTX-2.3 video (int4)", "runtime": "ltx-mlx · rendering", "memory_gb": round(mem, 2)}

    async def generate(
        self, prompt: str, duration_sec: int, resolution: str, model_id: str,
        frame_rate: int = FRAME_RATE, seed: int = -1, audio: bool = True, low_ram: bool = False,
        fast_compute: bool = True, sparse_attention: bool = True,
        on_preview: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
        source_video: Optional[Path] = None, output_path: Optional[Path] = None, make_poster: bool = True,
    ) -> Dict[str, Any]:
        """`on_preview(url, info)` is called after every denoising step with the newest draft (same URL each time;
        info: pass 1 or 2, step, steps, overall step and total).

        With `source_video`, the clip continues that video instead (`extend --distilled`: its last 25 frames and their
        audio are pinned at the start of the new window, so the motion and sound carry on seamlessly); the output is
        the source plus `duration_sec` of new footage, at the source's size. `output_path` writes somewhere other than
        the public video folder (movie shots); `make_poster=False` skips the thumbnail."""
        if not ready(model_id):
            missing = []
            if not installed():
                missing.append("the ltx-2-mlx engine")
            if not pack_downloaded(model_id):
                missing.append(f"the {model_id} video model")
            if not text_encoder_downloaded():
                missing.append("the Gemma 3 12B text encoder")
            if not Path(FFMPEG).exists():
                missing.append("ffmpeg")
            return {"ok": False, "error": "Video generation isn't ready: missing " + ", ".join(missing) + ". Download it in Models > Storage."}

        real = realism(prompt)
        loras = [] if source_video else adult_loras(prompt)
        negative = ", ".join(n for n in (REALISM_NEGATIVE if real else "",
                                         ADULTS_ONLY_NEGATIVE if loras else "") if n)
        if real and not _REAL_HINT_RE.search(prompt):
            prompt = prompt.rstrip() + REALISM_SUFFIX
        width, height = (int(x) for x in resolution.split("x"))
        GENERATED_VIDEO_DIR.mkdir(parents=True, exist_ok=True)
        stem = f"pixelbro_vid_{int(time.time() * 1000)}_{secrets.token_urlsafe(9).replace('-', 'x').replace('_', 'y')}"
        out_path = output_path or GENERATED_VIDEO_DIR / f"{stem}.mp4"
        preview_dir = PREVIEW_WORK_DIR / stem
        preview_path = GENERATED_VIDEO_DIR / f"{stem}_draft.webp"
        want_preview = on_preview is not None and LTX_PYTHON.exists() and PREVIEW_LAUNCHER.exists()
        if want_preview:
            preview_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(preview_dir.parent, 0o700)
        if source_video:
            mode_args = ["extend", "--video", str(source_video),
                         "--extend-frames", str(max(1, round(duration_sec * frame_rate / 8)))]
        else:
            mode_args = ["generate", "--frames", str(frames_for(duration_sec, frame_rate)), "--frame-rate", str(frame_rate),
                         "--width", str(width), "--height", str(height), *([] if audio else ["--no-audio"]),
                         *(["--nag", "--nag-video-only", "--negative-prompt", negative] if negative else []),
                         *loras]
        cmd = [
            *([str(LTX_PYTHON), str(PREVIEW_LAUNCHER)] if want_preview else [str(LTX_BIN)]), mode_args[0],
            "--model", str(model_dir(model_id)),
            "--gemma", GEMMA_REPO,
            "--distilled",
            "--prompt", prompt,
            *mode_args[1:],
            "--output", str(out_path),
            "--seed", str(seed if seed >= 0 else -1),
            *(["--low-ram"] if low_ram else []),
            *(["--stepwise-image-output-dir", str(preview_dir), "--stepwise-interval", "1",
               "--stepwise-frames", str(PREVIEW_LATENT_FRAMES)] if want_preview else []),
        ]
        env = {
            **os.environ,
            "HF_HUB_OFFLINE": "1",  # never download during a run
            **(FAST_COMPUTE_ENV if fast_compute else {}),
            **(SPARSE_STAGE2_ENV if sparse_attention else {}),
            **({"LTX2_LORA_MODE": "unfused"} if loras else {}),
            "PATH": f"{Path(FFMPEG).parent}:{os.environ.get('PATH', '')}",
        }
        started = time.time()
        tail: list = []
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *cmd, cwd=str(LTX_DIR), env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )

            async def read_output() -> None:
                assert self._proc and self._proc.stdout
                async for raw in self._proc.stdout:
                    line = raw.decode("utf-8", "replace").strip()
                    if line:
                        tail.append(line[-300:])
                        del tail[:-40]

            async def watch_drafts() -> None:
                """Publishes each step's draft as the engine writes it (atomically, so a file seen is complete)."""
                steps_per_pass: Dict[int, int] = {1: 8, 2: 3}
                while self._proc and self._proc.returncode is None:
                    await asyncio.sleep(0.5)
                    drafts = sorted(preview_dir.glob("*.webp"))  # names sort by pass, then step
                    if not drafts:
                        continue
                    newest = drafts[-1]
                    m = _DRAFT_NAME_RE.search(newest.name)
                    try:
                        os.replace(newest, preview_path)
                        os.chmod(preview_path, 0o644)
                        for old in drafts[:-1]:
                            old.unlink(missing_ok=True)
                        info: Dict[str, Any] = {}
                        if m:
                            stage, step, steps = int(m.group(1)), int(m.group(2)), int(m.group(3))
                            steps_per_pass[stage] = steps
                            info = {"pass": stage, "step": step, "steps": steps,
                                    "overall": step + (steps_per_pass[1] if stage == 2 else 0),
                                    "total": steps_per_pass[1] + steps_per_pass[2]}
                        res = on_preview(f"/static/generated_video/{preview_path.name}", info)
                        if hasattr(res, "__await__"):
                            await res
                    except Exception:
                        pass

            jobs = [read_output(), self._proc.wait()] + ([watch_drafts()] if want_preview else [])
            await asyncio.wait_for(asyncio.gather(*jobs), timeout=RUN_TIMEOUT_SEC)
        except asyncio.TimeoutError:
            if self._proc and self._proc.returncode is None:
                self._proc.kill()
            out_path.unlink(missing_ok=True)
            return {"ok": False, "error": f"Video generation took over {RUN_TIMEOUT_SEC // 60} minutes and was stopped."}
        except asyncio.CancelledError:
            if self._proc and self._proc.returncode is None:
                self._proc.kill()  # cancelled by its owner
            out_path.unlink(missing_ok=True)
            raise
        finally:
            rc = self._proc.returncode if self._proc else None
            self._proc = None
            # The draft is only for watching the render: the finished clip (or the error) replaces it
            shutil.rmtree(preview_dir, ignore_errors=True)
            preview_path.unlink(missing_ok=True)

        if rc != 0 or not out_path.exists() or out_path.stat().st_size == 0:
            out_path.unlink(missing_ok=True)
            reason = next((l for l in reversed(tail) if "error" in l.lower() or "Error" in l), tail[-1] if tail else "")
            try:  # the engine's last output, for diagnosing (the chat only gets one line)
                log = PROJECT_ROOT / "logs" / "video_last_error.log"
                log.write_text(f"exit {rc} at {time.ctime()}\n" + " ".join(cmd[:3]) + "\n" + "\n".join(tail) + "\n")
            except Exception:
                pass
            return {"ok": False, "error": f"ltx-2-mlx failed (exit {rc}). {reason}".strip()}

        if output_path is None and source_video is None:  # a single clip (movie shots are finished when stitched)
            await finish_clip(out_path, real)
        poster = GENERATED_VIDEO_DIR / f"{stem}.jpg"
        if make_poster:
            await self._make_poster(out_path, poster, at_sec=max(0.5, duration_sec / 2))
        return {
            "ok": True,
            "filename": out_path.name,
            "video_url": f"/static/generated_video/{out_path.name}",
            "poster_url": f"/static/generated_video/{poster.name}" if make_poster and poster.exists() else "",
            "path": str(out_path),
            "elapsed_sec": round(time.time() - started, 1),
            "width": width,
            "height": height,
        }

    def cancel(self) -> None:
        """Stops the clip being rendered (a movie stopped by its owner); generate() then returns an error."""
        if self.busy:
            try:
                self._proc.kill()
            except ProcessLookupError:
                pass

    @staticmethod
    async def _make_poster(video: Path, poster: Path, at_sec: float = 1.0) -> None:
        """A mid-clip frame as a JPEG (the subject is usually in shot by then), so iPhones show a thumbnail before play."""
        try:
            p = await asyncio.create_subprocess_exec(
                FFMPEG, "-y", "-loglevel", "error", "-ss", f"{at_sec:.2f}", "-i", str(video), "-frames:v", "1", "-q:v", "4", str(poster),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(p.wait(), timeout=60)
        except Exception:
            pass


video_engine = VideoEngine()
