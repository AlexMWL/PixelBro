"""
Finishing pass ("mastering") for generated songs, run on the raw ACE-Step WAV before it is encoded to AAC.

Why: measured on PixelBro's songs (2026-11-19), the ACE-Step mixes came out bass-heavy (2-4 dB too much energy
below 120 Hz), with a weak presence range (1.5-5 kHz, where vocals sit) and little air: boomy, dull and "hollow".
A few older ones also had out-of-phase stereo, which partly cancels on a phone speaker. This pass measures each
song and corrects only what is off, gently:
  - a linear-phase EQ that moves the long-term tonal balance part of the way toward a typical modern mix
    (each band limited to a few dB, so a deliberately dark or bass-heavy song keeps its character),
  - narrower stereo when the channels are badly out of phase (mono-compatible on phone speakers),
  - a rumble filter below ~28 Hz (energy nobody hears that only eats headroom),
2026-11-22, "fuller, richer, studio quality":
  - the low end below ~150 Hz is folded to mono (a tight, centred bass and kick, the way records are cut) and a mix
    that is nearly mono is opened up a little above it,
  - gentle "glue" compression (2:1, threshold set from the song's own level, so only the loudest moments are touched
    by a few dB) for a denser, more even mix,
  - a light harmonic exciter only when the top end is missing even after the EQ (new harmonics, not boosted hiss),
  - level raised to about -12 LUFS through an oversampled lookahead limiter (-1.5 dBFS ceiling) instead of the
    quieter -14 LUFS loudnorm (fuller next to other music; still clean, no clipping).
Any failure leaves the song untouched. Runs wherever the WAV is encoded: the Mac node (Mac songs) and the brain
(songs from GPU helpers).
"""
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

_BREW_FFMPEG = Path("/opt/homebrew/bin/ffmpeg")
FFMPEG = shutil.which("ffmpeg") or (str(_BREW_FFMPEG) if _BREW_FFMPEG.exists() else "ffmpeg")
SR = 48000
BANDS: Tuple[Tuple[int, int], ...] = ((20, 120), (120, 400), (400, 1500), (1500, 5000), (5000, 12000), (12000, 20000))
# Long-term share of the energy in each band (dB of the total) for a typical, well-balanced modern mix
TARGET = (-4.5, -6.5, -7.5, -10.0, -14.0, -21.5)
# How far each band may move (dB): (largest cut, largest boost)
LIMITS = ((-4.0, 1.5), (-3.0, 2.0), (-2.0, 2.0), (-2.0, 4.0), (-2.0, 4.0), (-2.0, 3.0))
# One filter per band (shelves at the ends, peaking filters between, widths in octaves). Checked on pink noise:
# each band lands within ~0.6 dB of the asked-for gain.
EQ_FILTERS = ("lowshelf=f=120:g={}", "equalizer=f=220:t=o:w=1.5:g={}", "equalizer=f=780:t=o:w=1.8:g={}",
              "equalizer=f=2750:t=o:w=1.7:g={}", "equalizer=f=7750:t=o:w=1.3:g={}", "highshelf=f=12000:g={}")
STRENGTH = 0.6  # move this fraction of the way toward the target
LOUDNESS = "I=-14:TP=-1.0:LRA=11"  # only used to measure the processed song's integrated loudness
TARGET_LUFS = -12.0
LIMIT_CEILING = 0.84  # -1.5 dBFS, applied at 96 kHz so inter-sample peaks are caught too
MAX_GAIN_DB = 12.0
BASS_MONO_HZ = 150
GLUE_RATIO = 2.0
GLUE_ABOVE_RMS_DB = 5.0  # compression starts this far above the song's average (RMS) level
EXCITER_GAP_DB = 2.0  # top end still this far under target after the EQ -> add harmonics
TIMEOUT_SEC = 300


def _decode(path: Path) -> np.ndarray:
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-f", "f32le", "-ac", "2", "-ar", str(SR), "-"],
                         capture_output=True, check=True, timeout=TIMEOUT_SEC).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, 2)


