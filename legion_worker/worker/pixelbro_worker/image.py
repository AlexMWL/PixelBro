"""Images with diffusers (SDXL Turbo by default), with a live draft after every denoising step.

The pipeline stays loaded between images (seconds instead of a reload each time) and is let go after a few idle
minutes, or as soon as another engine needs the GPU. The whole model lives in video memory when it fits (SDXL in
fp16 is ~7 GB: fine on an 8 GB laptop GPU whose display runs on the integrated graphics). Only if there isn't room,
or a render runs out of memory, does it fall back to model CPU offload: the weights wait in system RAM and each part
moves onto the GPU just while it works (slower, mostly spent copying).
"""

import asyncio
import gc
import io
import logging
import threading
import time
from typing import Any, Callable, Dict, Optional

from . import config

log = logging.getLogger("pixelbro_worker")

# Latent -> RGB approximations for drafts (no VAE decode, so a draft costs nothing even with CPU offload)
_LATENT_RGB = {
    "sdxl": ([[0.3651, 0.4232, 0.4341], [-0.2533, -0.0042, 0.1068], [0.1076, 0.1111, -0.0362], [-0.3165, -0.2492, -0.2188]],
             [0.1084, -0.0175, -0.0011]),
    "sd": ([[0.3512, 0.2297, 0.3227], [0.3250, 0.4974, 0.2350], [-0.2829, 0.1762, 0.2721], [-0.2120, -0.2616, -0.7177]],
           [0.0, 0.0, 0.0]),
}


# Long prompts (2026-11-27, same as the Mac's backend/diffusion_worker.py): SDXL's text encoders read 77 tokens and
# silently drop the rest, so longer prompts are encoded in comma-aligned 75-token chunks and joined.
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
    log.info("long prompt: %d tokens in %d chunks", len(p1), n_chunks)
    return out


def _draft_jpeg(latents: Any, family: str) -> bytes:
    import numpy as np
    import torch
    from PIL import Image

    factors, bias = _LATENT_RGB.get(family, _LATENT_RGB["sdxl"])
    x = latents[0].float()
    if x.shape[0] != 4:
        raise ValueError("unexpected latent shape")
    f = torch.tensor(factors, device=x.device, dtype=x.dtype)
    b = torch.tensor(bias, device=x.device, dtype=x.dtype)
    rgb = torch.einsum("chw,cr->hwr", x, f) + b
    rgb = ((rgb + 1.0) / 2.0).clamp(0, 1).mul(255).byte().cpu().numpy()
    img = Image.fromarray(np.ascontiguousarray(rgb))
    img = img.resize((img.width * 4, img.height * 4), Image.BILINEAR)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return buf.getvalue()


def downloaded_models() -> list:
    """The configured image models whose weights are in the model cache (the installer fetches SDXL Turbo)."""
    import glob
    import os
    from pathlib import Path

    hub = Path(os.environ.get("HF_HUB_CACHE") or Path(os.environ.get("HF_HOME") or config.HF_DIR) / "hub")
    out = []
    for model_id in config.load().get("image_models", []):
        pattern = str(hub / ("models--" + model_id.replace("/", "--")) / "snapshots" / "*" / "model_index.json")
        if glob.glob(pattern):
            out.append(model_id)
    return out


# Picture edits: xinsir ControlNet Union (promax) keeps an edit on the original's lines (the installer fetches it)
CONTROLNET_REPO = "xinsir/controlnet-union-sdxl-1.0"
CONTROLNET_FILES = ("config_promax.json", "diffusion_pytorch_model_promax.safetensors")
CONTROL_LINEART = 3  # its "canny / lineart / anime lineart / mlsd" mode
EDIT_MAX_SOURCE = 2048


def controlnet_files() -> Optional[tuple]:
    """(config path, weights path) if the ControlNet is downloaded, else None."""
    try:
        from huggingface_hub import hf_hub_download

        return tuple(hf_hub_download(CONTROLNET_REPO, f, local_files_only=True) for f in CONTROLNET_FILES)
    except Exception:
        return None


