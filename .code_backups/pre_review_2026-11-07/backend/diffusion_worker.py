"""
Isolated Diffusion Specialist Worker for Apple M1 Pro (Unified Memory).
Runs as a separate subprocess so that once image generation finishes,
100% of PyTorch MPS / Unified Memory allocations are freed back to macOS
before the Main Model is reloaded.
"""

import argparse
import gc
import hashlib
import json
import os
import random
import sys
import time
from pathlib import Path
from typing import Dict, Any

from PIL import Image, ImageDraw, ImageFilter


def render_cyber_synth_image(
    prompt: str,
    negative_prompt: str,
    output_path: Path,
    width: int = 768,
    height: int = 768,
) -> Dict[str, Any]:
    """
    Built-in procedural visual synthesizer (Pillow raster engine).
    Used only when 'pixelbro-blueprint-synth' is explicitly selected as a zero-download fallback.
    """
    t0 = time.time()
    seed = int(hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:8], 16)
    rng = random.Random(seed)
    p_lower = prompt.lower()

    if any(w in p_lower for w in ["ocean", "water", "ice", "cyberpunk", "neon", "blue", "rain"]):
        bg_top, bg_bot = (6, 12, 28), (14, 34, 64)
        primary, secondary, accent = (0, 210, 255), (255, 30, 90), (140, 240, 255)
    elif any(w in p_lower for w in ["forest", "nature", "emerald", "green", "moss", "jungle"]):
        bg_top, bg_bot = (5, 18, 12), (12, 42, 26)
        primary, secondary, accent = (20, 240, 140), (255, 190, 40), (180, 255, 210)
    elif any(w in p_lower for w in ["sunset", "gold", "desert", "mars", "fire", "warm", "twilight"]):
        bg_top, bg_bot = (24, 8, 12), (68, 22, 10)
        primary, secondary, accent = (255, 120, 30), (255, 40, 60), (255, 220, 120)
    else:
        bg_top, bg_bot = (8, 5, 8), (28, 6, 12)
        primary, secondary, accent = (255, 30, 56), (255, 140, 24), (255, 210, 215)

    base = Image.new("RGBA", (width, height), (*bg_top, 255))
    draw = ImageDraw.Draw(base)

    for y in range(height):
        t = y / max(1, height - 1)
        r = int(bg_top[0] * (1 - t) + bg_bot[0] * t)
        g = int(bg_top[1] * (1 - t) + bg_bot[1] * t)
        b = int(bg_top[2] * (1 - t) + bg_bot[2] * t)
        draw.line([(0, y), (width, y)], fill=(r, g, b, 255))

    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)

    horizon_y = int(height * 0.56)
    cx, cy = width // 2, int(height * 0.44)
    orb_radius = int(min(width, height) * 0.21)

    for r_step in range(orb_radius, 0, -4):
        alpha = int(160 * (1 - (r_step / orb_radius) ** 1.6))
        gdraw.ellipse([cx - r_step, cy - r_step, cx + r_step, cy + r_step], fill=(*primary, alpha))

    for i in range(-14, 15):
        gdraw.line([(cx + i * 18, horizon_y), (cx + i * 95, height)], fill=(*primary, 95), width=1)

    for j in range(1, 14):
        y_pos = horizon_y + int(((j / 13.0) ** 1.9) * (height - horizon_y))
        gdraw.line([(0, y_pos), (width, y_pos)], fill=(*primary, 110), width=1)

    blurred = glow.filter(ImageFilter.GaussianBlur(radius=6))
    base = Image.alpha_composite(base, blurred)
    base = Image.alpha_composite(base, glow)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    base.convert("RGB").save(str(output_path), format="PNG")
    return {
        "ok": True,
        "engine": "builtin_synth",
        "elapsed_sec": round(time.time() - t0, 2),
        "output_path": str(output_path),
    }