def analyse(x: np.ndarray) -> Dict[str, Any]:
    """Tonal balance of the mono mix per band (dB of the total), stereo correlation and side/mid ratio."""
    left, right = x[:, 0].astype(np.float64), x[:, 1].astype(np.float64)
    mid, side = (left + right) / 2, (left - right) / 2
    n = 8192
    frames = mid[: (len(mid) // n) * n].reshape(-1, n)
    if len(frames) < 8:
        raise ValueError("too short to measure")
    frames = frames[:: max(1, len(frames) // 400)]  # a few hundred frames are plenty for a long-term average
    power = (np.abs(np.fft.rfft(frames * np.hanning(n), axis=1)) ** 2).mean(0)
    freqs = np.fft.rfftfreq(n, 1 / SR)
    total = power[(freqs >= 20) & (freqs < 20000)].sum()
    if total <= 0:
        raise ValueError("silent")
    bands = [float(10 * np.log10(max(power[(freqs >= a) & (freqs < b)].sum(), 1e-20) / total)) for a, b in BANDS]
    corr = float(np.corrcoef(left, right)[0, 1]) if left.std() > 0 and right.std() > 0 else 1.0
    side_mid = float(10 * np.log10(max((side ** 2).mean(), 1e-20) / max((mid ** 2).mean(), 1e-20)))
    # Level of the louder half of the song (quiet intros and outros would drag a plain average down)
    blk = SR // 2
    loud = mid[: (len(mid) // blk) * blk].reshape(-1, blk)
    rms_blocks = np.sqrt((loud ** 2).mean(1)) if len(loud) else np.array([np.sqrt((mid ** 2).mean())])
    rms = float(np.median(rms_blocks[rms_blocks >= np.median(rms_blocks)])) if len(rms_blocks) else 0.0
    return {"bands": bands, "corr": corr, "side_mid_db": side_mid, "rms_db": float(20 * np.log10(max(rms, 1e-9)))}


def plan(an: Dict[str, Any]) -> Dict[str, Any]:
    """The corrections for a measured song: EQ gain per band (dB) and the side level for the stereo image."""
    gains: List[float] = []
    for measured, target, (lo, hi) in zip(an["bands"], TARGET, LIMITS):
        gains.append(round(float(np.clip(STRENGTH * (target - measured), lo, hi)), 2))
    # Out-of-phase stereo (correlation near or below zero, more "side" than "mid") sounds hollow and cancels in mono
    corr, side_mid = an["corr"], an["side_mid_db"]
    side_level = 1.0
    if corr < 0.0 or side_mid > -1.0:
        side_level = 0.45
    elif corr < 0.3 or side_mid > -4.0:
        side_level = 0.7
    elif corr > 0.92 and side_mid < -15.0:
        side_level = 1.3  # nearly mono: a little width above the bass (it stays mono-compatible)
    # The EQ is capped per band; when the top end is still well short of the target it isn't there to boost
    top_gap = max(t - (m + g) for t, m, g in list(zip(TARGET, an["bands"], gains))[4:])
    rms_db = float(an.get("rms_db", -20.0))
    return {"gains": gains, "side_level": side_level, "exciter": top_gap > EXCITER_GAP_DB,
            "glue_threshold_db": round(min(-6.0, max(-30.0, rms_db + GLUE_ABOVE_RMS_DB)), 1)}


def _filters(p: Dict[str, Any]) -> str:
    """The processing before the final gain and limiter, as one -filter_complex graph from [0:a] to [pre]."""
    eq = ",".join(["highpass=f=28:poles=2"] + [f.format(g) for f, g in zip(EQ_FILTERS, p["gains"]) if abs(g) >= 0.25])
    graph = (f"[0:a]{eq},acrossover=split={BASS_MONO_HZ}:order=4th[lo][hi];"
             "[lo]pan=stereo|c0=0.5*c0+0.5*c1|c1=0.5*c0+0.5*c1[lom];"  # bass in mono
             f"[hi]stereotools=slev={p['side_level']}[him];"
             f"[lom][him]amix=inputs=2:normalize=0,")
    thr = 10 ** (p.get("glue_threshold_db", -18.0) / 20)
    graph += f"acompressor=threshold={thr:.4f}:ratio={GLUE_RATIO}:attack=30:release=250:knee=4:makeup=1:detection=rms"
    if p.get("exciter"):
        graph += ",aexciter=amount=1:drive=3.5:blend=0:freq=7000:ceil=18000"
    return graph + "[pre]"


def _final(p: Dict[str, Any], gain_db: float) -> str:
    return (_filters(p)[: -len("[pre]")] + f",volume={gain_db:.2f}dB,aresample=96000,"
            f"alimiter=limit={LIMIT_CEILING}:attack=4:release=80:level=false,aresample={SR}[out]")


def _measure_loudness(src: Path, graph: str) -> Optional[Dict[str, str]]:
    r = subprocess.run([FFMPEG, "-hide_banner", "-nostats", "-i", str(src), "-filter_complex",
                        graph[: -len("[pre]")] + f",loudnorm={LOUDNESS}:print_format=json[m]", "-map", "[m]",
                        "-f", "null", "-"], capture_output=True, text=True, timeout=TIMEOUT_SEC)
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr or "")
    if not m:
        return None
    data = json.loads(m.group(0))
    try:
        if float(data["input_i"]) < -60:  # (near) silence: nothing to master
            return None
    except (KeyError, ValueError):
        return None
    return data


def master(wav_path: Path) -> Optional[Path]:
    """Writes `<name>.mastered.wav` next to `wav_path` and returns it, or None (song left as it is) on any problem."""
    try:
        an = analyse(_decode(wav_path))
        p = plan(an)
        loud = _measure_loudness(wav_path, _filters(p))
        if not loud:
            return None
        gain = float(np.clip(TARGET_LUFS - float(loud["input_i"]), -MAX_GAIN_DB, MAX_GAIN_DB))
        out = wav_path.with_name(f"{wav_path.stem}.mastered.wav")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-i", str(wav_path), "-filter_complex", _final(p, gain),
                        "-map", "[out]", "-ar", str(SR), "-c:a", "pcm_s24le", str(out)],
                       check=True, capture_output=True, timeout=TIMEOUT_SEC)
        if not out.exists() or out.stat().st_size < 4096:
            out.unlink(missing_ok=True)
            return None
        print(f"[mastering] {wav_path.name}: bands {['%.1f' % b for b in an['bands']]} corr {an['corr']:.2f} "
              f"rms {an['rms_db']:.1f} dB -> eq {p['gains']} side {p['side_level']} glue {p['glue_threshold_db']} dB "
              f"exciter {p['exciter']} gain {gain:+.1f} dB", flush=True)
        return out
    except Exception as exc:  # never lose a song over the finishing pass
        print(f"[mastering] skipped {wav_path.name}: {str(exc)[:200]}", flush=True)
        return None