def _line_map(src: Any, size: Any, colorize: bool) -> Any:
    """White lines on black (the ControlNet's line-art input): a drawing's own ink, or a photo's traced edges."""
    from PIL import ImageFilter, ImageOps

    grey = ImageOps.autocontrast(src.convert("L"), cutoff=1).resize(size)
    if colorize:
        return ImageOps.invert(grey).point(lambda v: 0 if v < 40 else min(255, int(v * 1.3))).convert("RGB")
    edges = grey.filter(ImageFilter.GaussianBlur(1.2)).filter(ImageFilter.FIND_EDGES)
    return ImageOps.autocontrast(edges, cutoff=2).point(lambda v: 0 if v < 50 else 255).convert("RGB")


def _finish_colorize(src: Any, out: Any, used_controlnet: bool) -> Any:
    """Same as the Mac: with the ControlNet the original's ink goes back on top (multiply); without it, only the
    model's colours are kept over the original's own brightness."""
    from PIL import Image, ImageChops, ImageEnhance, ImageOps

    if used_controlnet:
        ink = ImageOps.autocontrast(src.convert("L"), cutoff=1).point(lambda v: 255 if v > 200 else int(v * 255 / 200))
        return ImageChops.multiply(out.resize(src.size, Image.LANCZOS), Image.merge("RGB", (ink, ink, ink)))
    colour = ImageEnhance.Color(out.resize(src.size, Image.LANCZOS)).enhance(1.6)
    _, cb, cr = colour.convert("YCbCr").split()
    return Image.merge("YCbCr", (src.convert("YCbCr").split()[0], cb, cr)).convert("RGB")


ADD_CANDIDATES = 2  # "add" edits: two tries, keeping the one whose new subject isn't cut off at the region's edge


def _add_layout(src: Any, region: Any, model_id: str) -> tuple:
    """(crop box, working size, mask) for painting something new into `region` ([l, t, r, b], 0-1). Same as the
    Mac: room around the spot, and the area around it cut out and enlarged so the new thing gets full detail."""
    from PIL import Image, ImageDraw

    W, H = src.size
    x0, y0, x1, y1 = (float(v) for v in region)
    gx, gy = (x1 - x0) * 0.18, (y1 - y0) * 0.12
    x0, y0, x1, y1 = max(0.0, x0 - gx), max(0.0, y0 - gy), min(1.0, x1 + gx), min(1.0, y1 + gy)
    bx0, by0, bx1, by1 = x0 * W, y0 * H, x1 * W, y1 * H
    pad_x, pad_y = (bx1 - bx0) * 0.35, (by1 - by0) * 0.35
    box = (max(0, int(bx0 - pad_x)), max(0, int(by0 - pad_y)), min(W, int(bx1 + pad_x)), min(H, int(by1 + pad_y)))
    cw, ch = box[2] - box[0], box[3] - box[1]
    scale = (768 if "turbo" in model_id.lower() else 1024) / max(cw, ch)
    w, h = max(256, round(cw * scale / 64) * 64), max(256, round(ch * scale / 64) * 64)
    sx, sy = w / cw, h / ch
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [(bx0 - box[0]) * sx, (by0 - box[1]) * sy, (bx1 - box[0]) * sx, (by1 - box[1]) * sy],
        radius=int(min(w, h) * 0.08), fill=255)
    return box, (w, h), mask


