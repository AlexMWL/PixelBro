"""
Runs `ltx-2-mlx` with a live draft of the clip on every denoising step, from the first step to the last.

Started with ltx-2-mlx's own Python (vendor/ltx-2-mlx/.venv), never imported by the server. The engine's
--stepwise-image-output-dir option decodes a short window of the in-progress prediction (its x0, so even step 1
shows the rough layout rather than noise) and writes it as an animated WebP. This launcher adjusts it per stage:
- stage 1 (half resolution, 8 steps): the full window passed on the command line (--stepwise-frames);
- stage 2 (full resolution, 3 steps): a short window (STAGE2_LATENT_FRAMES latent frames = 9 video frames). A full
  window at full resolution would need ~13 GB extra while the transformer is loaded, enough to get the process
  killed on a 32 GB Mac; 2 latent frames need about 2 GB.
The VAE decoder stays loaded from the first preview on (0.8 GB) and is reused by the final decode.
Every other argument goes to the normal CLI unchanged.
"""

import dataclasses

from ltx_pipelines_mlx import _base, cli
from ltx_pipelines_mlx.utils import stepwise
from ltx_pipelines_mlx.utils.stepwise import StepwisePreview

STAGE2_LATENT_FRAMES = 2
# The engine encodes drafts at WebP quality 90; 75 is about 40 % smaller with no visible loss at draft size
stepwise.ANIMATION_QUALITY = 75

_original_hook = _base.BasePipeline._stepwise_hook


def _per_stage_hook(self, latent_frames, latent_height, latent_width, *, stage=None):
    if self.stepwise is None:
        return None
    preview = self.stepwise
    if stage == 2:
        cfg = dataclasses.replace(preview.config, frames=min(preview.config.frames, STAGE2_LATENT_FRAMES))
        preview = StepwisePreview(cfg, verbose=preview.verbose)
    return preview.bind(
        latent_frames=latent_frames,
        latent_height=latent_height,
        latent_width=latent_width,
        decoder_block=self.video_decoder_block,
        patchifier=self.video_patchifier,
        stage=stage,
    )


_base.BasePipeline._stepwise_hook = _per_stage_hook

if __name__ == "__main__":
    cli.main()
