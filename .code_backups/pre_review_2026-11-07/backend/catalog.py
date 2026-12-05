"""
Curated Model Catalog & Hardware Optimization Profiles for:
2021 MacBook Pro — Apple M1 Pro (32GB Unified Memory, 200 GB/s Memory Bandwidth)
Includes insights and flags from the llama.cpp MoE & KV-Cache Quantization methodology.
"""

from typing import Dict, List, Any

HARDWARE_SPEC = {
    "device": "MacBook Pro (2021)",
    "chip": "Apple M1 Pro",
    "total_unified_memory_gb": 32,
    "default_metal_wired_limit_gb": 24.0,
    "memory_bandwidth_gbs": 200,
    "architecture_notes": (
        "Your M1 Pro has 32GB of Unified Memory shared between the 10-core CPU and 16-core GPU "
        "at 200 GB/s bandwidth. Unlike the 8GB Windows laptop in the XDA article (which is bottlenecked "
        "by a tiny 8GB PCIe VRAM buffer), macOS allows Metal to allocate up to ~24GB (75%) of Unified Memory "
        "directly to the GPU out of the box (and up to 28GB via `sudo sysctl iogpu.wired_limit_mb=28672`). "
        "However, the two core techniques from the article are still game-changers on your M1 Pro:\n"
        "1. Mixture-of-Experts (MoE) Models (like Qwen3-30B-A3B / Qwen3.6-35B-A3B): Only ~3B parameters "
        "are active per token out of 30B-35B total. Because LLM speed on Apple Silicon is 100% bound by "
        "200 GB/s memory bandwidth, an MoE model gives you 30B+ class intelligence at the speed of a 3B model (35-50+ tok/s)!\n"
        "2. 8-bit KV Cache Quantization (`-ctk q8_0 -ctv q8_0` in llama.cpp or `OLLAMA_KV_CACHE_TYPE=q8_0`): "
        "Cuts context memory usage in half with virtually zero quality loss, letting you run 32K+ context windows "
        "and fit 30B-35B models comfortably alongside macOS."
    ),
}