def _edge_clipping(candidate: Any, original: Any, region_mask: Any) -> float:
    from PIL import ImageChops, ImageFilter, ImageStat

    diff = ImageChops.difference(candidate, original).convert("L").point(lambda v: 255 if v > 50 else 0)
    inner = region_mask.filter(ImageFilter.MinFilter((max(9, min(region_mask.size) // 25)) | 1))
    band = ImageChops.subtract(region_mask, inner)
    return ImageStat.Stat(ImageChops.multiply(diff, band)).sum[0] / max(1.0, ImageStat.Stat(band).sum[0])


def _added_mask(painted: Any, original: Any, region_mask: Any) -> Any:
    """Keep the painted pixels only inside the region and where the model really changed something."""
    from PIL import ImageChops, ImageFilter

    side = min(original.size)
    diff = ImageChops.difference(painted, original).convert("L").filter(ImageFilter.GaussianBlur(max(1, side // 200)))
    changed = diff.point(lambda v: 0 if v < 24 else 255 if v > 60 else int((v - 24) * 255 / 36))
    changed = changed.filter(ImageFilter.MaxFilter(max(3, side // 120) | 1)).filter(ImageFilter.GaussianBlur(max(2, side // 90)))
    return ImageChops.multiply(changed, region_mask.filter(ImageFilter.GaussianBlur(max(3, side // 40))))


# Free VRAM needed to keep SDXL fp16 resident: ~6.9 GB of weights plus room to render 512-768 px images
FULL_GPU_MIN_FREE = int(7.3 * 1024**3)



def _is_lightning(model_id: str) -> bool:
    """Few-step SDXL fine-tunes (DreamShaper XL Lightning...): 4-8 steps at CFG ~2 with the model's own Euler scheduler
    (tested 2026-11-25: DPM++ SDE overcooks colours; Euler is the fastest and the most natural)."""
    return "lightning" in model_id.lower()


LIGHTNING_CFG = 2.0


def _lightning_scheduler(pipe: Any) -> None:
    from diffusers import EulerDiscreteScheduler

    pipe.scheduler = EulerDiscreteScheduler.from_config(pipe.scheduler.config)


# Full-step adult SDXL fine-tunes (LUSTIFY...) need ~30 steps on their own; the DMD2 4-step LoRA, fused at load, brings
# them to 8 steps at CFG 1 with the LCM scheduler (same recipe as the Mac). CFG 1 means no negative prompt.
DMD_LORA = ("tianweiy/DMD2", "dmd2_sdxl_4step_lora_fp16.safetensors")
DMD_STEPS = 8
DMD_CFG = 1.0


def _is_dmd(model_id: str) -> bool:
    return any(k in model_id.lower() for k in ("lustify", "big-lust"))  # SDXL photo models the DMD2 speed-up suits


def _dmd_scheduler(pipe: Any) -> None:
    from diffusers import LCMScheduler

    pipe.scheduler = LCMScheduler.from_config(pipe.scheduler.config)


def download_image_model(repo: str) -> str:
    """Fetches an image model: configs, tokenizers and half-precision weights only. Repos that name their fp16 files
    (*.fp16.safetensors) get just those; repos whose only weights are already fp16 (LUSTIFY) get their per-folder
    weights, never a duplicate single-file checkpoint. DMD models also get the DMD2 LoRA."""
    from huggingface_hub import hf_hub_download, list_repo_files, snapshot_download

    files = list_repo_files(repo)
    weights = ["*.fp16.safetensors"] if any(f.endswith(".fp16.safetensors") for f in files) else \
        ["*/diffusion_pytorch_model.safetensors", "*/model.safetensors"]
    path = snapshot_download(repo, allow_patterns=["*.json", "*.txt", "tokenizer*/*", *weights])
    if _is_dmd(repo):
        hf_hub_download(*DMD_LORA)
    return path


def family_of(model_id: str) -> str:
    return "sdxl" if "xl" in model_id.lower() else "sd"

class ImageEngine:
    def __init__(self) -> None:
        self._pipe: Any = None
        self._model_id = ""
        self._device = ""
        self._offload = False
        self.last_used = 0.0
        self._thread_lock = threading.Lock()

    @property
    def loaded(self) -> str:
        return self._model_id if self._pipe is not None else ""

    def status(self) -> Dict[str, Any]:
        return {"model": self.loaded, "device": self._device, "cpu_offload": self._offload}

    def _load(self, model_id: str, allow_download: bool) -> None:
        import torch
        from diffusers import AutoPipelineForText2Image

        if self._pipe is not None and self._model_id == model_id:
            return
        self._unload_sync()
        if torch.cuda.is_available():
            device = "cuda"
            dtype = torch.float16
        elif getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            device = "mps"
            dtype = torch.float32 if family_of(model_id) == "sdxl" else torch.float16  # SDXL overflows fp16 on MPS
        else:
            device, dtype = "cpu", torch.float32
        kwargs = {"torch_dtype": dtype, "use_safetensors": True, "local_files_only": not allow_download}
        try:
            pipe = AutoPipelineForText2Image.from_pretrained(model_id, variant="fp16", **kwargs)
        except Exception:
            pipe = AutoPipelineForText2Image.from_pretrained(model_id, **kwargs)
        if _is_dmd(model_id):
            from huggingface_hub import hf_hub_download

            lora = hf_hub_download(*DMD_LORA, local_files_only=not allow_download)
            pipe.load_lora_weights(lora, adapter_name="dmd2")
            pipe.fuse_lora(lora_scale=1.0)
            pipe.unload_lora_weights()  # the deltas stay fused into the UNet
        offload = False
        if device == "cuda":
            free, _total = torch.cuda.mem_get_info()
            if free >= FULL_GPU_MIN_FREE:
                pipe.to("cuda")
            else:
                pipe.enable_model_cpu_offload()
                offload = True
        else:
            pipe.to(device)
            if device == "mps" and getattr(pipe, "vae", None) is not None:
                pipe.vae.to(dtype=torch.float32)
        if hasattr(pipe, "set_progress_bar_config"):
            pipe.set_progress_bar_config(disable=True)
        self._pipe, self._model_id, self._device, self._offload = pipe, model_id, device, offload
        log.info("image model %s loaded on %s%s", model_id, device, " (CPU offload)" if offload else "")

    def _unload_sync(self) -> None:
        if self._pipe is None:
            return
        self._pipe = None
        self._model_id = ""
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            elif getattr(torch, "mps", None) and torch.backends.mps.is_available():
                torch.mps.empty_cache()
        except Exception:
            pass

    async def unload(self) -> None:
        if self._pipe is not None:
            await asyncio.to_thread(self._locked, self._unload_sync)
            log.info("image model unloaded")

    def _locked(self, fn: Callable[..., Any], *args: Any) -> Any:
        with self._thread_lock:
            return fn(*args)

    def _generate_sync(self, p: Dict[str, Any], allow_download: bool, on_draft: Callable[[int, int, bytes], None],
                       cancel: threading.Event) -> Dict[str, Any]:
        import torch

        t0 = time.time()
        model_id = p["model_id"]
        self._load(model_id, allow_download)
        pipe = self._pipe
        family = "sdxl" if "xl" in model_id.lower() else "sd"
        steps = int(p.get("steps") or 4)
        guidance = float(p.get("guidance_scale") or 0.0)
        width, height = int(p.get("width") or 512), int(p.get("height") or 512)
        # Same adjustments as the Mac makes, so an image looks the same wherever it was drawn
        if _is_dmd(model_id):
            _dmd_scheduler(pipe)
            steps = max(6, min(steps if steps >= 6 else DMD_STEPS, 10))
            guidance = DMD_CFG
        elif _is_lightning(model_id):
            _lightning_scheduler(pipe)
            steps = max(4, min(steps if steps >= 4 else 6, 8))
            guidance = LIGHTNING_CFG
        elif "turbo" in model_id.lower():
            steps = max(2, min(steps, 6))
            guidance = 0.0
            width, height = min(width, 512), min(height, 512)
        elif steps < 10 and "flux" not in model_id.lower():
            steps = 20
            guidance = guidance or 7.5
        width -= width % 8
        height -= height % 8
        kwargs: Dict[str, Any] = {"prompt": p["prompt"], "num_inference_steps": steps, "guidance_scale": guidance,
                                  "width": width, "height": height}
        if p.get("negative_prompt") and guidance > 1.0:
            kwargs["negative_prompt"] = p["negative_prompt"]
        seed = int(p.get("seed", -1))
        if seed >= 0:
            kwargs["generator"] = torch.Generator(device="cpu").manual_seed(seed)

        captured: Dict[str, Any] = {}
        original_step = pipe.scheduler.step

        def step_and_capture(*a: Any, **kw: Any) -> Any:
            out = original_step(*a, **kw)
            x0 = out[1] if isinstance(out, tuple) and len(out) > 1 else getattr(out, "pred_original_sample", None)
            captured["x0"] = x0
            return out

        drafts = {"on": bool(p.get("draft", True))}

        def on_step_end(pp: Any, i: int, t: Any, cb: Dict[str, Any]) -> Dict[str, Any]:
            if cancel.is_set():
                pp._interrupt = True
                return cb
            if drafts["on"]:
                try:
                    lat = captured.get("x0")
                    on_draft(i + 1, steps, _draft_jpeg(lat if lat is not None else cb["latents"], family))
                except Exception as exc:
                    drafts["on"] = False
                    log.info("drafts off for this image: %s", exc)
            return cb

        kwargs["callback_on_step_end"] = on_step_end
        kwargs["callback_on_step_end_tensor_inputs"] = ["latents"]
        if p.get("init_image"):
            return self._edit_sync(p, pipe, kwargs, family, captured, step_and_capture, original_step, t0, cancel,
                                   on_draft, drafts)
        if family == "sdxl" and hasattr(pipe, "tokenizer_2"):
            try:
                embeds = _sdxl_long_embeds(torch, pipe, kwargs.get("prompt", ""), kwargs.get("negative_prompt", "") or "", guidance > 1.0)
            except Exception as exc:
                embeds = None
                log.info("long prompt encoding failed, using the first 77 tokens: %s", exc)
            if embeds:
                kwargs.pop("prompt", None)
                kwargs.pop("negative_prompt", None)
                kwargs.update(embeds)
        pipe.scheduler.step = step_and_capture
        try:
            try:
                with torch.inference_mode():
                    image = pipe(**kwargs).images[0]
            except torch.cuda.OutOfMemoryError:
                if self._device != "cuda" or self._offload:
                    raise
                # Didn't fit after all (another app took some VRAM): offload and try once more
                log.info("out of video memory: switching the image model to CPU offload")
                pipe.to("cpu")
                torch.cuda.empty_cache()
                pipe.enable_model_cpu_offload()
                self._offload = True
                with torch.inference_mode():
                    image = pipe(**kwargs).images[0]
        finally:
            pipe.scheduler.step = original_step
        if cancel.is_set():
            return {"ok": False, "error": "cancelled"}
        refine = int(p.get("refine_size") or 0)
        if refine > max(image.size):
            # (the refine pass reads the text prompt, even when the first pass used long-prompt embeddings)
            image = self._refine(pipe, model_id, image, {**kwargs, "prompt": p["prompt"], "negative_prompt": p.get("negative_prompt") or ""},
                                 refine, steps, guidance)
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        self.last_used = time.time()
        return {"ok": True, "png": buf.getvalue(), "width": image.width, "height": image.height,
                "elapsed_sec": round(time.time() - t0, 2), "steps": steps}

    def _refine(self, pipe: Any, model_id: str, image: Any, kwargs: Dict[str, Any], size: int, steps: int,
                guidance: float) -> Any:
        """Hi-res pass, as on the Mac: upscale, then let the model redraw it lightly at the larger size."""
        import torch
        from diffusers import AutoPipelineForImage2Image
        from PIL import Image

        scale = size / max(image.size)
        big = image.resize((int(image.width * scale) // 8 * 8, int(image.height * scale) // 8 * 8), Image.LANCZOS)
        i2i = AutoPipelineForImage2Image.from_pipe(pipe)
        if hasattr(i2i, "enable_vae_tiling"):
            i2i.enable_vae_tiling()
        rk: Dict[str, Any] = {"prompt": kwargs["prompt"], "image": big}
        if "turbo" in model_id.lower():
            rk.update(num_inference_steps=4, strength=0.5, guidance_scale=0.0)
        elif _is_dmd(model_id):
            rk.update(num_inference_steps=8, strength=0.35, guidance_scale=DMD_CFG)
        elif _is_lightning(model_id):
            rk.update(num_inference_steps=8, strength=0.35, guidance_scale=LIGHTNING_CFG)
        else:
            rk.update(num_inference_steps=max(steps, 20), strength=0.35, guidance_scale=guidance)
            if kwargs.get("negative_prompt"):
                rk["negative_prompt"] = kwargs["negative_prompt"]
        if kwargs.get("generator") is not None:
            rk["generator"] = kwargs["generator"]
        try:
            with torch.inference_mode():
                return i2i(**rk).images[0]
        except Exception as exc:  # out of memory and the like: the plain image is still good
            log.info("hi-res pass skipped: %s", exc)
            if self._device == "cuda":
                torch.cuda.empty_cache()
            return image
        finally:
            del i2i
            if self._offload:
                self._unload_sync()  # an offloaded model isn't reused after a pipeline built on it

    def _edit_sync(self, p: Dict[str, Any], pipe: Any, kwargs: Dict[str, Any], family: str, captured: Dict[str, Any],
                   step_and_capture: Any, original_step: Any, t0: float, cancel: threading.Event,
                   on_draft: Callable[[int, int, bytes], None], drafts: Dict[str, Any]) -> Dict[str, Any]:
        """Changes the uploaded picture (img2img), the same way the Mac does. With the ControlNet, SDXL and it don't
        fit an 8 GB card together, so that run offloads layer by layer and the GPU is emptied afterwards."""
        import math

        import torch
        from diffusers import AutoPipelineForImage2Image
        from PIL import Image, ImageOps

        src = ImageOps.exif_transpose(Image.open(io.BytesIO(p["init_image"]))).convert("RGB")
        if max(src.size) > EDIT_MAX_SOURCE:
            src.thumbnail((EDIT_MAX_SOURCE, EDIT_MAX_SOURCE), Image.LANCZOS)
        model_id = p["model_id"]
        turbo = "turbo" in model_id.lower()
        scale = (768 if turbo else 1024) / max(src.size)
        w, h = max(256, round(src.width * scale / 64) * 64), max(256, round(src.height * scale / 64) * 64)
        work = src.resize((w, h), Image.LANCZOS)
        if p.get("edit_mode") == "add":
            return self._add_sync(p, pipe, kwargs, family, src, captured, step_and_capture, original_step, t0, cancel,
                                  on_draft, drafts)
        colorize = p.get("edit_mode") == "colorize"
        strength = max(0.15, min(0.95, float(p.get("strength") or 0.5)))
        # Holding the original's lines suits colour, light and style changes; shape changes need to be free of them
        files = controlnet_files() if family == "sdxl" and (colorize or p.get("keep_layout", True)) else None
        ik: Dict[str, Any] = {k: v for k, v in kwargs.items() if k not in ("width", "height")}
        cn = None
        if files:
            from diffusers import ControlNetUnionModel, StableDiffusionXLControlNetUnionImg2ImgPipeline
            from safetensors.torch import load_file

            cn = ControlNetUnionModel.from_config(ControlNetUnionModel.load_config(files[0]))
            cn.load_state_dict(load_file(files[1]))
            cn.to(dtype=pipe.unet.dtype)
            if self._device == "cuda" and not self._offload:
                pipe.to("cpu")
                torch.cuda.empty_cache()
            i2i = StableDiffusionXLControlNetUnionImg2ImgPipeline.from_pipe(pipe, controlnet=cn)
            if self._device == "cuda":
                # SDXL's UNet (5.1 GB) and the ControlNet (2.5 GB) both work at every step, and together they don't
                # fit an 8 GB card: whole-model offload overfills it and Windows then spills video memory into RAM,
                # which crawls. Layer-by-layer offload keeps only the part that's working on the GPU.
                i2i.enable_sequential_cpu_offload()
            else:
                i2i.to(self._device)
            if colorize:
                strength = max(strength, 0.95)
            else:
                strength = min(0.85, strength + 0.2)  # the lines keep the layout, so the change itself can go further
            ik.update(control_image=[_line_map(src, (w, h), colorize)], control_mode=[CONTROL_LINEART],
                      controlnet_conditioning_scale=0.95 if colorize else 0.45)
        else:
            i2i = AutoPipelineForImage2Image.from_pipe(pipe)
        ik.update(image=work, strength=strength)
        if turbo:
            ik["num_inference_steps"] = min(12, max(8 if cn is not None else 4, math.ceil(3 / strength)))
            ik["guidance_scale"] = 0.0
        elif _is_dmd(model_id):
            ik["num_inference_steps"] = min(16, max(6, math.ceil(5 / strength)))
            ik["guidance_scale"] = DMD_CFG
        elif _is_lightning(model_id):
            ik["num_inference_steps"] = min(16, max(6, math.ceil(5 / strength)))
            ik["guidance_scale"] = LIGHTNING_CFG
        else:
            ik["num_inference_steps"] = max(int(ik.get("num_inference_steps") or 20), 25)
        effective = max(1, int(ik["num_inference_steps"] * strength))

        def on_step_end(pp: Any, i: int, t: Any, cb: Dict[str, Any]) -> Dict[str, Any]:
            if cancel.is_set():
                pp._interrupt = True
                return cb
            if drafts["on"]:
                try:
                    lat = captured.get("x0")
                    on_draft(i + 1, effective, _draft_jpeg(lat if lat is not None else cb["latents"], family))
                except Exception as exc:
                    drafts["on"] = False
                    log.info("drafts off for this edit: %s", exc)
            return cb

        ik["callback_on_step_end"] = on_step_end
        log.info("editing a picture (%dx%d, strength %.2f, %s, ControlNet %s)", w, h, strength,
                 "colorize" if colorize else "edit", "on" if cn is not None else "off")
        i2i.scheduler.step = step_and_capture
        try:
            with torch.inference_mode():
                out = i2i(**ik).images[0]
        finally:
            i2i.scheduler.step = original_step
            used_cn = cn is not None
            del i2i, cn
            # Edit pipelines share the loaded model's parts (and, with CPU offload, its offload hooks); reusing the
            # model afterwards crashed the next image natively once (2026-11-15). Start clean next time.
            self._unload_sync()
        if cancel.is_set():
            return {"ok": False, "error": "cancelled"}
        if colorize:
            out = _finish_colorize(src, out, used_cn)
        buf = io.BytesIO()
        out.save(buf, format="PNG")
        self.last_used = time.time()
        return {"ok": True, "png": buf.getvalue(), "width": out.width, "height": out.height,
                "elapsed_sec": round(time.time() - t0, 2), "steps": effective, "controlnet": used_cn}

    def _add_sync(self, p: Dict[str, Any], pipe: Any, kwargs: Dict[str, Any], family: str, src: Any,
                  captured: Dict[str, Any], step_and_capture: Any, original_step: Any, t0: float,
                  cancel: threading.Event, on_draft: Callable[[int, int, bytes], None],
                  drafts: Dict[str, Any]) -> Dict[str, Any]:
        """Puts something new into the picture (inpainting), blended back into the untouched original."""
        import torch
        from diffusers import AutoPipelineForInpainting
        from PIL import Image

        model_id = p["model_id"]
        box, (w, h), mask = _add_layout(src, p.get("region") or (0.25, 0.2, 0.75, 0.85), model_id)
        crop = src.crop(box)
        work = crop.resize((w, h), Image.LANCZOS)
        inp = AutoPipelineForInpainting.from_pipe(pipe)
        ik: Dict[str, Any] = {k: v for k, v in kwargs.items() if k not in ("width", "height")}
        ik["prompt"] = f"{ik.get('prompt', '')}, the whole subject fully in frame and centered, nothing cut off"
        ik.update(image=work, mask_image=inp.mask_processor.blur(mask, blur_factor=max(4, w // 64)), width=w,
                  height=h, strength=0.99)
        if "turbo" in model_id.lower():
            ik.update(num_inference_steps=8, guidance_scale=0.0)
        elif _is_dmd(model_id):
            ik.update(num_inference_steps=10, guidance_scale=DMD_CFG)
        elif _is_lightning(model_id):
            ik.update(num_inference_steps=10, guidance_scale=LIGHTNING_CFG)
        else:
            ik["num_inference_steps"] = max(int(ik.get("num_inference_steps") or 20), 30)
        steps = max(1, int(ik["num_inference_steps"] * 0.99))

        def on_step_end(pp: Any, i: int, t: Any, cb: Dict[str, Any]) -> Dict[str, Any]:
            if cancel.is_set():
                pp._interrupt = True
                return cb
            if drafts["on"]:
                try:
                    lat = captured.get("x0")
                    on_draft(i + 1, steps, _draft_jpeg(lat if lat is not None else cb["latents"], family))
                except Exception as exc:
                    drafts["on"] = False
                    log.info("drafts off for this edit: %s", exc)
            return cb

        ik["callback_on_step_end"] = on_step_end
        log.info("adding to a picture (%dx%d, region %s)", w, h, p.get("region"))
        seed = int(p.get("seed", -1))
        outs = []
        inp.scheduler.step = step_and_capture
        try:
            for n in range(ADD_CANDIDATES):  # one after the other: two at once may not fit an 8 GB card
                if cancel.is_set():
                    break
                ik["generator"] = torch.Generator(device="cpu").manual_seed(seed + n if seed >= 0 else
                                                                           int(time.time() * 1000 + n) % 2**31)
                with torch.inference_mode():
                    outs.append(inp(**ik).images[0])
        finally:
            inp.scheduler.step = original_step
            del inp
            self._unload_sync()  # same as edits: the next job loads the model fresh
        if cancel.is_set() or not outs:
            return {"ok": False, "error": "cancelled"}
        out = min(outs, key=lambda im: _edge_clipping(im, work, mask))
        painted = out.resize(crop.size, Image.LANCZOS)
        result = src.copy()
        result.paste(Image.composite(painted, crop, _added_mask(painted, crop, mask.resize(crop.size, Image.LANCZOS))),
                     box[:2])
        buf = io.BytesIO()
        result.save(buf, format="PNG")
        self.last_used = time.time()
        return {"ok": True, "png": buf.getvalue(), "width": result.width, "height": result.height,
                "elapsed_sec": round(time.time() - t0, 2), "steps": steps, "controlnet": False}

    async def generate(self, p: Dict[str, Any], emit: Callable[[Dict[str, Any]], Any], cancel: asyncio.Event) -> Dict[str, Any]:
        cfg = config.load()
        model_id = str(p.get("model_id") or "stabilityai/sdxl-turbo")
        allow_download = bool(cfg.get("allow_model_downloads"))
        if model_id not in cfg.get("image_models", []) and not allow_download:
            return {"ok": False, "error": f"The image model {model_id} isn't installed on this PC."}
        loop = asyncio.get_running_loop()
        stop = threading.Event()

        def on_draft(step: int, steps: int, jpeg: bytes) -> None:
            loop.call_soon_threadsafe(asyncio.ensure_future, emit({"event": "draft", "step": step, "steps": steps, "jpeg": jpeg}))

        async def watch_cancel() -> None:
            await cancel.wait()
            stop.set()

        watcher = asyncio.create_task(watch_cancel())
        try:
            return await asyncio.to_thread(self._locked, self._generate_sync, {**p, "model_id": model_id},
                                           allow_download, on_draft, stop)
        except Exception as exc:
            msg = str(exc)
            if "out of memory" in msg.lower():
                await asyncio.to_thread(self._locked, self._unload_sync)
                msg = "The GPU ran out of memory (is a game or another app using it?)."
            elif "local_files_only" in msg or "offline" in msg.lower() or "Cannot find" in msg:
                msg = f"The image model {model_id} isn't downloaded on this PC yet."
            return {"ok": False, "error": msg[:400]}
        finally:
            watcher.cancel()


image_engine = ImageEngine()
