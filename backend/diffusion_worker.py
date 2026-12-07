"""
Isolated Diffusion Specialist Worker for Apple M1 Pro (Unified Memory).
Runs as a separate subprocess so that once image generation finishes,
100% of PyTorch MPS / Unified Memory allocations are freed back to macOS
before the Main Model is reloaded.
"""

import argparse
import math
import re
import gc
import json
import os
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
    p_lower = prompt.lower()

    if any(w in p_lower for w in ["ocean", "water", "ice", "cyberpunk", "neon", "blue", "rain"]):
        bg_top, bg_bot, primary = (6, 12, 28), (14, 34, 64), (0, 210, 255)
    elif any(w in p_lower for w in ["forest", "nature", "emerald", "green", "moss", "jungle"]):
        bg_top, bg_bot, primary = (5, 18, 12), (12, 42, 26), (20, 240, 140)
    elif any(w in p_lower for w in ["sunset", "gold", "desert", "mars", "fire", "warm", "twilight"]):
        bg_top, bg_bot, primary = (24, 8, 12), (68, 22, 10), (255, 120, 30)
    else:
        bg_top, bg_bot, primary = (8, 5, 8), (28, 6, 12), (255, 30, 56)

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
    refine_size: int = 0,
    init_image: str = "",
    strength: float = 0.55,
    edit_mode: str = "edit",
    region: Any = None,
    free_layout: bool = False,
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
    # New SDXL pictures run in half precision on Metal (2026-11-27: about twice as fast, half the memory), with the
    # one part that overflows in fp16, the VAE decode, done in fp32 (_decode_fp32). A black or NaN result is redrawn
    # in fp32 automatically. Edits keep fp32 (their img2img/ControlNet pipelines decode internally).
    # PIXELBRO_SDXL_FP32=1 goes back to fp32 for everything.
    fast16 = (device == "mps" and _is_sdxl(model_id) and not init_image
              and os.environ.get("PIXELBRO_SDXL_FP32", "") != "1")
    if fast16:
        dtype = torch.float16
    else:
        dtype = torch.float32 if _is_sdxl(model_id) else (torch.float16 if device == "mps" else torch.float32)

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
        extra: Dict[str, Any] = {}
        fused = _dmd_fused_dir(model_id) if _is_dmd(model_id) else None
        if fused is not None and (fused / "config.json").is_file():
            # DMD2 already fused into a saved UNet: load that instead of fusing again (fusing at load needs ~2x the
            # UNet's memory, which pushed a 32 GB Mac deep into swap: 150-225 s instead of ~60 s per picture)
            from diffusers import UNet2DConditionModel

            extra["unet"] = UNet2DConditionModel.from_pretrained(str(fused), torch_dtype=dtype)
        try:
            pipe = AutoPipelineForText2Image.from_pretrained(
                model_id,
                torch_dtype=dtype,
                variant="fp16",
                **extra,
            )
        except Exception:
            pipe = AutoPipelineForText2Image.from_pretrained(
                model_id,
                torch_dtype=dtype,
                **extra,
            )
        if extra.get("unet") is not None:
            pipe._pixelbro_dmd = True
        elif fused is not None:
            _apply_dmd(pipe)  # first run: fuse on the CPU, save the fused UNet for next time
            try:
                import torch as _t

                fused.parent.mkdir(parents=True, exist_ok=True)
                tmp = fused.with_name(fused.name + ".tmp")
                pipe.unet.to(_t.float16).save_pretrained(str(tmp), safe_serialization=True)
                pipe.unet.to(dtype)
                if fused.exists():
                    import shutil

                    shutil.rmtree(fused)
                tmp.rename(fused)
            except Exception as exc:
                print(f"PIXELBRO_WARN could not save the fused DMD2 UNet: {exc}", flush=True)

        pipe = pipe.to(device)

        # SDXL's VAE overflows in fp16 on Metal: it always runs in float32
        if fast16 and getattr(pipe, "vae", None) is not None:
            pipe.vae.to(dtype=torch.float32)
        elif hasattr(pipe, "upcast_vae"):
            try:
                pipe.upcast_vae()
            except Exception:
                pass
        elif hasattr(pipe, "vae") and pipe.vae is not None:
            try:
                pipe.vae.to(dtype=torch.float32)
            except Exception:
                pass

        # Attention slicing keeps peak memory low for fp32; in fp16 there's room enough and it only slows steps down
        if not fast16 and hasattr(pipe, "enable_attention_slicing"):
            pipe.enable_attention_slicing()

        # Adjust steps & guidance automatically if model is sdxl-turbo vs standard SD
        if _is_dmd(model_id):
            _apply_dmd(pipe)
            steps = max(6, min(steps if steps >= 6 else DMD_STEPS, 10))
            guidance_scale = DMD_CFG
        elif _is_lightning(model_id):
            _lightning_scheduler(pipe)
            steps = max(4, min(steps if steps >= 4 else 6, 8))
            guidance_scale = LIGHTNING_CFG
        elif "turbo" in model_id.lower():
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

        if init_image:
            image = _edit_image(torch, pipe, model_id, kwargs, init_image, strength, edit_mode, preview_path,
                                region=region, free_layout=free_layout)
            if edit_mode == "add":
                refine_size = 0  # the photo itself is untouched outside the new thing
            if edit_mode == "colorize":
                refine_size = 0  # it already has the original's full-resolution line art
        else:
            image = _text_to_image(torch, pipe, model_id, kwargs, preview_path, steps, fast16, negative_prompt)

        if refine_size and refine_size > max(image.size):
            # Hi-res pass: upscale the finished picture and let the same model redraw it lightly at the larger size.
            # Composition stays; edges, textures and small details are re-rendered instead of just stretched.
            from diffusers import AutoPipelineForImage2Image
            from PIL import Image as PILImage

            scale = refine_size / max(image.size)
            big = image.resize((int(image.width * scale) // 8 * 8, int(image.height * scale) // 8 * 8), PILImage.LANCZOS)
            i2i = AutoPipelineForImage2Image.from_pipe(pipe)
            if hasattr(i2i, "enable_vae_tiling"):
                i2i.enable_vae_tiling()  # decode the large image in tiles: lower peak memory
            rk: Dict[str, Any] = {"prompt": prompt, "image": big}
            if "turbo" in model_id.lower():
                rk.update(num_inference_steps=4, strength=0.5, guidance_scale=0.0)  # 2 effective steps
            elif _is_dmd(model_id):
                rk.update(num_inference_steps=8, strength=0.35, guidance_scale=DMD_CFG)  # ~3 effective steps
            elif _is_lightning(model_id):
                rk.update(num_inference_steps=8, strength=0.35, guidance_scale=LIGHTNING_CFG)  # ~3 effective steps
            else:
                rk.update(num_inference_steps=max(steps, 20), strength=0.35, guidance_scale=guidance_scale)
                if negative_prompt and guidance_scale > 1.0:
                    rk["negative_prompt"] = negative_prompt
            if seed is not None and seed >= 0:
                rk["generator"] = torch.Generator(device="cpu").manual_seed(int(seed))
            print("PIXELBRO_REFINE", flush=True)
            with torch.inference_mode():
                image = i2i(**rk).images[0]
            del i2i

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


def _text_to_image(torch: Any, pipe: Any, model_id: str, kwargs: Dict[str, Any], preview_path: Any, steps: int,
                   fast16: bool, negative_prompt: str) -> Any:
    """A new picture. SDXL: prompts longer than the text encoders' 77 tokens are encoded in chunks (nothing after
    token 75 is silently dropped), live drafts come from a quick latent-to-colour estimate instead of a full VAE
    decode per step, and in fp16 the final decode runs in fp32 with an automatic fp32 redraw if it comes out black."""
    sdxl = _is_sdxl(model_id) and hasattr(pipe, "tokenizer_2")
    call = dict(kwargs)
    if sdxl:
        embeds = _sdxl_long_embeds(torch, pipe, call.get("prompt", ""), call.get("negative_prompt", "") or "",
                                   float(call.get("guidance_scale") or 0) > 1.0)
        if embeds:
            call.pop("prompt", None)
            call.pop("negative_prompt", None)
            call.update(embeds)
    if preview_path is not None:
        if sdxl:
            _attach_fast_previews(pipe, call, preview_path, steps)
        else:
            _attach_step_previews(pipe, call, preview_path, steps)
    if not fast16:
        with torch.inference_mode():
            return pipe(**call).images[0]
    with torch.inference_mode():
        latents = pipe(**call, output_type="latent").images
        decoded = _decode_fp32(torch, pipe, latents)
    image = None if torch.isnan(decoded).any() else pipe.image_processor.postprocess(decoded, output_type="pil")[0]
    if image is not None:
        import numpy as np

        if float(np.asarray(image.convert("L")).mean()) >= 3.0:
            return image
    # fp16 overflowed somewhere: redraw this one in fp32 (same seed, same prompt)
    print("PIXELBRO_WARN fp16 picture came out black; redrawing it in fp32", flush=True)
    pipe.to(dtype=torch.float32)
    retry = dict(kwargs)
    if sdxl:
        embeds = _sdxl_long_embeds(torch, pipe, retry.get("prompt", ""), retry.get("negative_prompt", "") or "",
                                   float(retry.get("guidance_scale") or 0) > 1.0)
        if embeds:
            retry.pop("prompt", None)
            retry.pop("negative_prompt", None)
            retry.update(embeds)
    if "generator" in kwargs:
        retry["generator"] = torch.Generator(device="cpu").manual_seed(int(kwargs["generator"].initial_seed()))
    if preview_path is not None:
        _attach_fast_previews(pipe, retry, preview_path, steps)
    with torch.inference_mode():
        return pipe(**retry).images[0]


def _decode_fp32(torch: Any, pipe: Any, latents: Any) -> Any:
    """Latents -> image tensor with the VAE in float32 (the pipeline's own decode would turn the VAE back to fp16 on
    Metal when the latents are fp16, which is exactly what makes SDXL pictures black)."""
    vae = pipe.vae
    if vae.dtype != torch.float32:
        vae.to(dtype=torch.float32)
    lat = latents.to(device=vae.device, dtype=torch.float32)
    cfg = vae.config
    mean, std = getattr(cfg, "latents_mean", None), getattr(cfg, "latents_std", None)
    if mean is not None and std is not None:
        mean_t = torch.tensor(mean).view(1, -1, 1, 1).to(lat)
        std_t = torch.tensor(std).view(1, -1, 1, 1).to(lat)
        lat = lat * std_t / cfg.scaling_factor + mean_t
    else:
        lat = lat / cfg.scaling_factor
    return vae.decode(lat, return_dict=False)[0]


CHUNK_TOKENS = 75  # CLIP reads 77: start + 75 + end
MAX_CHUNKS = 4     # up to ~300 tokens


def _chunk_bounds(ids: Any, comma_id: Any) -> Any:
    """Where to cut a long token list into <=75-token chunks, preferring a comma near the end of each chunk so a
    phrase isn't split across two chunks."""
    bounds, start = [], 0
    while start < len(ids) and len(bounds) < MAX_CHUNKS:
        end = min(start + CHUNK_TOKENS, len(ids))
        if end < len(ids) and comma_id is not None:
            for k in range(end - 1, max(start + CHUNK_TOKENS - 20, start), -1):
                if ids[k] == comma_id:
                    end = k + 1
                    break
        bounds.append((start, end))
        start = end
    return bounds or [(0, 0)]


def _sdxl_long_embeds(torch: Any, pipe: Any, prompt: str, negative: str, cfg: bool) -> Any:
    """Prompt embeddings for SDXL prompts over 75 tokens (None when everything fits: then the pipeline encodes as
    usual). Each chunk gets its own start/end tokens and both text encoders' penultimate layers, joined along the
    sequence; the pooled embedding comes from the first chunk, as in common SD front-ends."""
    tok1, tok2 = getattr(pipe, "tokenizer", None), getattr(pipe, "tokenizer_2", None)
    enc1, enc2 = getattr(pipe, "text_encoder", None), getattr(pipe, "text_encoder_2", None)
    if not (tok1 and tok2 and enc1 is not None and enc2 is not None):
        return None

    def ids_of(tok: Any, text: str) -> Any:
        return tok(text or "", add_special_tokens=False, truncation=False).input_ids

    p1 = ids_of(tok1, prompt)
    n1 = ids_of(tok1, negative) if (cfg and negative) else []
    if max(len(p1), len(n1)) <= CHUNK_TOKENS:
        return None
    comma = tok1.convert_tokens_to_ids(",</w>")
    comma = comma if isinstance(comma, int) and comma != tok1.unk_token_id else None

    def rows(tok: Any, text: str, n_chunks: int) -> Any:
        ids = ids_of(tok, text)
        same = ids == ids_of(tok1, text)
        bounds = _chunk_bounds(ids, comma if same else None)
        pad = tok.pad_token_id if tok.pad_token_id is not None else tok.eos_token_id
        out = []
        for i in range(n_chunks):
            a, b = bounds[i] if i < len(bounds) else (0, 0)
            part = ids[a:b] if i < len(bounds) else []
            row = [tok.bos_token_id] + part[:CHUNK_TOKENS] + [tok.eos_token_id]
            out.append(row + [pad] * (CHUNK_TOKENS + 2 - len(row)))
        return out

    def encode(text: str, n_chunks: int) -> Any:
        device = getattr(pipe, "_execution_device", None) or pipe.unet.device
        hidden, pooled = [], None
        for a, b in zip(rows(tok1, text, n_chunks), rows(tok2, text, n_chunks)):
            o1 = enc1(torch.tensor([a], device=device), output_hidden_states=True)
            o2 = enc2(torch.tensor([b], device=device), output_hidden_states=True)
            if pooled is None:
                pooled = o2[0]
            hidden.append(torch.cat([o1.hidden_states[-2], o2.hidden_states[-2]], dim=-1))
        return torch.cat(hidden, dim=1), pooled

    n_chunks = max(len(_chunk_bounds(p1, comma)), len(_chunk_bounds(n1, comma)) if n1 else 1)
    dt = pipe.unet.dtype
    with torch.no_grad():
        pe, pp = encode(prompt, n_chunks)
        out = {"prompt_embeds": pe.to(dt), "pooled_prompt_embeds": pp.to(dt)}
        if cfg:
            if negative:
                ne, npool = encode(negative, n_chunks)
            else:  # SDXL uses zeros for an empty negative prompt
                ne, npool = torch.zeros_like(pe), torch.zeros_like(pp)
            out.update(negative_prompt_embeds=ne.to(dt), negative_pooled_prompt_embeds=npool.to(dt))
    print(f"PIXELBRO_INFO long prompt: {len(p1)} tokens in {n_chunks} chunks", flush=True)
    return out


# Latent -> RGB estimate for SDXL's VAE space (the factors ComfyUI's quick previews use): a live draft costs almost
# nothing instead of a full VAE decode after every step (8 decodes at 1024 px used to add ~30 s to a picture)
_SDXL_RGB = [[0.3651, 0.4232, 0.4341], [-0.2533, -0.0042, 0.1068], [0.1076, 0.1111, -0.0362], [-0.3165, -0.2492, -0.2188]]
_SDXL_RGB_BIAS = [0.1084, -0.0175, -0.0011]


def _attach_fast_previews(pipe: Any, kwargs: Dict[str, Any], preview_path: Path, steps: int) -> None:
    captured: Dict[str, Any] = {}
    original_step = pipe.scheduler.step
    if getattr(original_step, "_pixelbro_wrapped", False):
        original_step = original_step._pixelbro_original

    def step_and_capture(*args: Any, **kw: Any) -> Any:
        out = original_step(*args, **kw)
        x0 = out[1] if isinstance(out, tuple) and len(out) > 1 else getattr(out, "pred_original_sample", None)
        if x0 is None:
            x0 = getattr(out, "denoised", None)
        captured["x0"] = x0
        return out

    step_and_capture._pixelbro_wrapped = True  # type: ignore[attr-defined]
    step_and_capture._pixelbro_original = original_step  # type: ignore[attr-defined]
    pipe.scheduler.step = step_and_capture
    state = {"on": True}

    def on_step_end(p: Any, i: int, t: Any, cb_kwargs: Dict[str, Any]) -> Dict[str, Any]:
        n = i + 1
        if not state["on"]:
            return cb_kwargs
        try:
            import torch

            latents = captured.get("x0")
            if latents is None:
                latents = cb_kwargs["latents"]
            x = latents[0].detach().float().permute(1, 2, 0).cpu()
            rgb = x @ torch.tensor(_SDXL_RGB) + torch.tensor(_SDXL_RGB_BIAS)
            arr = ((rgb + 1.0) / 2.0).clamp(0, 1).mul(255).byte().numpy()
            img = Image.fromarray(arr).resize((arr.shape[1] * 4, arr.shape[0] * 4), Image.BILINEAR)
            tmp = preview_path.with_name(preview_path.name + ".tmp")
            img.save(tmp, format="JPEG", quality=80)
            os.replace(tmp, preview_path)
            print(f"PIXELBRO_PREVIEW {n} {steps}", flush=True)
        except Exception as exc:
            state["on"] = False
            print(f"preview disabled: {exc}", file=sys.stderr, flush=True)
        return cb_kwargs

    kwargs["callback_on_step_end"] = on_step_end
    kwargs["callback_on_step_end_tensor_inputs"] = ["latents"]


EDIT_MAX_SOURCE = 2048  # colorized results keep the original's size up to this long edge
# xinsir ControlNet Union (promax) for SDXL, as a diffusers folder (config + weights). With it, edits follow the
# original's lines, so colours land in the right shapes. Optional: without it, edits are plain img2img.
CONTROLNET_DIR = Path(__file__).resolve().parent.parent / "models" / "controlnet-union-sdxl-promax"
CONTROL_LINEART = 3  # its "canny / lineart / anime lineart / mlsd" mode


def _controlnet_ready(model_id: str) -> bool:
    return _is_sdxl(model_id) and (CONTROLNET_DIR / "config.json").is_file() and \
        (CONTROLNET_DIR / "diffusion_pytorch_model.safetensors").exists()


def _line_map(src: Any, size: Any, colorize: bool) -> Any:
    """White lines on black, the form the ControlNet's line-art mode expects. A drawing's own ink is used as is;
    a photo gets its edges traced."""
    from PIL import ImageFilter, ImageOps

    grey = ImageOps.autocontrast(src.convert("L"), cutoff=1).resize(size)
    if colorize:
        return ImageOps.invert(grey).point(lambda v: 0 if v < 40 else min(255, int(v * 1.3))).convert("RGB")
    edges = grey.filter(ImageFilter.GaussianBlur(1.2)).filter(ImageFilter.FIND_EDGES)
    return ImageOps.autocontrast(edges, cutoff=2).point(lambda v: 0 if v < 50 else 255).convert("RGB")


def _add_into(torch: Any, pipe: Any, model_id: str, kwargs: Dict[str, Any], src: Any, region: Any,
              preview_path: Any) -> Any:
    """Puts something new into the picture (inpainting): only the planned region is painted, at full detail (the
    area around it is cut out and enlarged first), then blended back into the untouched original."""
    from diffusers import AutoPipelineForInpainting
    from PIL import Image, ImageDraw

    W, H = src.size
    x0, y0, x1, y1 = (float(v) for v in region)
    # Room around the planned spot: the model fills its whole area and would otherwise cut the subject off at the
    # edges. The blend afterwards keeps only what it actually added.
    gx, gy = (x1 - x0) * 0.18, (y1 - y0) * 0.12
    x0, y0, x1, y1 = max(0.0, x0 - gx), max(0.0, y0 - gy), min(1.0, x1 + gx), min(1.0, y1 + gy)
    bx0, by0, bx1, by1 = x0 * W, y0 * H, x1 * W, y1 * H
    # Context around the region, so the new thing matches its surroundings
    pad_x, pad_y = (bx1 - bx0) * 0.35, (by1 - by0) * 0.35
    cx0, cy0 = max(0, int(bx0 - pad_x)), max(0, int(by0 - pad_y))
    cx1, cy1 = min(W, int(bx1 + pad_x)), min(H, int(by1 + pad_y))
    crop = src.crop((cx0, cy0, cx1, cy1))
    turbo = "turbo" in model_id.lower()
    scale = (768 if turbo else 1024) / max(crop.size)
    w, h = max(256, round(crop.width * scale / 64) * 64), max(256, round(crop.height * scale / 64) * 64)
    work = crop.resize((w, h), Image.LANCZOS)
    sx, sy = w / crop.width, h / crop.height
    mask = Image.new("L", (w, h), 0)
    r = int(min(w, h) * 0.08)
    ImageDraw.Draw(mask).rounded_rectangle(
        [(bx0 - cx0) * sx, (by0 - cy0) * sy, (bx1 - cx0) * sx, (by1 - cy0) * sy], radius=r, fill=255)

    inp = AutoPipelineForInpainting.from_pipe(pipe)
    ik: Dict[str, Any] = {k: v for k, v in kwargs.items() if k not in ("width", "height")}
    ik["prompt"] = f"{ik.get('prompt', '')}, the whole subject fully in frame and centered, nothing cut off"
    ik.update(image=work, mask_image=inp.mask_processor.blur(mask, blur_factor=max(4, w // 64)), width=w, height=h,
              strength=0.99)
    if turbo:
        ik.update(num_inference_steps=8, guidance_scale=0.0)
    elif _is_dmd(model_id):
        ik.update(num_inference_steps=10, guidance_scale=DMD_CFG)
    elif _is_lightning(model_id):
        ik.update(num_inference_steps=10, guidance_scale=LIGHTNING_CFG)
    else:
        ik["num_inference_steps"] = max(int(kwargs.get("num_inference_steps") or 20), 30)
    if preview_path is not None:
        _attach_step_previews(inp, ik, preview_path, max(1, int(ik["num_inference_steps"] * 0.99)))
    print(f"PIXELBRO_EDIT add {w}x{h} region={x0:.2f},{y0:.2f},{x1:.2f},{y1:.2f}", flush=True)
    ik["num_images_per_prompt"] = ADD_CANDIDATES
    with torch.inference_mode():
        outs = inp(**ik).images
    del inp
    out = min(outs, key=lambda im: _edge_clipping(im, work, mask))

    painted = out.resize(crop.size, Image.LANCZOS)
    result = src.copy()
    result.paste(Image.composite(painted, crop, _added_mask(painted, crop, mask.resize(crop.size, Image.LANCZOS))),
                 (cx0, cy0))
    return result


ADD_CANDIDATES = 2  # drawn together; the one whose new subject isn't cut off at the region's edge is kept


def _edge_clipping(candidate: Any, original: Any, region_mask: Any) -> float:
    """How much of what the model added touches the edge of the area it could paint (a subject sliced off by
    the edge). Lower is better."""
    from PIL import ImageChops, ImageFilter, ImageStat

    diff = ImageChops.difference(candidate, original).convert("L").point(lambda v: 255 if v > 50 else 0)
    inner = region_mask.filter(ImageFilter.MinFilter((max(9, min(region_mask.size) // 25)) | 1))
    band = ImageChops.subtract(region_mask, inner)  # a strip just inside the edge
    hits = ImageStat.Stat(ImageChops.multiply(diff, band)).sum[0]
    return hits / max(1.0, ImageStat.Stat(band).sum[0])


def _added_mask(painted: Any, original: Any, region_mask: Any) -> Any:
    """Where to keep the painted pixels: inside the region, and only where the model really changed something
    (the new creature, its splash and shadow). Elsewhere the original comes back, so the slight tone shift the model
    puts over the whole region never shows as a box."""
    from PIL import ImageChops, ImageFilter

    side = min(original.size)
    diff = ImageChops.difference(painted, original).convert("L").filter(ImageFilter.GaussianBlur(max(1, side // 200)))
    changed = diff.point(lambda v: 0 if v < 24 else 255 if v > 60 else int((v - 24) * 255 / 36))
    grow = max(3, side // 120) | 1  # odd size for MaxFilter
    changed = changed.filter(ImageFilter.MaxFilter(grow)).filter(ImageFilter.GaussianBlur(max(2, side // 90)))
    soft_region = region_mask.filter(ImageFilter.GaussianBlur(max(3, side // 40)))
    return ImageChops.multiply(changed, soft_region)


def _edit_image(torch: Any, pipe: Any, model_id: str, kwargs: Dict[str, Any], init_image: str, strength: float,
                edit_mode: str, preview_path: Any, region: Any = None, free_layout: bool = False) -> Any:
    """Changes an existing picture (img2img): the model starts from the uploaded image, partly noised, and redraws it
    toward the prompt. `strength` 0.2 keeps nearly everything, 0.9 keeps little more than the layout.

    "colorize": the model paints a colour version, then the original's own line art and lettering are laid over it
    with a multiply blend at full resolution (how colourists work: flat colours under the ink), so lines, faces and
    text stay exactly as drawn instead of being redrawn."""
    from diffusers import AutoPipelineForImage2Image
    from PIL import Image, ImageOps

    src = ImageOps.exif_transpose(Image.open(init_image)).convert("RGB")
    if max(src.size) > EDIT_MAX_SOURCE:
        src.thumbnail((EDIT_MAX_SOURCE, EDIT_MAX_SOURCE), Image.LANCZOS)
    turbo = "turbo" in model_id.lower()
    long_edge = 768 if turbo else 1024
    scale = long_edge / max(src.size)
    w, h = max(256, round(src.width * scale / 64) * 64), max(256, round(src.height * scale / 64) * 64)
    if edit_mode == "add":
        return _add_into(torch, pipe, model_id, kwargs, src, region or (0.25, 0.2, 0.75, 0.85), preview_path)
    work = src.resize((w, h), Image.LANCZOS)
    strength = max(0.15, min(0.95, float(strength)))

    colorize = edit_mode == "colorize"
    # Holding the original's lines suits colour, light and style changes; shape changes need to be free of them
    use_cn = _controlnet_ready(model_id) and (colorize or not free_layout)
    ik: Dict[str, Any] = {k: v for k, v in kwargs.items() if k not in ("width", "height")}
    if use_cn:
        from diffusers import ControlNetUnionModel, StableDiffusionXLControlNetUnionImg2ImgPipeline

        cn = ControlNetUnionModel.from_pretrained(str(CONTROLNET_DIR), torch_dtype=pipe.unet.dtype).to(pipe.device)
        i2i = StableDiffusionXLControlNetUnionImg2ImgPipeline.from_pipe(pipe, controlnet=cn)
        # The lines hold the shapes, so the model may repaint almost everything: a grey page gets real colour
        if colorize:
            strength = max(strength, 0.95)
        else:
            strength = min(0.85, strength + 0.2)  # the lines keep the layout, so the change itself can go further
        ik.update(control_image=[_line_map(src, (w, h), colorize)], control_mode=[CONTROL_LINEART],
                  controlnet_conditioning_scale=0.95 if colorize else 0.45)
    else:
        i2i = AutoPipelineForImage2Image.from_pipe(pipe)
    if hasattr(i2i, "enable_vae_tiling"):
        i2i.enable_vae_tiling()
    ik.update(image=work, strength=strength)
    if turbo:
        ik["num_inference_steps"] = min(12, max(8 if use_cn else 4, math.ceil(3 / strength)))  # >= 3 real steps
        ik["guidance_scale"] = 0.0
    elif _is_dmd(model_id):
        ik["num_inference_steps"] = min(16, max(6, math.ceil(5 / strength)))  # >= 5 real steps
        ik["guidance_scale"] = DMD_CFG
    elif _is_lightning(model_id):
        ik["num_inference_steps"] = min(16, max(6, math.ceil(5 / strength)))  # >= 5 real steps
        ik["guidance_scale"] = LIGHTNING_CFG
    else:
        ik["num_inference_steps"] = max(int(kwargs.get("num_inference_steps") or 20), 25)
    effective = max(1, int(ik["num_inference_steps"] * strength))
    if preview_path is not None:
        _attach_step_previews(i2i, ik, preview_path, effective)
    print(f"PIXELBRO_EDIT {w}x{h} strength={strength:.2f} steps={ik['num_inference_steps']} mode={edit_mode} "
          f"controlnet={'on' if use_cn else 'off'}", flush=True)
    with torch.inference_mode():
        out = i2i(**ik).images[0]
    del i2i

    if not colorize:
        return out
    if use_cn:
        # The colours follow the lines, so the original's ink goes back on top at full resolution (a multiply
        # layer, as a colourist would): crisp lines and lettering, and paper areas like skin get their colour
        from PIL import ImageChops

        ink = ImageOps.autocontrast(src.convert("L"), cutoff=1).point(lambda v: 255 if v > 200 else int(v * 255 / 200))
        return ImageChops.multiply(out.resize(src.size, Image.LANCZOS), Image.merge("RGB", (ink, ink, ink)))
    # Only the model's colours are used: the original keeps its own brightness, so its line art, shading and
    # lettering stay exactly as drawn at full resolution and nothing the model invented can show up as ghost lines
    from PIL import ImageEnhance

    colour = ImageEnhance.Color(out.resize(src.size, Image.LANCZOS)).enhance(1.6)
    _, cb, cr = colour.convert("YCbCr").split()
    y = src.convert("YCbCr").split()[0]
    return Image.merge("YCbCr", (y, cb, cr)).convert("RGB")


def _is_sdxl(model_id: str) -> bool:
    """SDXL and its fine-tunes (sdxl-turbo, DreamShaper XL...): fp32 on MPS, and the SDXL ControlNet fits them."""
    m = model_id.lower()
    return "sdxl" in m or bool(re.search(r"(?:^|[/_-])xl(?:$|[_-])", m))


def _is_lightning(model_id: str) -> bool:
    """Few-step SDXL fine-tunes (DreamShaper XL Lightning...): 4-8 steps at CFG ~2 with the model's own Euler scheduler
    (tested 2026-11-25: DPM++ SDE overcooks colours; Euler is the fastest and the most natural)."""
    return "lightning" in model_id.lower()


LIGHTNING_CFG = 2.0


def _lightning_scheduler(pipe: Any) -> None:
    from diffusers import EulerDiscreteScheduler

    pipe.scheduler = EulerDiscreteScheduler.from_config(pipe.scheduler.config)


# Full-step adult SDXL fine-tunes (LUSTIFY...) need ~30 steps on their own; the DMD2 4-step LoRA, fused at load, brings
# them to 8 steps at CFG 1 with the LCM scheduler (the usual LUSTIFY + DMD2 recipe). CFG 1 means no negative prompt.
DMD_LORA = ("tianweiy/DMD2", "dmd2_sdxl_4step_lora_fp16.safetensors")
DMD_STEPS = 8
DMD_CFG = 1.0


def _is_dmd(model_id: str) -> bool:
    return any(k in model_id.lower() for k in ("lustify", "big-lust"))  # SDXL photo models the DMD2 speed-up suits


def _dmd_fused_dir(model_id: str) -> Path:
    """Where the UNet with DMD2 fused in is kept (fp16, ~5 GB), next to the project's other generated weights."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "--", model_id)
    return Path(__file__).resolve().parent.parent / "cache" / "dmd2-fused" / safe


def _apply_dmd(pipe: Any) -> None:
    from diffusers import LCMScheduler
    from huggingface_hub import hf_hub_download

    if not getattr(pipe, "_pixelbro_dmd", False):
        path = hf_hub_download(*DMD_LORA)
        pipe.load_lora_weights(path, adapter_name="dmd2")
        pipe.fuse_lora(lora_scale=1.0)
        pipe.unload_lora_weights()  # the deltas stay fused into the UNet; drop the adapter bookkeeping
        pipe._pixelbro_dmd = True
    pipe.scheduler = LCMScheduler.from_config(pipe.scheduler.config)


def _attach_step_previews(pipe: Any, kwargs: Dict[str, Any], preview_path: Path, steps: int) -> None:
    """
    Live draft: after each denoising step, decode the scheduler's current estimate of the finished image (its
    `pred_original_sample`, not the noisy latent, so step 1 already shows the composition) and write it as a JPEG,
    then print a `PIXELBRO_PREVIEW step steps` line the server watches for. Long schedules preview about 8 times.
    A preview failure only turns previews off; the image itself is unaffected.
    """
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
    parser.add_argument("--refine-size", type=int, default=0, help="Hi-res pass: redraw the image at this long edge")
    parser.add_argument("--init-image", default="", help="Edit this picture instead of drawing from scratch")
    parser.add_argument("--strength", type=float, default=0.55, help="Edit strength: 0.2 subtle .. 0.9 nearly new")
    parser.add_argument("--edit-mode", default="edit", choices=["edit", "colorize", "add"])
    parser.add_argument("--region", default="", help="add: where the new thing goes, left,top,right,bottom (0-1)")
    parser.add_argument("--free-layout", action="store_true", help="edit: let shapes change (no line ControlNet)")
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
            refine_size=max(0, min(1536, args.refine_size)),
            init_image=args.init_image,
            strength=args.strength,
            edit_mode=args.edit_mode,
            region=[float(v) for v in args.region.split(",")][:4] if args.region.count(",") == 3 else None,
            free_layout=args.free_layout,
        )

    print(json.dumps(res))


if __name__ == "__main__":
    main()
