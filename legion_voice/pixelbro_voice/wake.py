"""Wake-word ("Hey bro"), sleep-phrase ("see ya"), and voice barge-in helpers for Slice 2.

Uses Silero-ONNX VAD (CPU, <1% load) + Faster-Whisper (RTX 5070 CUDA, invoked only when
speech is detected) so custom phrases like "Hey bro" work out of the box with zero custom
wake-model training and support one-shot wake + command ("Hey bro, what's on my screen?").
"""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Callable, Iterable, Optional, Tuple

import numpy as np

log = logging.getLogger("pixelbro_voice.wake")

DEFAULT_WAKE_PHRASES = (
    "hey bro",
    "hey pixelbro",
    "hey pixel bro",
    "wake up bro",
    "wake up pixelbro",
    "wake up pixel bro",
)

DEFAULT_SLEEP_PHRASES = (
    "see ya",
    "see you",
    "cya",
    "c ya",
    "see ya later",
    "see you later",
    "see ya bro",
    "see you bro",
    "bye bro",
    "goodbye bro",
    "goodbye pixelbro",
    "stop listening",
    "go to sleep",
)


def _norm(text: str) -> str:
    s = (text or "").lower().strip()
    s = re.sub(r"[\"'`]+", "", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def match_wake_phrase(
    text: str,
    phrases: Iterable[str] = DEFAULT_WAKE_PHRASES,
) -> Tuple[bool, str]:
    """Checks if `text` starts with (or consists of) a wake phrase like 'Hey bro'.
    Returns `(matched, remainder)` where `remainder` is any command spoken in the same breath
    (e.g. 'Hey bro, what is on my screen?' -> `(True, 'what is on my screen?')`).
    """
    raw = (text or "").strip()
    if not raw:
        return False, ""
    norm = _norm(raw)
    if not norm:
        return False, ""

    # Sort longest-first so "hey pixel bro" matches before "hey bro"
    ordered = sorted({_norm(p) for p in phrases if _norm(p)}, key=len, reverse=True)
    for phrase in ordered:
        if norm == phrase:
            return True, ""
        if norm.startswith(phrase + " "):
            # Strip the matching prefix words from the original text while preserving punctuation
            words_n = len(phrase.split())
            m = re.match(r"^\W*(?:\w+\W+){" + str(words_n) + r"}(.*)$", raw, re.S)
            remainder = (m.group(1) if m else norm[len(phrase):]).lstrip(" ,.!?;:-").strip()
            return True, remainder
    return False, ""


def match_sleep_phrase(
    text: str,
    phrases: Iterable[str] = DEFAULT_SLEEP_PHRASES,
) -> bool:
    """Returns True if `text` is a short farewell / stop-handsfree phrase like 'see ya'."""
    norm = _norm(text)
    if not norm:
        return False
    words = norm.split()
    if len(words) > 7:
        return False
    ordered = sorted({_norm(p) for p in phrases if _norm(p)}, key=len, reverse=True)
    for phrase in ordered:
        if norm == phrase or norm.startswith(phrase + " ") or norm.endswith(" " + phrase):
            return True
    return False


_SAFE_SHORT_USER_WORDS = frozenset({
    "yes", "yeah", "yep", "yup", "no", "nope", "nah", "ok", "okay", "sure",
    "thanks", "thank", "cool", "nice", "great", "awesome", "stop", "wait",
    "what", "why", "how", "who", "where", "when", "really", "actually", "hey",
})
_ECHO_STOPWORDS = frozenset({
    "a", "an", "the", "i", "im", "you", "your", "it", "its", "is", "are", "was",
    "to", "of", "in", "on", "at", "for", "and", "or", "but", "so", "that", "this",
    "be", "do", "can", "my", "me", "we",
})


def is_self_echo(
    transcript: str,
    last_spoken: str,
    elapsed_sec: float,
    *,
    last_was_ack: bool = False,
) -> bool:
    """Detects when the microphone picked up PixelBro's own spoken output from speakers/echo.
    Never blocks intentional sleep phrases ('see ya') or short natural user replies ('yes', 'ok')."""
    if not transcript or not last_spoken or elapsed_sec > 6.0:
        return False
    if match_sleep_phrase(transcript):
        return False
    t_norm = _norm(transcript)
    s_norm = _norm(last_spoken)
    if not t_norm or not s_norm:
        return False
    t_words = t_norm.split()
    s_words = s_norm.split()
    if not t_words or not s_words:
        return False

    # Right after the tiny "Yeah?" wake ack, suppress the mic echoing "yeah" within 1.4s
    if last_was_ack and elapsed_sec <= 1.4 and t_norm == s_norm:
        return True

    # Never suppress genuine 1-word user confirmations ("yes", "no", "okay", "thanks", "why", ...)
    if len(t_words) == 1 and t_words[0] in _SAFE_SHORT_USER_WORDS:
        return False
    if len(t_words) == 2 and all(w in _SAFE_SHORT_USER_WORDS for w in t_words):
        return False

    # 1. Direct contiguous phrase match (>= 2 words) inside PixelBro's own just-spoken reply
    if len(t_words) >= 2 and f" {t_norm} " in f" {s_norm} ":
        return True

    # 2. Tail-end echo within 2.5s (last 4 words of PixelBro's sentence)
    if len(t_words) <= 2 and elapsed_sec <= 2.5:
        tail = set(s_words[-4:])
        if all(w in tail for w in t_words):
            return True

    # 3. High word overlap (>= 3 words) with PixelBro's just-spoken reply
    if len(t_words) >= 3:
        s_set = set(s_words)
        all_overlap = sum(1 for w in t_words if w in s_set) / len(t_words)
        if all_overlap >= 0.60:
            return True
        content_t = [w for w in t_words if w not in _ECHO_STOPWORDS]
        if len(content_t) >= 2:
            content_overlap = sum(1 for w in content_t if w in s_set) / len(content_t)
            if content_overlap >= 0.65:
                return True

    return False


class BargeInMonitor:
    """Optional background mic monitor active ONLY while PixelBro is speaking (when enabled).
    Triggers `on_barge_in()` if sustained human speech exceeds both Silero VAD and a high RMS
    gate (~320 ms), immediately cutting off TTS playback so you can interrupt mid-sentence.
    Recommended with headphones or a directional mic to avoid speaker echo self-triggering.
    """

    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        input_device: Optional[Any] = None,
        rms_threshold: float = 0.045,
        vad_threshold: float = 0.78,
        sustain_ms: int = 320,
    ) -> None:
        self.sample_rate = sample_rate
        self.input_device = input_device
        self.rms_threshold = float(rms_threshold)
        self.vad_threshold = float(vad_threshold)
        self.sustain_ms = int(sustain_ms)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self, on_barge_in: Callable[[], None]) -> None:
        self.stop()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, args=(on_barge_in,), daemon=True, name="barge-in-mon")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.5)
        self._thread = None

    def _run(self, on_barge_in: Callable[[], None]) -> None:
        try:
            import sounddevice as sd
            from .audio import VAD_FRAME_SAMPLES, VoiceActivityDetector
        except Exception:
            return

        vad = VoiceActivityDetector(
            sample_rate=self.sample_rate,
            threshold=self.vad_threshold,
            energy_threshold=self.rms_threshold,
        )
        frame_samples = VAD_FRAME_SAMPLES if self.sample_rate == 16000 else int(self.sample_rate * 0.032)
        frame_ms = (frame_samples / float(self.sample_rate)) * 1000.0
        needed = max(4, int(round(self.sustain_ms / frame_ms)))
        # Grace delay so the very start of playback doesn't trigger
        grace_until = time.monotonic() + 0.35
        hits = 0

        def callback(indata: np.ndarray, _frames: int, _t: Any, _status: Any) -> None:
            nonlocal hits
            if self._stop.is_set() or time.monotonic() < grace_until:
                return
            frame = indata[:, 0]
            if len(frame) != frame_samples:
                return
            rms = float(np.sqrt(np.mean(frame * frame) + 1e-12))
            if rms >= self.rms_threshold and vad.is_speech(frame.copy()):
                hits += 1
                if hits >= needed:
                    self._stop.set()
                    try:
                        on_barge_in()
                    except Exception:
                        pass
            else:
                hits = max(0, hits - 1)

        try:
            with sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
                blocksize=frame_samples,
                device=self.input_device,
                callback=callback,
            ):
                while not self._stop.is_set():
                    time.sleep(0.03)
        except Exception as exc:
            log.debug("Barge-in stream closed: %s", exc)