def run_mps_diffusers(
    model_id: str,
    prompt: str,
    negative_prompt: str,
    output_path: Path,
    steps: int = 4,
    guidance_scale: float = 0.0,
    width: int = 512,
    height: int = 512,
    probe_only: bool = False,
    seed: int = -1,
    preview_path: Path = None,
) -> Dict[str, Any]:
    """
    Loads a HuggingFace Diffusers pipeline onto Apple Silicon Metal (MPS),
    generates a photorealistic/artistic image, and immediately frees MPS Unified Memory on exit.
    Includes `upcast_vae()` / float32 VAE decoding to prevent fp16 NaN artifacts on Apple Silicon.
    """
    t0 = time.time()
    os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] = "1"

    try:
        import torch
    except ImportError as exc:
        return {
            "ok": False,
            "error_type": "MissingDependencyError",
            "error": f"PyTorch (`torch`) is not installed in the PixelBro environment ({exc}).",
        }

    try:
        from diffusers import AutoPipelineForText2Image
    except ImportError as exc:
        return {
            "ok": False,
            "error_type": "MissingDependencyError",
            "error": f"HuggingFace `diffusers` is not installed ({exc}).",
        }

    device = "mps" if torch.backends.mps.is_available() else "cpu"
    # On Apple Silicon M1 Pro (32GB Unified Memory), SDXL overflows FP16 (max 65504) to NaN (black image)
    # on Metal MPS. Loading the compact fp16 safetensors from disk into float32 tensors on MPS
    # eliminates NaN black images completely while easily fitting in 32GB Unified Memory!
    dtype = torch.float32 if "sdxl" in model_id.lower() else (torch.float16 if device == "mps" else torch.float32)

    if probe_only:
        from huggingface_hub import model_info
        try:
            info = model_info(model_id)
            return {
                "ok": True,
                "engine": "diffusion_mps",
                "device": device,
                "model_id": info.id,
                "elapsed_sec": round(time.time() - t0, 2),
            }
        except Exception as exc:
            return {
                "ok": False,
                "error_type": "DiffusionModelLoadError",
                "error": f"Failed to verify Diffusion model '{model_id}' on HuggingFace Hub: {exc}",
            }

    try:
        # Load cached fp16 safetensor files from disk and cast to target dtype for Metal stability
        try:
            pipe = AutoPipelineForText2Image.from_pretrained(
                model_id,
                torch_dtype=dtype,
                variant="fp16",
            )
        except Exception:
            pipe = AutoPipelineForText2Image.from_pretrained(
                model_id,
                torch_dtype=dtype,
            )

        pipe = pipe.to(device)

        # Critical Apple Silicon MPS fix: SDXL VAE overflows in fp16 on Metal unless upcast to float32
        if hasattr(pipe, "upcast_vae"):
            try:
                pipe.upcast_vae()
            except Exception:
                pass
        elif hasattr(pipe, "vae") and pipe.vae is not None:
            try:
                pipe.vae.to(dtype=torch.float32)
            except Exception:
                pass

        # Enable attention slicing to keep peak M1 Pro Unified Memory low
        if hasattr(pipe, "enable_attention_slicing"):
            pipe.enable_attention_slicing()

        # Adjust steps & guidance automatically if model is sdxl-turbo vs standard SD
        if "turbo" in model_id.lower():
            steps = max(2, min(steps, 6))
            guidance_scale = 0.0
            width = min(width, 512)
            height = min(height, 512)
        elif steps < 10 and "flux" not in model_id.lower():
            steps = 20
            if guidance_scale == 0.0:
                guidance_scale = 7.5

        kwargs: Dict[str, Any] = {
            "prompt": prompt,
            "num_inference_steps": steps,
            "guidance_scale": guidance_scale,
            "width": width,
            "height": height,
        }
        if negative_prompt and guidance_scale > 1.0:
            kwargs["negative_prompt"] = negative_prompt
        if seed is not None and seed >= 0:
            # A fixed seed makes the same prompt + settings reproduce the same image
            kwargs["generator"] = torch.Generator(device="cpu").manual_seed(int(seed))

        if preview_path is not None:
            _attach_step_previews(pipe, kwargs, preview_path, steps)

        with torch.inference_mode():
            image = pipe(**kwargs).images[0]

        output_path.parent.mkdir(parents=True, exist_ok=True)
        image.save(str(output_path))

        # Explicitly release pipeline from Apple Unified Memory before process exits
        del pipe
        gc.collect()
        if device == "mps" and hasattr(torch, "mps"):
            torch.mps.empty_cache()

        return {
            "ok": True,
            "engine": "diffusion_mps",
            "device": device,
            "elapsed_sec": round(time.time() - t0, 2),
            "output_path": str(output_path),
        }
    except Exception as exc:
        return {
            "ok": False,
            "error_type": type(exc).__name__,
            "error": f"Diffusion model '{model_id}' failed during MPS execution: {exc}",
        }