RECOMMENDED_MODELS: Dict[str, List[Dict[str, Any]]] = {
    "main": [
        {
            "id": "qwen2.5:7b-instruct",
            "name": "Qwen 2.5 7B Instruct (Q4_K_M)",
            "backend": "ollama",
            "size_gb": 4.7,
            "active_params": "7B Dense",
            "speed_estimate": "~38 tok/s",
            "recommended": True,
            "badge": "BEST DAILY DRIVER",
            "description": (
                "Fast, razor-sharp instruction following and JSON routing. Uses only ~5GB of Unified Memory, "
                "leaving 27GB free for macOS and instant prompt translation before unloading for heavy specialists."
            ),
            "llama_cpp_flags": "-ngl 99 -ctk q8_0 -ctv q8_0",
        },
        {
            "id": "qwen3:30b-a3b",
            "name": "Qwen3 30B-A3B MoE (Article Class MoE)",
            "backend": "ollama",
            "size_gb": 17.5,
            "active_params": "30B Total / 3B Active",
            "speed_estimate": "~35-45 tok/s",
            "recommended": True,
            "badge": "ARTICLE MoE PICK",
            "description": (
                "The exact MoE architecture featured in your PDF! 30B total parameters with only 3B active per token. "
                "Delivers frontier-grade orchestration and conversation at blistering speeds on M1 Pro 32GB."
            ),
            "llama_cpp_flags": "-ngl 99 --n-cpu-moe 12 -ctk q8_0 -ctv q8_0",
        },
        {
            "id": "llama3.2:3b",
            "name": "Llama 3.2 3B Instruct",
            "backend": "ollama",
            "size_gb": 2.0,
            "active_params": "3B Dense",
            "speed_estimate": "~65 tok/s",
            "recommended": False,
            "badge": "ULTRA LIGHTWEIGHT",
            "description": (
                "Tiny 2.0GB footprint. Loads and unloads in under 0.4 seconds. Ideal if you want PixelBro to use "
                "almost zero memory while standing by."
            ),
            "llama_cpp_flags": "-ngl 99 -ctk q8_0 -ctv q8_0",
        },
        {
            "id": "gemma3:12b",
            "name": "Gemma 3 12B Instruct",
            "backend": "ollama",
            "size_gb": 8.1,
            "active_params": "12B Dense",
            "speed_estimate": "~24 tok/s",
            "recommended": False,
            "badge": "GREAT PERSONALITY",
            "description": (
                "Strong conversational nuance and natural PixelBro-style wit while staying under 9GB RAM."
            ),
            "llama_cpp_flags": "-ngl 99 -ctk q8_0 -ctv q8_0",
        },
    ],
    "coding": [
        {
            "id": "qwen2.5-coder:32b",
            "name": "Qwen 2.5 Coder 32B Instruct (Q4_K_M)",
            "backend": "ollama",
            "size_gb": 19.8,
            "active_params": "32B Dense",
            "speed_estimate": "~11-14 tok/s",
            "recommended": True,
            "badge": "HEAVYWEIGHT CODER",
            "description": (
                "State-of-the-art local coding model that rivals cloud models. Requires ~20GB RAM—which is why "
                "PixelBro unloads the Main Model first, hands the translated spec to this 32B powerhouse, and swaps back after!"
            ),
            "llama_cpp_flags": "-ngl 99 -ctk q8_0 -ctv q8_0",
        },
        {
            "id": "qwen2.5-coder:14b",
            "name": "Qwen 2.5 Coder 14B Instruct (Q4_K_M)",
            "backend": "ollama",
            "size_gb": 9.0,
            "active_params": "14B Dense",
            "speed_estimate": "~23 tok/s",
            "recommended": True,
            "badge": "FAST & SMART",
            "description": (
                "The sweet spot between speed and deep software engineering skill on a 32GB M1 Pro. Generates full "
                "multi-file apps at >20 tokens/sec."
            ),
            "llama_cpp_flags": "-ngl 99 -ctk q8_0 -ctv q8_0",
        },
        {
            "id": "qwen3:30b-a3b",
            "name": "Qwen3 30B-A3B MoE (Coding + Reasoning)",
            "backend": "ollama",
            "size_gb": 17.5,
            "active_params": "30B Total / 3B Active",
            "speed_estimate": "~35-45 tok/s",
            "recommended": False,
            "badge": "FASTEST 30B+",
            "description": (
                "Uses MoE sparsity to write code 3x faster than a dense 32B model while fitting inside 18GB."
            ),
            "llama_cpp_flags": "-ngl 99 --n-cpu-moe 16 -ctk q8_0 -ctv q8_0",
        },
        {
            "id": "deepseek-coder-v2:16b",
            "name": "DeepSeek Coder V2 Lite 16B (MoE)",
            "backend": "ollama",
            "size_gb": 8.9,
            "active_params": "16B Total / 2.4B Active",
            "speed_estimate": "~42 tok/s",
            "recommended": False,
            "badge": "COMPACT MoE CODER",
            "description": (
                "Another Mixture-of-Experts coder with only 2.4B active parameters per token. Extremely fast on M1 Pro."
            ),
            "llama_cpp_flags": "-ngl 99 --n-cpu-moe 8 -ctk q8_0 -ctv q8_0",
        },
    ],
    "reasoning": [
        {
            "id": "deepseek-r1:14b",
            "name": "DeepSeek-R1 Distill Qwen 14B",
            "backend": "ollama",
            "size_gb": 9.0,
            "active_params": "14B Chain-of-Thought",
            "speed_estimate": "~22 tok/s",
            "recommended": True,
            "badge": "BEST REASONER",
            "description": (
                "Dedicated chain-of-thought specialist for complex math, logic puzzles, architecture planning, and deep debugging."
            ),
            "llama_cpp_flags": "-ngl 99 -ctk q8_0 -ctv q8_0",
        },
        {
            "id": "deepseek-r1:32b",
            "name": "DeepSeek-R1 Distill Qwen 32B",
            "backend": "ollama",
            "size_gb": 19.8,
            "active_params": "32B Chain-of-Thought",
            "speed_estimate": "~11 tok/s",
            "recommended": False,
            "badge": "MAX INTELLIGENCE",
            "description": (
                "Maximum local reasoning power that fits in 32GB Unified Memory when the Main Model is unloaded."
            ),
            "llama_cpp_flags": "-ngl 99 -ctk q8_0 -ctv q8_0",
        },
    ],
    "diffusion": [
        {
            "id": "stabilityai/sdxl-turbo",
            "name": "SDXL-Turbo (Apple Metal MPS 1-4 Step)",
            "backend": "diffusion_mps",
            "size_gb": 6.8,
            "active_params": "2.6B UNet (FP16 MPS)",
            "speed_estimate": "~3-5 sec / image",
            "recommended": True,
            "badge": "FASTEST METAL DIFFUSION",
            "description": (
                "Adversarially distilled SDXL model that generates crisp images in just 2-4 steps on Apple M1 Pro Metal GPU, "
                "then unloads completely from Unified Memory."
            ),
            "llama_cpp_flags": "steps=4, guidance_scale=0.0, precision=fp16",
        },
        {
            "id": "stable-diffusion-v1-5/stable-diffusion-v1-5",  # moved from runwayml/ in 2024
            "name": "Stable Diffusion 1.5 (Metal MPS FP16)",
            "backend": "diffusion_mps",
            "size_gb": 2.6,  # the fp16 safetensors PixelBro downloads
            "active_params": "860M UNet (FP16 MPS)",
            "speed_estimate": "~6-9 sec / image",
            "recommended": False,
            "badge": "LIGHTWEIGHT MPS",
            "description": (
                "Compact 2.6GB download and reliable compatibility on macOS PyTorch MPS."
            ),
            "llama_cpp_flags": "steps=20, guidance_scale=7.5, precision=fp16",
        },
        {
            "id": "pixelbro-blueprint-synth",
            "name": "PixelBro Cyber-Synth Blueprint Renderer (Zero-Download Built-In)",
            "backend": "builtin_synth",
            "size_gb": 0.1,
            "active_params": "Procedural Vector/Raster Engine",
            "speed_estimate": "~0.3 sec / image",
            "recommended": True,
            "badge": "INSTANT READY",
            "description": (
                "Built-in procedural image synthesizer that works immediately without downloading 7GB of HuggingFace weights. "
                "Great for testing the prompt translation & model unload/reload pipeline right away!"
            ),
            "llama_cpp_flags": "resolution=1024x1024",
        },
    ],
}


