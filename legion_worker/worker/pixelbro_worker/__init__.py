"""PixelBro Worker: lets a Windows PC with an NVIDIA GPU take generation jobs from PixelBro on the Mac.

It runs on the PC as a small HTTPS service (pinned self-signed certificate + pairing code) and does:
- images with Stable Diffusion XL (diffusers, CUDA), including edits of a picture the Mac sends (ControlNet);
- songs and movie scores with ACE-Step 1.5 (its own REST server, started on demand, localhost only);
- text with Ollama (coding, deep reasoning, chat while the Mac is busy), proxied so Ollama itself is never exposed.
Only one of them holds the GPU at a time; the others are unloaded first (an 8 GB card can't hold them together).
New code arrives as updates signed on the Mac and checked against a key pinned by the installer (update.py).
"""

__version__ = "1.9.3"