def _attach_step_previews(pipe: Any, kwargs: Dict[str, Any], preview_path: Path, steps: int) -> None:
    """
    Live draft: after each denoising step, decode the scheduler's current estimate of the finished image (its
    `pred_original_sample`, not the noisy latent, so step 1 already shows the composition) and write it as a JPEG,
    then print a `PIXELBRO_PREVIEW step steps` line the server watches for. Long schedules preview about 8 times.
    A preview failure only turns previews off; the image itself is unaffected.
    """
    import torch

    captured: Dict[str, Any] = {}
    original_step = pipe.scheduler.step

    def step_and_capture(*args: Any, **kw: Any) -> Any:
        out = original_step(*args, **kw)
        x0 = out[1] if isinstance(out, tuple) and len(out) > 1 else getattr(out, "pred_original_sample", None)
        captured["x0"] = x0
        return out

    pipe.scheduler.step = step_and_capture
    every = max(1, -(-steps // 8))
    state = {"on": True}

    def on_step_end(p: Any, i: int, t: Any, cb_kwargs: Dict[str, Any]) -> Dict[str, Any]:
        n = i + 1
        if not state["on"] or (n % every and n != steps):
            return cb_kwargs
        try:
            latents = captured.get("x0")
            if latents is None:
                latents = cb_kwargs["latents"]
            vae = p.vae
            decoded = vae.decode(latents.to(vae.dtype) / vae.config.scaling_factor, return_dict=False)[0]
            img = p.image_processor.postprocess(decoded.float(), output_type="pil")[0]
            tmp = preview_path.with_name(preview_path.name + ".tmp")
            img.save(tmp, format="JPEG", quality=82)
            os.replace(tmp, preview_path)
            print(f"PIXELBRO_PREVIEW {n} {steps}", flush=True)
        except Exception as exc:
            state["on"] = False
            print(f"preview disabled: {exc}", file=sys.stderr, flush=True)
        return cb_kwargs

    kwargs["callback_on_step_end"] = on_step_end
    kwargs["callback_on_step_end_tensor_inputs"] = ["latents"]


def main() -> None:
    parser = argparse.ArgumentParser(description="PixelBro Isolated Diffusion Worker")
    parser.add_argument("--provider", required=True, choices=["builtin_synth", "diffusion_mps"])
    parser.add_argument("--model-id", required=True)
    parser.add_argument("--prompt", default="Futuristic microchip architecture")
    parser.add_argument("--negative-prompt", default="")
    parser.add_argument("--output", default="")
    parser.add_argument("--steps", type=int, default=4)
    parser.add_argument("--guidance", type=float, default=0.0)
    parser.add_argument("--width", type=int, default=512)
    parser.add_argument("--height", type=int, default=512)
    parser.add_argument("--seed", type=int, default=-1)
    parser.add_argument("--probe-only", action="store_true")
    parser.add_argument("--preview-path", default="", help="Write a draft JPEG here after each denoising step")
    args = parser.parse_args()

    if args.provider == "builtin_synth":
        if args.probe_only:
            res = {
                "ok": True,
                "engine": "builtin_synth",
                "device": "M1 Pro Raster/Vector Synth",
                "model_id": args.model_id,
                "elapsed_sec": 0.01,
            }
        else:
            res = render_cyber_synth_image(
                prompt=args.prompt,
                negative_prompt=args.negative_prompt,
                output_path=Path(args.output),
                width=args.width,
                height=args.height,
            )
    else:
        res = run_mps_diffusers(
            model_id=args.model_id,
            prompt=args.prompt,
            negative_prompt=args.negative_prompt,
            output_path=Path(args.output) if args.output else Path("/tmp/pixelbro_probe.png"),
            steps=args.steps,
            guidance_scale=args.guidance,
            width=args.width,
            height=args.height,
            probe_only=args.probe_only,
            seed=args.seed,
            preview_path=Path(args.preview_path) if args.preview_path else None,
        )

    print(json.dumps(res))


if __name__ == "__main__":
    main()
