# PixelBro Voice & Edge Node (`legion_voice`) — Slice 1

Hands-free local voice node for the **Lenovo Legion 5 (RTX 5070 8GB)** talking natively to your **PixelBro Brain** (VPS) over HTTPS/Tailscale.

## Slice 1 Pipeline

```text
Lenovo Mic
  -> Silero VAD (auto-stops when you finish speaking)
  -> Faster-Whisper (small.en on RTX 5070 CUDA, auto-unloads after 5m idle, CPU fallback if gaming/rendering)
  -> POST /api/v1/assistant/turn (streaming NDJSON, native PixelBro P-256 ECDSA device auth)
  -> PixelBro Brain (VPS orchestrator + MacBook / Legion models, voice-mode concise formatting)
  -> Kokoro-82M (kokoro-onnx sentence-by-sentence streaming TTS, mic muted while speaking)
```

Voice turns go through the exact same orchestrator, memory/facts, tasks, heavy-job routing, and WebSocket hub as typed chats, so every open PixelBro web/iOS screen shows the conversation live in your **Voice** (`🎙️`) thread (or `chat-main` if you pass `--chat chat-main`).

## 1. Sync Brain Update to VPS (from your Mac)

Push just the updated backend files (without touching VPS media or the database) and restart:

```bash
rsync -a --chmod=Fu=rw,Fgo= backend/reply_policy.py backend/orchestrator.py backend/main.py root@<VPS_IP>:/opt/pixelbro/backend/
ssh root@<VPS_IP> 'chown pixelbro:pixelbro /opt/pixelbro/backend/reply_policy.py /opt/pixelbro/backend/orchestrator.py /opt/pixelbro/backend/main.py'
./pixelbro.sh server restart
```

## 2. Install on the Lenovo Legion (Windows)

Copy the `legion_voice` folder to your Legion and run in PowerShell:

```powershell
cd legion_voice
powershell -ExecutionPolicy Bypass -File install.ps1
```

## 3. Pair Once with PixelBro

Grab an 8-character verification code (or guest code) from PixelBro on your Mac, then run:

```powershell
.\run.ps1 pair --code XXXX-XXXX --server https://<your-domain>:6969
```

This generates an ECDSA P-256 device keypair stored locally in `%LOCALAPPDATA%\PixelBroVoice\device_key.pem` and binds it to PixelBro's Security Gate. Future sessions auto-renew via `/api/v1/auth/challenge` + `/api/v1/auth/key-login`.

> Make sure to sign the newly paired device into your profile (or grant permissions) in PixelBro **Settings → Devices** if you want it on your personal profile instead of Guest.

## 4. Verify Slice 1 Step-by-Step

```powershell
# 1. Check audio devices
.\run.ps1 devices

# 2. Verify Kokoro-82M local TTS
.\run.ps1 test-tts "PixelBro voice node is online and ready."

# 3. Verify Mic + Silero VAD + Faster-Whisper STT
.\run.ps1 test-mic

# 4. Verify Brain /api/v1/assistant/turn streaming + TTS
.\run.ps1 test-turn "Hey PixelBro, give me a quick voice check."

# 5. Start interactive Slice 1 loop (press Enter to talk, auto-stops on silence)
.\run.ps1 run

# Optional: continuous hands-free VAD mode (before Slice 2 wake-word is added)
.\run.ps1 run --trigger vad
```

## Configuration

Settings live in `%LOCALAPPDATA%\PixelBroVoice\config.json` (`.\run.ps1 config` prints it). Useful knobs:

- `tts_voice`: Kokoro-82M voice (`af_heart`, `af_bella`, `am_michael`, `am_adam`, `bf_emma`, `bm_george`)
- `tts_speed`: speech speed multiplier (default `1.05`)
- `stt_model`: `small.en` (fast on RTX 5070) or `base.en`
- `stt_idle_unload_sec`: seconds before unloading Whisper from VRAM (default `300`)
- `context_ref`: `"voice"` (dedicated locked `🎙️ Voice` thread) or `"chat-main"`
- `respect_worker_gpu`: when `true`, checks local `legion_worker` (`http://127.0.0.1:6970/api/status`) and uses CPU `int8` for STT if you paused the worker for gaming or it's mid-render.
