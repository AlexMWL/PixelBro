"""CLI entry point for PixelBro Voice Node (`python -m pixelbro_voice`)."""

from __future__ import annotations

import argparse
import logging
import os
import sys

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

from . import __version__, auth, config
from .audio import AudioPlayer, VoiceActivityDetector, capture_utterance, list_audio_devices
from .engine import VoiceEngine
from .stt import FasterWhisperSTT
from .tts import KokoroTTS, MALE_VOICES, lang_for_voice


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    for noisy in ("httpx", "httpx2", "httpcore", "httpcore2", "huggingface_hub"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def cmd_pair(args: argparse.Namespace) -> int:
    data = auth.pair_device(
        code=args.code,
        server_url=args.server,
        device_name=args.name,
        verify_tls=not args.insecure,
    )
    dev = data.get("device") or {}
    print(f"Paired successfully!")
    print(f"  Device ID:   {dev.get('device_id')}")
    print(f"  Device Name: {dev.get('device_name')}")
    print(f"  Key-Bound:   {dev.get('key_bound')}")
    print(f"  Config:      {config.config_path()}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    cfg = config.load()
    if args.server:
        cfg["server_url"] = args.server
    if args.voice:
        cfg["tts_voice"] = args.voice
    if args.chat:
        cfg["context_ref"] = args.chat
    if args.stt_model:
        cfg["stt_model"] = args.stt_model
    if args.stt_device:
        cfg["stt_device"] = args.stt_device
    if args.barge_in:
        cfg["barge_in_enabled"] = True
    if args.insecure:
        cfg["verify_tls"] = False

    engine = VoiceEngine(cfg)
    engine.run_loop(trigger=args.trigger)
    return 0


def cmd_test_tts(args: argparse.Namespace) -> int:
    cfg = config.load()
    if args.voice:
        cfg["tts_voice"] = args.voice
    tts = KokoroTTS(cfg)
    player = AudioPlayer(output_device=cfg.get("output_device"))
    text = " ".join(args.text).strip() or "PixelBro voice node is online and ready."
    print(f"Synthesizing with Kokoro-82M ({tts.voice}): {text}")
    samples, sr = tts.synthesize(text)
    print(f"Playing {len(samples) / sr:.2f}s of audio @ {sr} Hz...")
    player.play(samples, sr)
    return 0


def cmd_test_mic(args: argparse.Namespace) -> int:
    cfg = config.load()
    if args.stt_model:
        cfg["stt_model"] = args.stt_model
    if args.stt_device:
        cfg["stt_device"] = args.stt_device
    vad = VoiceActivityDetector(
        sample_rate=int(cfg["sample_rate"]),
        threshold=float(cfg["vad_threshold"]),
        energy_threshold=float(cfg["energy_threshold"]),
    )
    player = AudioPlayer(output_device=cfg.get("output_device"))
    stt = FasterWhisperSTT(cfg)
    print(f"VAD backend: {vad.backend}. Speak after the chime...")
    player.chime("listen", enabled=bool(cfg.get("chimes_enabled", True)))
    audio = capture_utterance(
        vad,
        sample_rate=int(cfg["sample_rate"]),
        input_device=cfg.get("input_device"),
        silence_ms=int(cfg["silence_ms"]),
        start_timeout_sec=10.0,
    )
    if audio is None:
        print("No speech detected.")
        return 1
    print(f"Captured {len(audio) / float(cfg['sample_rate']):.2f}s of audio. Transcribing...")
    text = stt.transcribe(audio)
    print(f"Transcript: {text!r}")
    stt.close()
    return 0


def cmd_test_turn(args: argparse.Namespace) -> int:
    cfg = config.load()
    if args.server:
        cfg["server_url"] = args.server
    if args.chat:
        cfg["context_ref"] = args.chat
    if args.voice:
        cfg["tts_voice"] = args.voice
    if args.insecure:
        cfg["verify_tls"] = False

    engine = VoiceEngine(cfg)
    try:
        ctx = engine.client.check_session()
        if not ctx.get("authenticated"):
            print(f"Not authenticated against {engine.client.server_url}. Run `pair` first.", file=sys.stderr)
            return 1
        prompt = " ".join(args.text).strip() or "Hey PixelBro, give me a quick one-sentence voice check."
        print(f"Sending to {engine.client.server_url}: {prompt!r}")
        engine.run_text_turn(prompt, speak=not args.no_tts)
        return 0
    finally:
        engine.close()


def cmd_devices(_args: argparse.Namespace) -> int:
    print(list_audio_devices())
    return 0


def cmd_config(_args: argparse.Namespace) -> int:
    import json
    print(f"# {config.config_path()}")
    print(json.dumps(config.load(), indent=2))
    return 0


def cmd_voices(_args: argparse.Namespace) -> int:
    cur = config.load().get("tts_voice")
    print("Available Kokoro-82M male voices:\n")
    for name, (lang, desc) in MALE_VOICES.items():
        mark = "  <-- active" if name == cur else ""
        print(f"  {name:<12} ({lang})  {desc}{mark}")
    print("\nSwitch & test with:")
    print("  .\\pixelbro-voice set-voice am_michael --sample")
    print("  .\\pixelbro-voice set-voice bm_george --sample")
    return 0


def cmd_set_voice(args: argparse.Namespace) -> int:
    cfg = config.load()
    voice = args.voice.strip()
    cfg["tts_voice"] = voice
    cfg["tts_lang"] = lang_for_voice(voice, cfg.get("tts_lang") or "en-us")
    if args.speed is not None:
        cfg["tts_speed"] = float(args.speed)
    config.save(cfg)
    print(f"Saved voice: {cfg['tts_voice']} (lang={cfg['tts_lang']}, speed={cfg['tts_speed']})")
    if args.sample:
        tts = KokoroTTS(cfg)
        player = AudioPlayer(output_device=cfg.get("output_device"))
        sample_text = "PixelBro voice node is online. All systems are ready whenever you need me."
        samples, sr = tts.synthesize(sample_text)
        player.play(samples, sr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pixelbro_voice", description=f"PixelBro Voice & Edge Node v{__version__}")
    p.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("pair", help="Pair this voice node with PixelBro Brain using an 8-character code")
    sp.add_argument("--code", required=True, help="8-character verification code or guest code from PixelBro")
    sp.add_argument("--server", default=None, help="Brain URL (e.g. https://<your-domain>:6969)")
    sp.add_argument("--name", default=None, help="Device label shown in PixelBro")
    sp.add_argument("--insecure", action="store_true", help="Skip TLS certificate verification")
    sp.set_defaults(func=cmd_pair)

    sr = sub.add_parser("run", help="Run the voice loop (wake 'Hey bro'/'see ya', hands-free vad, or enter)")
    sr.add_argument("--trigger", choices=("wake", "vad", "enter"), default="wake", help="wake ('Hey bro'/'see ya'), vad, or enter")
    sr.add_argument("--server", default=None, help="Override Brain URL")
    sr.add_argument("--chat", default=None, help="Chat context_ref (default: 'voice', or 'chat-main')")
    sr.add_argument("--voice", default=None, help="Kokoro voice (e.g. am_michael, am_fenrir, bm_george)")
    sr.add_argument("--stt-model", default=None, help="Faster-Whisper model (e.g. small.en, base.en)")
    sr.add_argument("--stt-device", choices=("auto", "cuda", "cpu"), default=None, help="Whisper device")
    sr.add_argument("--barge-in", action="store_true", help="Allow interrupting PixelBro mid-sentence (best with headphones)")
    sr.add_argument("--insecure", action="store_true", help="Skip TLS certificate verification")
    sr.set_defaults(func=cmd_run)

    st = sub.add_parser("test-tts", help="Test local Kokoro-82M synthesis and speaker playback")
    st.add_argument("text", nargs="*", help="Text to speak")
    st.add_argument("--voice", default=None, help="Kokoro voice name")
    st.set_defaults(func=cmd_test_tts)

    sm = sub.add_parser("test-mic", help="Test mic capture, VAD auto-stop, and Faster-Whisper STT")
    sm.add_argument("--stt-model", default=None, help="Faster-Whisper model")
    sm.add_argument("--stt-device", choices=("auto", "cuda", "cpu"), default=None, help="Whisper device")
    sm.set_defaults(func=cmd_test_mic)

    sn = sub.add_parser("test-turn", help="Send a text turn to Brain /api/v1/assistant/turn and speak the reply")
    sn.add_argument("text", nargs="*", help="Prompt to send")
    sn.add_argument("--server", default=None, help="Override Brain URL")
    sn.add_argument("--chat", default=None, help="Chat context_ref")
    sn.add_argument("--voice", default=None, help="Kokoro voice name")
    sn.add_argument("--no-tts", action="store_true", help="Print streamed sentences without playing audio")
    sn.add_argument("--insecure", action="store_true", help="Skip TLS certificate verification")
    sn.set_defaults(func=cmd_test_turn)

    sd = sub.add_parser("devices", help="List available audio input/output devices")
    sd.set_defaults(func=cmd_devices)

    sc = sub.add_parser("config", help="Show active config path and contents")
    sc.set_defaults(func=cmd_config)

    sv = sub.add_parser("voices", help="List available male Kokoro-82M voices")
    sv.set_defaults(func=cmd_voices)

    ssv = sub.add_parser("set-voice", help="Set and save the Kokoro-82M voice in config.json")
    ssv.add_argument("voice", help="Voice name (e.g. am_michael, am_fenrir, am_onyx, bm_george)")
    ssv.add_argument("--speed", type=float, default=None, help="Optional speech speed (default: 1.0)")
    ssv.add_argument("--sample", action="store_true", help="Speak a sample line immediately")
    ssv.set_defaults(func=cmd_set_voice)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    _setup_logging(args.verbose)
    try:
        return int(args.func(args))
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
