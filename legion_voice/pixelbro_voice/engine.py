"""Core voice turn loop for PixelBro Voice Node (Slice 1).

Pipeline:
  trigger (Enter or continuous VAD; Slice 2 plugs in openWakeWord here)
    -> listen chime
    -> mic capture + Silero VAD (auto-stops when you finish speaking)
    -> Faster-Whisper local STT (RTX 5070 CUDA / CPU fallback)
    -> streaming POST /api/v1/assistant/turn to PixelBro Brain
    -> Kokoro-82M sentence-by-sentence streaming TTS playback (mic muted while speaking)
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, Optional

from .audio import AudioPlayer, VoiceActivityDetector, capture_utterance
from .client import PixelBroClient
from .stt import FasterWhisperSTT
from .tts import KokoroTTS, StreamingSpeaker
from .wake import BargeInMonitor, DEFAULT_SLEEP_PHRASES, DEFAULT_WAKE_PHRASES, is_self_echo, match_sleep_phrase, match_wake_phrase

POST_SPEECH_COOLDOWN_SEC = 0.75

log = logging.getLogger("pixelbro_voice.engine")


class VoiceEngine:
    def __init__(self, cfg: Dict[str, Any]) -> None:
        self.cfg = cfg
        self.client = PixelBroClient(cfg)
        self.player = AudioPlayer(output_device=cfg.get("output_device"))
        self.vad = VoiceActivityDetector(
            sample_rate=int(cfg.get("sample_rate") or 16000),
            threshold=float(cfg.get("vad_threshold") or 0.5),
            energy_threshold=float(cfg.get("energy_threshold") or 0.015),
        )
        self.stt = FasterWhisperSTT(cfg)
        self.tts = KokoroTTS(cfg)
        self.barge_in_mon = BargeInMonitor(
            sample_rate=int(cfg.get("sample_rate") or 16000),
            input_device=cfg.get("input_device"),
        )
        self.barge_in_enabled = bool(cfg.get("barge_in_enabled", False))
        self.wake_phrases = tuple(cfg.get("wake_phrases") or DEFAULT_WAKE_PHRASES)
        self.sleep_phrases = tuple(cfg.get("sleep_phrases") or DEFAULT_SLEEP_PHRASES)
        self._acks: Dict[str, Any] = {}
        self._last_spoken_text: str = ""
        self._last_spoken_was_ack: bool = False
        self._last_spoke_at: float = 0.0
        self.stop_event = threading.Event()
        self._chimes = bool(cfg.get("chimes_enabled", True))

    def close(self) -> None:
        self.stop_event.set()
        self.barge_in_mon.stop()
        self.player.stop()
        self.stt.close()
        self.client.close()

    def warmup(self) -> None:
        """Verifies Brain auth, kicks off Brain Ollama KV pre-warm, and preloads Kokoro-82M +
        Faster-Whisper in parallel so the very first turn feels instant."""
        ctx = self.client.check_session()
        if not ctx.get("authenticated"):
            raise RuntimeError(
                f"Not authenticated against {self.client.server_url}. "
                "Pair first with: python -m pixelbro_voice pair --code <8-CHAR-CODE>"
            )
        who = (ctx.get("active_profile") or {}).get("display_name") or ctx.get("device_name") or "Authenticated"
        log.info("Connected to PixelBro Brain (%s) as %s.", self.client.server_url, who)
        # Fire Brain KV cache warm-up + local STT/TTS preloads concurrently
        warm_t = threading.Thread(target=self.client.warm, daemon=True, name="brain-warm")
        stt_t = threading.Thread(target=self.stt.warmup, daemon=True, name="stt-warm")
        warm_t.start()
        stt_t.start()
        self.tts.ensure_loaded()
        try:
            self._acks["wake"] = self.tts.synthesize("Yeah?")
            self._acks["sleep"] = self.tts.synthesize("See ya.")
        except Exception:
            pass
        stt_t.join(timeout=30.0)
        warm_t.join(timeout=3.0)

    def _play_ack(self, key: str) -> None:
        clip = self._acks.get(key)
        if clip and len(clip[0]) > 0:
            self.player.clear_abort()
            self.player.play(clip[0], clip[1], mark_speaking=True)
            self._last_spoken_text = "Yeah?" if key == "wake" else "See ya."
            self._last_spoken_was_ack = True
            self._last_spoke_at = time.monotonic()

    def run_text_turn(self, text: str, speak: bool = True) -> Dict[str, Any]:
        """Sends `text` to `/api/v1/assistant/turn` and speaks each sentence live as it streams back."""
        clean = (text or "").strip()
        if not clean:
            return {"ok": False, "spoken": ""}

        speaker: Optional[StreamingSpeaker] = None
        barged_in = threading.Event()
        if speak:
            speaker = StreamingSpeaker(self.tts, self.player)
            speaker.start()

        def _on_barge() -> None:
            barged_in.set()
            print("[barge-in] Interrupted.", flush=True)
            if speaker:
                speaker.abort()

        barge_started = False
        t0 = time.monotonic()
        first_sentence_at: Optional[float] = None
        done_event: Dict[str, Any] = {}
        spoken_parts = []
        try:
            for ev in self.client.stream_turn(clean):
                if barged_in.is_set():
                    break
                ev_type = ev.get("type")
                if ev_type == "sentence":
                    sent = str(ev.get("text") or "").strip()
                    if sent:
                        spoken_parts.append(sent)
                        if first_sentence_at is None:
                            first_sentence_at = time.monotonic() - t0
                            log.info("First spoken sentence in %.2fs.", first_sentence_at)
                            if speak and self.barge_in_enabled and not barge_started:
                                barge_started = True
                                self.barge_in_mon.start(_on_barge)
                        print(f"PixelBro: {sent}", flush=True)
                        if speaker:
                            speaker.enqueue(sent)
                elif ev_type == "accepted":
                    spoken = str(ev.get("spoken") or "").strip()
                    if spoken:
                        spoken_parts.append(spoken)
                        print(f"PixelBro: {spoken}", flush=True)
                        if speaker:
                            speaker.enqueue(spoken)
                elif ev_type == "abort":
                    # Mid-stream handoff (e.g. main model redirected to image generation)
                    spoken_parts.clear()
                    if speaker:
                        speaker.abort()
                        speaker = StreamingSpeaker(self.tts, self.player)
                        speaker.start()
                elif ev_type == "error":
                    detail = str(ev.get("detail") or "Something went wrong.")
                    log.error("Turn error from Brain: %s", detail)
                    print(f"[error] {detail}", flush=True)
                    if speaker:
                        speaker.enqueue("Sorry, I hit a snag reaching PixelBro.")
                elif ev_type == "done":
                    done_event = ev
        finally:
            if speaker:
                speaker.finish()
            self.barge_in_mon.stop()
            if speak and (spoken_parts or done_event.get("spoken")):
                self._last_spoken_text = " ".join(spoken_parts).strip() or str(done_event.get("spoken") or "")
                self._last_spoken_was_ack = False
                self._last_spoke_at = time.monotonic()
        done_event["interrupted"] = barged_in.is_set()
        return done_event

    def listen_and_transcribe(self, *, play_chime: bool = True, start_timeout_sec: float = 10.0) -> str:
        """Waits until playback + speaker echo cooldown finish, optionally plays the listening chime,
        captures speech via VAD, and transcribes locally with Faster-Whisper."""
        while not self.stop_event.is_set():
            if self.player.is_speaking.is_set():
                time.sleep(0.05)
                continue
            since_end = time.monotonic() - max(self._last_spoke_at, getattr(self.player, "last_spoke_ended_at", 0.0))
            if since_end < POST_SPEECH_COOLDOWN_SEC:
                time.sleep(min(0.05, POST_SPEECH_COOLDOWN_SEC - since_end))
                continue
            break

        if play_chime:
            self.player.chime("listen", enabled=self._chimes)
            time.sleep(0.08)  # tiny gap so the chime tail isn't captured by the mic

        audio = capture_utterance(
            self.vad,
            sample_rate=int(self.cfg.get("sample_rate") or 16000),
            input_device=self.cfg.get("input_device"),
            silence_ms=int(self.cfg.get("silence_ms") or 850),
            pre_roll_ms=int(self.cfg.get("pre_roll_ms") or 320),
            min_speech_ms=int(self.cfg.get("min_speech_ms") or 250),
            max_record_sec=float(self.cfg.get("max_record_sec") or 25.0),
            start_timeout_sec=start_timeout_sec,
            stop_event=self.stop_event,
        )
        if audio is None:
            return ""
        # Non-blocking end-of-speech tick so STT starts immediately at t=0ms
        if play_chime and self._chimes:
            threading.Thread(target=self.player.chime, args=("done", True), daemon=True).start()
        return self.stt.transcribe(audio)

    def run_loop(self, trigger: str = "wake") -> None:
        """Runs the interactive voice loop:
        - `wake`: Say 'Hey bro' to start hands-free conversation (or 'Hey bro, <question>' in one shot),
                  and say 'see ya' to return to wake standby (Slice 2 default).
        - `vad`: continuous hands-free VAD listening (say 'see ya' to pause/exit).
        - `enter`: press Enter to start listening, auto-stops on silence.
        """
        self.warmup()
        print("", flush=True)
        print(f"PixelBro Voice Node ready (VAD={self.vad.backend}, STT={self.stt.model_size}, TTS=Kokoro/{self.tts.voice})", flush=True)
        print(f"Brain: {self.client.server_url}  |  Chat: {self.client.context_ref}", flush=True)

        if trigger == "enter":
            print("Press Enter and speak (type text + Enter to skip mic, or 'q' to quit).", flush=True)
        elif trigger == "vad":
            print('Continuous hands-free mode active. Speak anytime — say "see ya" to stop (Ctrl+C to quit).', flush=True)
        else:
            print('Wake mode armed. Say "Hey bro" to start hands-free voice, and "see ya" to stop (Ctrl+C to quit).', flush=True)

        handsfree = trigger == "vad"
        try:
            while not self.stop_event.is_set():
                if trigger == "enter":
                    try:
                        typed = input("\n[Enter to talk | type message | q to quit] > ").strip()
                    except EOFError:
                        break
                    if typed.lower() in ("q", "quit", "exit"):
                        break
                    if typed:
                        transcript = typed
                    else:
                        print("Listening...", flush=True)
                        transcript = self.listen_and_transcribe(play_chime=True, start_timeout_sec=10.0)
                        if not transcript:
                            print("(no speech detected)", flush=True)
                            continue
                        print(f"You: {transcript}", flush=True)
                    self.run_text_turn(transcript, speak=True)
                elif handsfree:
                    transcript = self.listen_and_transcribe(play_chime=False, start_timeout_sec=3600.0)
                    if not transcript:
                        continue
                    elapsed_since_spoke = time.monotonic() - self._last_spoke_at
                    if is_self_echo(transcript, self._last_spoken_text, elapsed_since_spoke, last_was_ack=self._last_spoken_was_ack):
                        log.info("Ignored self-echo: %r", transcript)
                        continue
                    if match_sleep_phrase(transcript, self.sleep_phrases):
                        print(f'\n[sleep] "{transcript}" -> returning to wake standby.', flush=True)
                        self._play_ack("sleep")
                        if trigger == "vad":
                            break
                        handsfree = False
                        time.sleep(0.2)
                        continue
                    woke, rem = match_wake_phrase(transcript, self.wake_phrases)
                    if woke:
                        if not rem:
                            self._play_ack("wake")
                            continue
                        transcript = rem
                    print(f"\nYou: {transcript}", flush=True)
                    res = self.run_text_turn(transcript, speak=True)
                    time.sleep(0.05 if res.get("interrupted") else 0.15)
                else:
                    # Wake standby: listen for "Hey bro"
                    transcript = self.listen_and_transcribe(play_chime=False, start_timeout_sec=3600.0)
                    if not transcript:
                        continue
                    woke, rem = match_wake_phrase(transcript, self.wake_phrases)
                    if not woke:
                        continue
                    handsfree = True
                    print(f'\n[wake] "{transcript}" -> hands-free active (say "see ya" to stop).', flush=True)
                    self.player.chime("listen", enabled=self._chimes)
                    if rem:
                        print(f"You: {rem}", flush=True)
                        res = self.run_text_turn(rem, speak=True)
                        time.sleep(0.05 if res.get("interrupted") else 0.15)
                    else:
                        self._play_ack("wake")
                        time.sleep(0.10)
        except KeyboardInterrupt:
            print("\nStopping PixelBro Voice Node...", flush=True)
        finally:
            self.close()