# Standby chat covers other devices while a heavy task has the main model unloaded, so only small models fit.
RECOMMENDED_MODELS["standby"] = [
    dict(
        next(m for m in RECOMMENDED_MODELS["main"] if m["id"] == "qwen2.5:7b-instruct"),
        badge="BEST FIT",
        description="Small enough to stay loaded next to a song or image job, and still a capable chat partner.",
    ),
    dict(
        next(m for m in RECOMMENDED_MODELS["main"] if m["id"] == "llama3.2:3b"),
        badge="SMALLEST",
        description="Uses about 2 GB, so it fits even beside the largest specialists. Answers are simpler.",
    ),
]

# Music runs on ACE-Step 1.5 (its own runtime, not Ollama). Sizes are the DiT model folder only.
RECOMMENDED_MODELS["music"] = [
    {
        "id": "acestep-v15-turbo",
        "name": "ACE-Step 1.5 Turbo",
        "backend": "ace_step",
        "size_gb": 4.5,
        "active_params": "DiT + 1.7B lyric LM",
        "speed_estimate": "Fast",
        "recommended": True,
        "badge": "INSTALLED",
        "description": "Quick songs with sung lyrics. The model already installed with PixelBro.",
        "llama_cpp_flags": "",
    },
    {
        "id": "acestep-v15-sft",
        "name": "ACE-Step 1.5 SFT",
        "backend": "ace_step",
        "size_gb": 4.5,  # estimate: same DiT size as Turbo; used for download progress
        "active_params": "DiT + 1.7B lyric LM",
        "speed_estimate": "Slower, higher quality",
        "recommended": False,
        "badge": "HIGHER QUALITY",
        "description": "Better vocals and arrangement, slower to generate.",
        "llama_cpp_flags": "",
    },
]


# Video: LTX-2.3 int4 through the MLX port (vendor/ltx-2-mlx). Size = the distilled-pipeline files we
# download (20.4 GB) + the Gemma 3 12B 4-bit text encoder (8.1 GB).
RECOMMENDED_MODELS["video"] = [
    {
        "id": "ltx-2.3-mlx-q4",
        "name": "LTX-2.3 (int4, MLX)",
        "backend": "ltx_mlx",
        "size_gb": 28.5,
        "active_params": "22B DiT (4-bit) + Gemma 3 12B text encoder",
        "speed_estimate": "Minutes per clip",
        "recommended": True,
        "badge": "WITH SOUND",
        "description": "Short clips with matching stereo audio, rendered on the Apple GPU. Lightricks LTX-2 Community License.",
        "llama_cpp_flags": "",
    },
]
