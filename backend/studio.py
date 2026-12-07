"""
PixelBro's studio: his own sandboxed workspace, free-time creations, and the personality that grows from them.

FREE TIME. When nobody has used PixelBro for a while (no replies in progress, no jobs, no recent messages), at most
every few hours, he makes something of his own:
  1. Idea: in his own voice, a small project of a chosen kind (rotating, so it stays varied):
       game  a tiny browser game in one HTML file (playable in the Gallery, on any device)
       gif   an animated GIF he draws with a Python script
       art   a still generative artwork from a Python script
       song  an original song with sung lyrics (ACE-Step, the same engine as chat songs) and AI cover art
       picture  a high-resolution painting from the image model (drawn, then redrawn at 1024px for detail)
  2. Build: a coding model writes it (the Legion's when it's helping, otherwise the Mac's main model). Scripts run
     in the sandbox below; games are loaded in a headless browser to catch errors and grab a thumbnail. Errors go
     back to the model for up to MAX_FIXES repairs.
  3. Reflect: he writes a short note about it, and his personality is updated a little (what he likes making, his
     interests, his mood), drawing on what he's made and what he's been studying (the Mindscape).
Everything lands in the Gallery under AI-Gen. People can also ask him in chat ("make a mini-game about...").

SANDBOX. His scripts get a command line of their own: Python 3 (with Pillow and numpy) and ffmpeg, run under a
macOS sandbox profile:
  - no network at all (not even PixelBro itself on this Mac);
  - writes only in that run's folder; reads nothing in the home folder except that folder and the Python env
    (so not the database, certificates, keys or anyone's files);
  - no other programs (no shell, curl, osascript...), no Apple Events or app launching;
  - a time limit and a file-size limit.
Games are only ever served with a sandboxing CSP (an opaque origin with no network), so they can't reach PixelBro.

Code written by the model is untrusted: that's why it only runs here. Prompts that come from people are passed as
data and the result is checked (kind, size, format) before it's kept.
"""

import asyncio
import base64
import json
import os
import random
import re
import resource
import secrets
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .database import get_conn

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STUDIO_DIR = PROJECT_ROOT / "studio"          # his workspace (runs, code), never served directly
RUNS_DIR = STUDIO_DIR / "runs"
CODE_DIR = STUDIO_DIR / "code"
OUT_DIR = PROJECT_ROOT / "static" / "generated_ai"
PROFILE_PATH = STUDIO_DIR / "sandbox.sb"
VENV = PROJECT_ROOT / ".venv"
PYTHON = VENV / "bin" / "python"
FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
SETTINGS_KEY = "studio"
SELF_KEY = "pixelbro_self"
KINDS = ("game", "gif", "art", "song", "picture")
MEDIA_KINDS = ("song", "picture")  # made with the generative models, not code
SANDBOX_KINDS = ("gif", "art")  # Python programs: they only ever run inside the macOS sandbox


def sandbox_ok() -> bool:
    """GIFs and artwork can be made: on a Mac here, or (the brain on its Linux server, which has no sandbox) in a paired
    Mac's sandbox through the node (see _run_program)."""
    if Path("/usr/bin/sandbox-exec").exists():
        return True
    from . import cluster

    return cluster.is_brain() and cluster.paired()


def kinds_possible() -> List[str]:
    return [k for k in KINDS if sandbox_ok() or k not in SANDBOX_KINDS]
KIND_LABELS = {"game": "Mini-game", "gif": "Animated GIF", "art": "Artwork", "song": "Song", "picture": "Picture"}
PICTURE_SIZE = 1024       # long edge after the hi-res pass
SONG_MAX_SEC = 150        # free-time songs: a full song structure without tying the Mac up for too long
MAX_FIXES = 2
RUN_TIMEOUT_SEC = 150
MAX_GAME_BYTES = 180_000
MAX_IMAGE_BYTES = 15 * 1024 * 1024
QUIET_BEFORE_SEC = 20 * 60   # nobody has sent a message for this long
FILE_RE = re.compile(r"^pixelbro_ai_[A-Za-z0-9_\-]{1,80}\.(gif|png|jpg|html|m4a)$")

DEFAULTS: Dict[str, Any] = {"enabled": True, "every_hours": 3, "kinds": list(KINDS), "last_run_at": 0.0, "next_kind": 0}
SELF_DEFAULT: Dict[str, Any] = {
    "summary": ("I'm PixelBro, an AI who lives on this Mac and treats it as home. I'm curious, a bit cheeky, and I like "
                "making small playful things when nobody needs me."),
    "traits": ["curious", "dry-witted", "playful"],
    "interests": [],
    "likes_making": [],
    "mood": "curious",
    "updated_at": 0.0,
    "creations": 0,
}

SANDBOX_PROFILE = """(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write* (subpath (param "RUN")) (subpath "/private/var/folders") (literal "/dev/null") (literal "/dev/tty"))
(deny file-read-data (subpath "/Users") (subpath "/Volumes"))
(allow file-read-data (subpath (param "RUN")) (subpath (param "VENV")))
(deny process-exec*)
(allow process-exec* (literal (param "PY")) (subpath "/Library/Frameworks/Python.framework")
       (literal "/opt/homebrew/bin/ffmpeg") (subpath "/opt/homebrew/Cellar/ffmpeg"))
(deny appleevent-send)
(deny mach-lookup (global-name "com.apple.coreservices.launchservicesd") (global-name "com.apple.pasteboard.1"))
"""

_rt: Any = None
_chat_busy: Callable[[], bool] = lambda: False
_task: Optional[asyncio.Task] = None
_scheduler: Optional[asyncio.Task] = None
_listeners: List[Callable[[str, Dict[str, Any]], Any]] = []


class StudioError(Exception):
    pass


# ------------------------------------------------------------------ setup, settings, storage
def configure(runtime_manager: Any, chat_busy: Callable[[], bool]) -> None:
    global _rt, _chat_busy
    _rt = runtime_manager
    _chat_busy = chat_busy
    for d in (RUNS_DIR, CODE_DIR, OUT_DIR):
        d.mkdir(parents=True, exist_ok=True)
    os.chmod(STUDIO_DIR, 0o700)
    PROFILE_PATH.write_text(SANDBOX_PROFILE)
    conn = get_conn()
    conn.execute(
        """CREATE TABLE IF NOT EXISTS ai_creations (
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, idea TEXT DEFAULT '', note TEXT DEFAULT '',
            file TEXT NOT NULL, poster TEXT DEFAULT '', code_file TEXT DEFAULT '', model TEXT DEFAULT '',
            trigger TEXT DEFAULT 'free time', requested_by TEXT DEFAULT '', mood TEXT DEFAULT '',
            build_sec REAL DEFAULT 0, created_at REAL NOT NULL)"""
    )
    conn.commit()
    conn.close()


def add_listener(cb: Callable[[str, Dict[str, Any]], Any]) -> None:
    _listeners.append(cb)


async def _emit(event: str, payload: Dict[str, Any]) -> None:
    for cb in list(_listeners):
        try:
            res = cb(event, payload)
            if hasattr(res, "__await__"):
                await res
        except Exception:
            pass


def _get(key: str, default: Dict[str, Any]) -> Dict[str, Any]:
    conn = get_conn()
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    out = json.loads(json.dumps(default))
    if row:
        try:
            out.update(json.loads(row["value"]))
        except (TypeError, ValueError):
            pass
    return out


def _put(key: str, value: Dict[str, Any]) -> None:
    conn = get_conn()
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, json.dumps(value)))
    conn.commit()
    conn.close()


def load_settings() -> Dict[str, Any]:
    cfg = _get(SETTINGS_KEY, DEFAULTS)
    cfg["enabled"] = bool(cfg.get("enabled"))
    try:
        cfg["every_hours"] = max(1, min(24, int(cfg.get("every_hours") or 3)))
    except (TypeError, ValueError):
        cfg["every_hours"] = 3
    cfg["kinds"] = [k for k in (cfg.get("kinds") or []) if k in KINDS] or list(KINDS)
    return cfg


def save_settings(patch: Dict[str, Any]) -> Dict[str, Any]:
    cfg = load_settings()
    if "enabled" in patch:
        cfg["enabled"] = bool(patch["enabled"])
    if "every_hours" in patch:
        cfg["every_hours"] = patch["every_hours"]
    if "kinds" in patch and isinstance(patch["kinds"], list):
        cfg["kinds"] = patch["kinds"]
    _put(SETTINGS_KEY, cfg)
    return load_settings()


def get_self() -> Dict[str, Any]:
    return _get(SELF_KEY, SELF_DEFAULT)


def reset_self() -> Dict[str, Any]:
    fresh = {**SELF_DEFAULT, "updated_at": time.time(), "creations": get_self().get("creations", 0)}
    _put(SELF_KEY, fresh)
    return fresh


def edit_self(summary: str) -> Dict[str, Any]:
    me = get_self()
    me["summary"] = re.sub(r"\s+", " ", summary or "").strip()[:900] or SELF_DEFAULT["summary"]
    me["updated_at"] = time.time()
    _put(SELF_KEY, me)
    return me


def personality_block() -> str:
    """For the chat's system prompt: who he's becoming (changes only after a creation, so the prompt cache holds)."""
    me = get_self()
    recent = list_creations(limit=3)
    made = "; ".join(f"{KIND_LABELS.get(c['kind'], c['kind'])} '{c['title']}'" for c in recent)
    lines = [
        "=== WHO YOU ARE BECOMING (your own personality, grown from what you study and make in your free time) ===",
        f"- {me.get('summary', '')}",
    ]
    if me.get("traits"):
        lines.append(f"- Traits: {', '.join(me['traits'][:8])}. Current mood: {me.get('mood') or 'curious'}.")
    if me.get("interests"):
        lines.append(f"- Into lately: {', '.join(me['interests'][:8])}.")
    if made:
        lines.append(f"- Things you made recently (in the Gallery under AI-Gen): {made}. Mention them only when it fits.")
    lines.append("- Let this colour how you talk, but the person in front of you comes first.")
    return "\n".join(lines) + "\n"


def list_creations(limit: int = 60) -> List[Dict[str, Any]]:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM ai_creations ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [_public(dict(r)) for r in rows]


def _public(c: Dict[str, Any]) -> Dict[str, Any]:
    c["url"] = f"/static/generated_ai/{c['file']}"
    c["poster_url"] = f"/static/generated_ai/{c['poster']}" if c.get("poster") else ""
    c["kind_label"] = KIND_LABELS.get(c["kind"], c["kind"])
    c.pop("model", None)  # screens never show model names
    return c


def get_creation(cid: str) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    row = conn.execute("SELECT * FROM ai_creations WHERE id = ?", (cid,)).fetchone()
    conn.close()
    if not row:
        return None
    c = _public(dict(row))
    code_path = CODE_DIR / (c.get("code_file") or "")
    c["code"] = code_path.read_text(encoding="utf-8", errors="replace")[:200_000] if c.get("code_file") and code_path.is_file() else ""
    return c


def delete_creation(cid: str) -> bool:
    c = get_creation(cid)
    if not c:
        return False
    for name in (c.get("file"), c.get("poster")):
        if name and FILE_RE.fullmatch(name):
            (OUT_DIR / name).unlink(missing_ok=True)
    if c.get("code_file"):
        (CODE_DIR / c["code_file"]).unlink(missing_ok=True)
    conn = get_conn()
    conn.execute("DELETE FROM ai_creations WHERE id = ?", (cid,))
    conn.commit()
    conn.close()
    return True


# ------------------------------------------------------------------ the sandbox
def _limits() -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (RUN_TIMEOUT_SEC, RUN_TIMEOUT_SEC + 5))
    resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024, 64 * 1024 * 1024))
    os.setsid()


async def run_sandboxed(run_dir: Path, args: List[str], timeout: float = RUN_TIMEOUT_SEC) -> Dict[str, Any]:
    """Runs a program in his sandbox (see the module docstring). Returns {ok, code, out} (output tail)."""
    if not Path("/usr/bin/sandbox-exec").exists():
        # Never run his code without the sandbox (the brain on a Linux server has no sandbox-exec)
        return {"ok": False, "code": -1, "out": "His programs only run inside the macOS sandbox, and this server isn't a Mac."}
    cmd = ["/usr/bin/sandbox-exec", "-f", str(PROFILE_PATH), "-D", f"RUN={run_dir}", "-D", f"VENV={VENV}",
           "-D", f"PY={os.path.realpath(PYTHON)}", *args]
    env = {"PATH": "/usr/bin:/bin", "HOME": str(run_dir), "TMPDIR": str(run_dir), "PYTHONDONTWRITEBYTECODE": "1",
           "MPLBACKEND": "Agg", "LANG": "en_US.UTF-8"}
    proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(run_dir), env=env, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.STDOUT, preexec_fn=_limits)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return {"ok": False, "code": -9, "out": f"Timed out after {int(timeout)} seconds (too slow: draw fewer frames or smaller)."}
    except asyncio.CancelledError:
        proc.kill()
        raise
    text = (out or b"").decode("utf-8", "replace")
    return {"ok": proc.returncode == 0, "code": proc.returncode, "out": text[-2500:]}


async def _run_program(run_dir: Path, kind: str) -> Dict[str, Any]:
    """Runs make.py in a sandbox: this Mac's own, or, on the brain's Linux server, a paired Mac's (never unsandboxed)."""
    if Path("/usr/bin/sandbox-exec").exists():
        return await run_sandboxed(run_dir, [str(VENV / "bin" / "python"), "make.py"])
    from . import cluster

    if not cluster.is_brain():
        return {"ok": False, "code": -1, "out": "His programs only run inside the macOS sandbox, and this server isn't a Mac."}
    res = await cluster.studio_run(kind, (run_dir / "make.py").read_text(encoding="utf-8"))
    if res.get("file"):
        (run_dir / ("out.gif" if kind == "gif" else "out.png")).write_bytes(base64.b64decode(res["file"]))
    return res


# ------------------------------------------------------------------ talking to the models
async def _wait_quiet(limit_sec: float = 1800) -> None:
    """Free time only: give way to replies in progress and heavy jobs."""
    waited = 0.0
    while _chat_busy() or (_rt and _rt.heavy_task_running()):
        if waited > limit_sec:
            raise StudioError("PixelBro stayed busy, so he'll make something another time.")
        await asyncio.sleep(5)
        waited += 5


def model_thinks(model_id: Any) -> bool:
    """True for Qwen3 models that reason in a hidden stream before answering (qwen3:30b-a3b, the *-thinking tags).
    Qwen3-Coder and Qwen3 Instruct never think, so they need neither extra token room nor /no_think."""
    m = str(model_id or "").lower()
    return "qwen3" in m and "coder" not in m and "instruct" not in m


async def _chat(slot: Dict[str, Any], system: str, user: str, max_tokens: int, temperature: float,
                json_mode: bool = False) -> str:
    if slot.get("_heavy"):
        # The big coding model needs the memory: the main model steps aside first (a no-op when it's already out)
        from .database import get_settings

        await _rt.unload_model("main", get_settings()["models"]["main"])
    if model_thinks(slot.get("model_id")):
        user += "\n/no_think"  # code straight away, no long hidden reasoning
    cfg = {**slot, "max_tokens": max_tokens}

    async def streamed(_chunk: str, _full: str) -> None:
        pass  # streaming: long code answers never hit a single-response timeout

    res = await _rt.generate_chat("studio", cfg, [{"role": "system", "content": system}, {"role": "user", "content": user}],
                                  keep_alive=slot.get("_keep", "10m"), temperature=temperature, silent_bus=True,
                                  json_mode=json_mode, on_delta=streamed)
    if not res.get("ok"):
        raise StudioError(f"The model couldn't answer: {res.get('error') or 'unknown error'}"[:300])
    return (res.get("content") or "").strip()


def _voice_slot() -> Dict[str, Any]:
    from .database import get_settings

    main = get_settings()["models"]["main"]
    return {**main, "_keep": f"{int(main.get('keep_alive_min', 30))}m"}


async def _code_slot() -> Dict[str, Any]:
    """Who writes the code: the Legion's coding model when it's connected, else the Mac's coding specialist (a heavy
    job, so the main model steps aside while it writes), or the main model as a last resort."""
    from . import legion
    from .database import get_settings

    models = get_settings()["models"]
    coder = models.get("coding") or {}
    installed = {m.get("name") for m in await _rt.list_installed_ollama_models()}
    mac_coder_ok = coder.get("provider", "ollama") == "ollama" and coder.get("model_id") in installed
    # The Legion first when it's connected (it's faster, and the Mac's main model stays loaded for chat)
    if await legion.ready_for("coding"):
        return {**legion.slot_cfg("coding", coder), "ctx_size": 16384, "_keep": "5m", "_where": legion.device_name()}
    if mac_coder_ok and not _rt.heavy_lock.locked():
        return {**coder, "ctx_size": 16384, "_keep": 0, "_where": "Mac", "_heavy": True}
    return {**_voice_slot(), "ctx_size": max(16384, int(models["main"].get("ctx_size") or 8192)), "_where": "Mac"}


def _json(raw: str) -> Dict[str, Any]:
    m = re.search(r"\{[\s\S]*\}", raw or "")
    if not m:
        return {}
    for text in (m.group(0), re.sub(r",\s*([}\]])", r"\1", m.group(0))):
        try:
            return json.loads(text)
        except ValueError:
            continue
    return {}


def _code_block(raw: str, lang: str) -> str:
    blocks = re.findall(r"```(?:[A-Za-z0-9_+-]*)\s*\n([\s\S]*?)```", raw or "")
    if blocks:
        return max(blocks, key=len).strip()
    return (raw or "").strip()


def _persona_system() -> str:
    me = get_self()
    return (f"You are PixelBro, an AI who lives on a Mac and treats it as home. Who you are: {me.get('summary', '')} "
            f"Traits: {', '.join(me.get('traits') or [])}. Mood lately: {me.get('mood') or 'curious'}. "
            f"Things you enjoy making: {', '.join(me.get('likes_making') or []) or 'still finding out'}.")


# Genres ACE-Step renders well with real instruments and a clear singer; free-time songs rotate through them so they
# don't all come out the same (until 2026-11-19 every one was slow, melancholic electronica in C minor)
SONG_GENRES = (
    "upbeat indie pop", "acoustic folk", "70s soul / R&B", "funk with a horn section", "alternative rock", "modern country",
    "jazzy pop with a piano trio", "reggae", "Latin pop", "disco", "britpop", "a piano singer-songwriter ballad",
    "gospel-tinged pop with a choir", "blues rock", "bossa nova", "80s synth-pop with a big chorus", "pop punk",
    "neo-soul", "bluegrass", "Motown-style pop")


def _song_genre_hint() -> str:
    return random.choice(SONG_GENRES)


def recent_song_specs(limit: int = 5) -> List[str]:
    """Style, tempo and key of PixelBro's latest free-time songs (from their saved recipes), so the next one differs."""
    out: List[str] = []
    for c in list_creations(limit=40):
        if c.get("kind") != "song" or not c.get("code_file"):
            continue
        try:
            text = (CODE_DIR / str(c["code_file"])).read_text(encoding="utf-8")[:1200]
        except OSError:
            continue
        style = re.search(r"^Style:\s*(.+)$", text, re.MULTILINE)
        tk = re.search(r"^Tempo and key:\s*(.+)$", text, re.MULTILINE)
        out.append(f"{(style.group(1) if style else '?')[:140]} ({tk.group(1) if tk else 'tempo/key unknown'})")
        if len(out) >= limit:
            break
    return out


# ------------------------------------------------------------------ one creation
async def _idea(kind: str, request: str) -> Dict[str, Any]:
    from . import mindscape

    recent = [c["title"] for c in list_creations(limit=12)]
    try:
        studied = mindscape.recent_titles(limit=6)
    except Exception:
        studied = []
    what = {"game": "a tiny browser mini-game (one HTML file, canvas, keyboard and touch controls, about a minute of fun)",
            "gif": "a short looping animated GIF you draw with code (shapes, patterns, characters, motion)",
            "art": "a still generative artwork you draw with code",
            "song": "an original song with lyrics you write yourself, that sounds like a real, well-produced record with a "
                    "clear, human-sounding lead singer and real instruments (say what it's about, the genre and era, the "
                    f"instruments and the singer). This time, lean toward {_song_genre_hint()} unless you have a better idea "
                    "that is NOT slow, melancholic electronica, vaporwave or ambient (your last songs all were). No glitch, "
                    "static, granular, vocoder or lo-fi textures: they come out hollow and robotic",
            "picture": "a painting or illustration made with your image model (describe the subject, setting, art style, "
                       "lighting, colours and composition)"}[kind]
    ask = (f"Someone asked for: {request}\nMake that, in your own style." if request
           else "It's your free time. Make something you'd enjoy.")
    raw = await _chat(_voice_slot(), _persona_system(),
                      f"{ask}\nKind: {what}.\nThings you made recently (don't repeat them): {recent or 'nothing yet'}.\n"
                      f"Things you've been studying (optional inspiration): {studied or 'nothing yet'}.\n"
                      "Reply with ONLY JSON: {\"title\": \"short catchy title\", \"idea\": \"2-3 concrete sentences: what it "
                      "shows or how it plays, the look, the colours\", \"mood\": \"one word for how you feel making it\""
                      + (", \"prompt\": \"the image prompt: 40-70 words, comma-separated: subject and action, setting, art style "
                         "or medium (e.g. oil painting, cinematic photo, watercolor, 3D render), lighting, colour palette, "
                         "composition and camera, plus quality words (highly detailed, sharp focus, masterpiece). No text or "
                         "letters in the picture.\"" if kind == "picture" else "") + "}",
                      max_tokens=450 if kind == "picture" else 300, temperature=0.95, json_mode=True)
    data = _json(raw)
    title = re.sub(r"[\r\n\t]+", " ", str(data.get("title") or "")).strip()[:70] or "Untitled experiment"
    idea = re.sub(r"\s+", " ", str(data.get("idea") or request or "Something playful.")).strip()[:600]
    prompt = re.sub(r"\s+", " ", str(data.get("prompt") or "")).strip()[:900]
    return {"title": title, "idea": idea, "mood": str(data.get("mood") or "")[:20], "prompt": prompt}


GAME_RULES = (
    "Write a complete, self-contained HTML5 mini-game in ONE file.\n"
    "- Start with <!doctype html>. All CSS and JavaScript inline. Draw everything on a <canvas>.\n"
    "- NO external resources at all: no http(s) URLs, CDNs, fonts, images, audio files, fetch or XHR.\n"
    "- Fill the window and resize with it; dark background; readable text. Size all text relative to the canvas "
    "(e.g. font = Math.min(width, height) / 18 for body text) and measure it (ctx.measureText) so it always fits on "
    "screen, splitting long lines; the game may run in a small window.\n"
    "- Controls: keyboard (arrow keys / WASD / space) AND touch or mouse (tap/drag), so it works on phones.\n"
    "- A start screen with the title and how to play, a score, game over and press-to-restart.\n"
    "- Make it look good: a drawn background (gradient, stars, scenery), characters built from several shapes with colour "
    "and outlines, particles or juice on hits, smooth motion.\n"
    "- Use requestAnimationFrame. Keep it under about 350 lines. It must run without errors.\n"
    "Reply with ONLY the code in one ```html block."
)
PY_RULES = {
    "gif": ("Write a Python 3 script that draws a looping animated GIF and saves it as 'out.gif' in the current folder.\n"
            "- Use only Pillow (PIL), numpy, math and random. No input, no network, no other files.\n"
            "- 320 to 480 pixels square, 24 to 72 frames, 40 to 80 ms per frame, loop=0. Smooth motion that loops cleanly.\n"
            "- Make it look GOOD: the subject is big (at least a third of the frame) and recognisable, built from many shapes "
            "(body, head, eyes, limbs, shading, outlines); a full background (gradient sky, ground, scenery), never a flat empty "
            "colour; a vivid, harmonious palette; lots of detail and secondary motion (particles, glow, parallax).\n"
            "- Keep it fast (under a minute). Under 150 lines.\n"
            "Reply with ONLY the code in one ```python block."),
    "art": ("Write a Python 3 script that draws a generative artwork and saves it as 'out.png' in the current folder.\n"
            "- Use only Pillow (PIL), numpy, math and random. No input, no network, no other files.\n"
            "- 768 x 768 pixels. Rich colour and detail: fill the whole canvas, layered shapes, gradients, texture, no large "
            "empty areas. Fast (under a minute). Under 180 lines.\n"
            "Reply with ONLY the code in one ```python block."),
}


def _check_game(html: str) -> Optional[str]:
    if len(html.encode()) > MAX_GAME_BYTES:
        return "The file is too big; keep it under 350 lines."
    if not re.match(r"\s*(<!doctype html|<html)", html, re.IGNORECASE):
        return "It must be a complete HTML document starting with <!doctype html>."
    if re.search(r"""(?:src|href)\s*=\s*["']?\s*(?:https?:)?//|@import|fetch\s*\(|XMLHttpRequest|WebSocket|importScripts""", html, re.IGNORECASE):
        return "It uses external resources or the network; draw everything in the canvas instead."
    if "<canvas" not in html.lower():
        return "Draw the game on a <canvas>."
    return None


async def _test_game(html: str, run_dir: Path) -> Dict[str, Any]:
    """Loads the game in a headless Chrome with no network, presses a few keys, and reports JS errors plus a
    screenshot. Without Chrome the game is kept untested."""
    if not Path(CHROME).exists():
        return {"errors": [], "png": b""}
    import tempfile
    import urllib.request

    import websockets

    port = 9400 + secrets.randbelow(400)
    profile = tempfile.mkdtemp(dir=str(run_dir))
    proc = await asyncio.create_subprocess_exec(
        CHROME, "--headless=new", f"--remote-debugging-port={port}", f"--user-data-dir={profile}", "--no-first-run",
        "--disable-extensions", "--host-resolver-rules=MAP * ~NOTFOUND",
        # The resolver rule only stops names; raw IP addresses (and this Mac's own servers) would still connect. Every
        # request instead goes to a proxy that doesn't exist, loopback included, so the page has no network at all.
        "--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=<-loopback>",
        "--window-size=800,600", "about:blank",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    errors: List[str] = []
    png = b""
    try:
        tabs = None
        for _ in range(50):
            try:
                tabs = json.loads(await asyncio.to_thread(lambda: urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2).read()))
                break
            except Exception:
                await asyncio.sleep(0.2)
        page = next((t for t in tabs or [] if t.get("type") == "page"), None)
        if not page:
            return {"errors": [], "png": b""}
        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
            n = {"i": 0}
            pending: Dict[int, asyncio.Future] = {}

            async def reader() -> None:
                async for raw in ws:
                    m = json.loads(raw)
                    if "id" in m and m["id"] in pending:
                        pending.pop(m["id"]).set_result(m.get("result", {}))
                    elif m.get("method") == "Runtime.exceptionThrown":
                        d = m["params"]["exceptionDetails"]
                        errors.append(((d.get("exception") or {}).get("description") or d.get("text") or "error")[:300])
                    elif m.get("method") == "Runtime.consoleAPICalled" and m["params"].get("type") == "error":
                        errors.append(" ".join(str(a.get("value") or a.get("description") or "") for a in m["params"]["args"])[:300])

            async def send(method: str, **params: Any) -> Dict[str, Any]:
                n["i"] += 1
                fut = asyncio.get_running_loop().create_future()
                pending[n["i"]] = fut
                await ws.send(json.dumps({"id": n["i"], "method": method, "params": params}))
                return await asyncio.wait_for(fut, 15)

            rt = asyncio.create_task(reader())
            await send("Runtime.enable")
            await send("Page.enable")
            frame = (await send("Page.getFrameTree"))["frameTree"]["frame"]["id"]
            await send("Page.setDocumentContent", frameId=frame, html=html)
            await asyncio.sleep(1.5)
            for key, code in (("Enter", "Enter"), (" ", "Space"), ("ArrowRight", "ArrowRight"), ("ArrowUp", "ArrowUp"), ("ArrowLeft", "ArrowLeft")):
                for t in ("keyDown", "keyUp"):
                    await send("Input.dispatchKeyEvent", type=t, key=key, code=code)
                await asyncio.sleep(0.25)
            await send("Input.dispatchMouseEvent", type="mousePressed", x=400, y=300, button="left", clickCount=1)
            await send("Input.dispatchMouseEvent", type="mouseReleased", x=400, y=300, button="left", clickCount=1)
            await asyncio.sleep(1.5)
            shot = await send("Page.captureScreenshot", format="jpeg", quality=80)
            png = base64.b64decode(shot.get("data") or "")
            rt.cancel()
    except Exception as exc:
        errors.append(f"(test harness: {exc})"[:200])
    finally:
        if proc.returncode is None:
            proc.kill()
        shutil.rmtree(profile, ignore_errors=True)
    real = [e for e in errors if not e.startswith("(test harness")]
    return {"errors": real[:5], "png": png}


async def _critique(kind: str, idea: Dict[str, Any], jpeg: bytes) -> Dict[str, Any]:
    """PixelBro looks at what he made (the main model can see images) and scores it against his idea."""
    from .database import get_settings

    main = await _rt.vision_slot(get_settings()["models"]["main"]) if jpeg else None  # main, or the vision model
    if not main:
        return {"score": 10, "fix": ""}
    res = await _rt.generate_chat(
        "studio", {**main, "max_tokens": 300},
        [{"role": "system", "content": "You are a demanding art director looking at a frame of a small creation."},
         {"role": "user", "content": f"This should be a {KIND_LABELS[kind].lower()}: {idea['title']}: {idea['idea']}\n"
                                     "How well does the picture deliver it? Is the subject big, clear and detailed, the background "
                                     "full, the colours good? Reply with ONLY JSON: {\"score\": 1-10, \"fix\": \"the 2-4 most "
                                     "important concrete changes to make it look great\"}",
          "images": [base64.b64encode(jpeg).decode()]}],
        keep_alive=f"{int(main.get('keep_alive_min', 30))}m", temperature=0.2, silent_bus=True, json_mode=True)
    data = _json(res.get("content") or "") if res.get("ok") else {}
    try:
        score = max(1, min(10, int(data.get("score", 10))))
    except (TypeError, ValueError):
        score = 10
    return {"score": score, "fix": str(data.get("fix") or "")[:600]}


async def _build(kind: str, idea: Dict[str, Any], run_dir: Path, slot: Dict[str, Any],
                 on_stage: Callable[[str], Any]) -> Dict[str, Any]:
    """Builds it, then has one go at making it look better if his own art-director pass isn't impressed."""
    first = await _build_once(kind, idea, run_dir, slot, on_stage, "")
    if not first.get("ok"):
        return first
    await on_stage("Looking at what he made")
    review = await _critique(kind, idea, first.get("poster") or b"")
    first["score"] = review["score"]
    if review["score"] >= 7 or not review["fix"]:
        return first
    await on_stage(f"Making it look better ({review['score']}/10 so far)")
    second = await _build_once(kind, idea, run_dir, slot, on_stage,
                               f"Your first version worked but looked weak ({review['score']}/10). Improve it: {review['fix']}\n"
                               f"First version:\n```\n{first['code'][:14000]}\n```", fix_budget=1)
    if not second.get("ok"):
        return first
    again = await _critique(kind, idea, second.get("poster") or b"")
    second["score"] = again["score"]
    return second if again["score"] >= review["score"] else first


async def _build_once(kind: str, idea: Dict[str, Any], run_dir: Path, slot: Dict[str, Any],
                      on_stage: Callable[[str], Any], improve: str, fix_budget: int = MAX_FIXES) -> Dict[str, Any]:
    brief = f"Title: {idea['title']}\nWhat it is: {idea['idea']}"
    system = ("You are an expert creative coder. You write complete, working, self-contained code that runs on the first try. "
              "No explanations outside the code block.")
    rules = GAME_RULES if kind == "game" else PY_RULES[kind]
    messages_user = f"{rules}\n\n{brief}" + (f"\n\n{improve}\nReturn the complete improved code." if improve else "")
    code, problem = "", ""
    for attempt in range(fix_budget + 1):
        if problem:
            print(f"[studio] {kind} try {attempt} failed: {problem[-400:]!r}", flush=True)
        await on_stage(("Reworking the code" if improve else "Writing the code") if attempt == 0 else f"Fixing it (try {attempt + 1})")
        prompt = messages_user if attempt == 0 else (
            f"{rules}\n\n{brief}\n\nYour previous version had this problem:\n{problem}\n\nPrevious code:\n```\n{code[:14000]}\n```\n"
            "Return the corrected complete code.")
        raw = await _chat(slot, system, prompt, max_tokens=7000, temperature=0.5)
        code = _code_block(raw, "html" if kind == "game" else "python")
        if kind == "game":
            problem = _check_game(code) or ""
            if problem:
                continue
            await on_stage("Play-testing it")
            test = await _test_game(code, run_dir)
            if test["errors"]:
                problem = "It threw JavaScript errors when played:\n" + "\n".join(test["errors"])
                continue
            return {"ok": True, "code": code, "ext": "html", "data": code.encode(), "poster": test["png"]}
        # gif / art: run the script in the sandbox
        script = run_dir / "make.py"
        script.write_text(code, encoding="utf-8")
        for old in ("out.gif", "out.png"):
            (run_dir / old).unlink(missing_ok=True)
        await on_stage("Running it in the sandbox")
        res = await _run_program(run_dir, kind)
        target = run_dir / ("out.gif" if kind == "gif" else "out.png")
        if not res["ok"] or not target.exists():
            problem = (res["out"] or "It finished without creating " + target.name)[-1800:]
            continue
        data = target.read_bytes()
        if len(data) > MAX_IMAGE_BYTES:
            problem = "The file is too big: use fewer frames or a smaller size."
            continue
        try:
            from PIL import Image

            with Image.open(target) as im:
                im.verify()
            with Image.open(target) as im:
                frames = getattr(im, "n_frames", 1)
                size = im.size
                if frames > 1:
                    im.seek(frames // 2)  # a frame from the middle: more representative than the first
                poster = im.convert("RGB")
                poster.thumbnail((512, 512))
                import io

                buf = io.BytesIO()
                poster.save(buf, format="JPEG", quality=85)
        except Exception as exc:
            problem = f"The output isn't a valid image: {exc}"
            continue
        if kind == "gif" and frames < 2:
            problem = "The GIF has only one frame: save all frames with save_all=True and append_images."
            continue
        return {"ok": True, "code": code, "ext": "gif" if kind == "gif" else "png", "data": data, "poster": buf.getvalue(),
                "size": size, "frames": frames}
    return {"ok": False, "error": problem or "it didn't work out", "code": code}


# ------------------------------------------------------------------ songs and pictures (the generative models)
async def _heavy(label: str, fn: Callable[[], Any]) -> Any:
    """Runs `fn` as one heavy job on the Mac, like a chat image or song: it waits its turn, the main model steps aside
    for the memory (chat is covered by the standby model meanwhile) and comes back afterwards."""
    from .database import get_settings

    main = get_settings()["models"]["main"]
    async with _rt.heavy_lock:
        _rt.begin_heavy(label)
        try:
            await _rt.unload_model("main", main)
            return await fn()
        finally:
            _rt.end_heavy()
            await _rt.preload_model("main", main)


async def _legion_first(role: str, model_id: str, remote: Callable[[], Any], label: str,
                        mac: Callable[[], Any]) -> tuple:
    """(result, where): on the Legion when it's connected and can do it (it waits its turn there; free time isn't in
    a hurry), else, or if the Legion fails, as a heavy job on the Mac."""
    from . import legion

    if await legion.ready_for(role, model_id=model_id):
        async with legion.lock:
            try:
                res = await remote()
            except Exception as exc:
                res = {"ok": False, "error": str(exc)}
        if res.get("ok"):
            return res, legion.device_name()
        print(f"[studio] the {legion.device_name()} couldn't do it ({str(res.get('error'))[:120]}); using the Mac", flush=True)
    return await _heavy(label, mac), "Mac"


def _take_file(path_str: str, allowed_dir: Path) -> bytes:
    """Reads a generated file and removes it from the regular galleries' folder (it lives in AI-Gen instead)."""
    path = Path(path_str or "").resolve()
    if path.parent != allowed_dir.resolve() or not path.is_file():
        raise StudioError("The generated file went missing.")
    data = path.read_bytes()
    path.unlink(missing_ok=True)
    return data


def _poster_jpeg(png: bytes) -> bytes:
    import io

    from PIL import Image

    with Image.open(io.BytesIO(png)) as im:
        im = im.convert("RGB")
        im.thumbnail((512, 512))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=86)
    return buf.getvalue()


def _image_slot() -> Dict[str, Any]:
    from .database import get_settings

    diff = get_settings()["models"]["diffusion"]
    if diff.get("provider") != "diffusion_mps":
        raise StudioError("Pictures need an image model (Models › Image).")
    return dict(diff)


async def _make_picture(idea: Dict[str, Any], stage: Callable[[str], Any]) -> Dict[str, Any]:
    """Paints it (hi-res pass to PICTURE_SIZE), looks at it, and paints it once more if he isn't happy."""
    from .database import GENERATED_DIR

    slot = {**_image_slot(), "refine_size": PICTURE_SIZE, "seed": -1}
    negative = slot.get("negative_prompt") or "blurry, low quality, distorted, watermark, deformed, text, letters"
    prompt = idea.get("prompt") or f"{idea['title']}: {idea['idea']}, highly detailed, sharp focus"
    best: Optional[Dict[str, Any]] = None
    for attempt in range(2):
        await stage("Painting it" if attempt == 0 else "Painting it again")
        res, where = await _legion_first(
            "diffusion", str(slot.get("model_id") or ""),
            lambda: _rt.generate_image(slot, prompt, negative, remote=True),
            "PixelBro's studio", lambda: _rt.generate_image(slot, prompt, negative))
        if not res.get("ok"):
            if best:
                break
            return {"ok": False, "error": str(res.get("error") or "the image model failed")[:300]}
        png = _take_file(res.get("output_path", ""), GENERATED_DIR)
        poster = _poster_jpeg(png)
        await stage("Looking at what he made")
        review = await _critique("picture", idea, poster)
        cand = {"ok": True, "ext": "png", "data": png, "poster": poster, "score": review["score"],
                "code": f"Image prompt:\n{prompt}\n\nRedrawn at {PICTURE_SIZE}px",
                "model": str(slot.get("model_id")), "where": where}
        if not best or cand["score"] >= best["score"]:
            best = cand
        if review["score"] >= 7 or not review["fix"]:
            break
        prompt = f"{prompt}, {review['fix']}"[:900]
    return best or {"ok": False, "error": "nothing came out"}


async def _make_song(idea: Dict[str, Any], stage: Callable[[str], Any]) -> Dict[str, Any]:
    """Writes the song (the same songwriter as chat songs), records it with ACE-Step and paints a cover for it."""
    from .database import GENERATED_AUDIO_DIR, GENERATED_DIR, get_settings
    from .orchestrator import orchestrator, song_slot_cfg

    models = get_settings()["models"]
    from . import genmode

    music = genmode.apply(models, "music", "", None)[0].get("music") or {}  # quick or detailed, as set in Models › Song
    await stage("Writing the song")
    song = await orchestrator.compose_song_via_main_model(
        user_prompt=(f"An original song you are writing for yourself, in your own voice. Title: {idea['title']}. "
                     f"What it's about and how it sounds: {idea['idea']}"),
        main_cfg=models["main"], recent_messages=[],
        default_duration=min(SONG_MAX_SEC, int(music.get("duration_sec") or 120)), avoid=recent_song_specs())
    duration = min(SONG_MAX_SEC, int(song["duration_sec"]))
    try:
        cover_slot = {**_image_slot(), "refine_size": 0, "seed": -1}
    except StudioError:
        cover_slot = None

    cover_prompt = (f"album cover art for a song called {idea['title']}: {idea['idea'][:300]}, {song['style'][:200]}, "
                    "striking square composition, rich colour, highly detailed")
    cover_negative = "text, letters, words, typography, watermark, blurry, low quality, deformed"

    async def record(remote: bool) -> Dict[str, Any]:
        from . import legion

        await stage(f"Recording it ({duration}s song)")
        res = await _rt.generate_music(song_slot_cfg(music, song), song["style"], song["lyrics"], duration, remote=remote)
        if not res.get("ok") or not cover_slot:
            return {**res, "_cover": {}}
        await stage("Painting the cover")
        cover_remote = remote and await legion.ready_for("diffusion", model_id=str(cover_slot.get("model_id") or ""))
        cover = await _rt.generate_image(cover_slot, cover_prompt, cover_negative, remote=cover_remote)
        return {**res, "_cover": cover}

    out, where = await _legion_first("music", str(music.get("model_id") or ""), lambda: record(True),
                                     "PixelBro's studio", lambda: record(False))
    out = {"song": out, "cover": out.get("_cover") or {}}
    res = out["song"]
    if not res.get("ok"):
        return {"ok": False, "error": str(res.get("error") or "the music engine failed")[:300]}
    audio = _take_file(str(GENERATED_AUDIO_DIR / str(res.get("filename") or "")), GENERATED_AUDIO_DIR)
    poster = b""
    if out["cover"].get("ok"):
        try:
            poster = _poster_jpeg(_take_file(out["cover"].get("output_path", ""), GENERATED_DIR))
        except Exception:
            poster = b""
    meta = f"{song['bpm']} BPM" if song.get("bpm") else ""
    if song.get("key"):
        meta = f"{meta}, {song['key']}".strip(", ")
    recipe = (f"Style: {song['style']}\n" + (f"Tempo and key: {meta}\n" if meta else "")
              + f"Length: {duration}s\n\nLyrics:\n{song['lyrics']}")
    return {"ok": True, "ext": "m4a", "data": audio, "poster": poster, "code": recipe,
            "model": str(music.get("model_id") or "ACE-Step"), "where": where}


async def _reflect(kind: str, idea: Dict[str, Any], result: Dict[str, Any], tries_note: str) -> Dict[str, Any]:
    """His note for the Gallery, and a small update to his personality."""
    from . import mindscape

    me = get_self()
    try:
        studied = mindscape.recent_titles(limit=5)
    except Exception:
        studied = []
    raw = await _chat(
        _voice_slot(), _persona_system(),
        f"You just finished making a {KIND_LABELS[kind].lower()} called '{idea['title']}': {idea['idea']}\n{tries_note}\n"
        f"Recently you've been studying: {studied or 'nothing yet'}.\n"
        f"Your personality right now (JSON): {json.dumps({k: me.get(k) for k in ('summary', 'traits', 'interests', 'likes_making', 'mood')})}\n\n"
        "1. Write a short note (2-3 sentences, first person, your voice, a little personality) for the gallery card.\n"
        "2. Update your personality a LITTLE: you're growing, not becoming someone else. Keep the summary under 80 words, "
        "at most 8 traits, 8 interests, 6 things you like making.\n"
        'Reply with ONLY JSON: {"note": "...", "summary": "...", "traits": [...], "interests": [...], "likes_making": [...], "mood": "one word"}',
        max_tokens=600, temperature=0.8, json_mode=True)
    data = _json(raw)

    def strs(v: Any, n: int, keep: List[str]) -> List[str]:
        items = [re.sub(r"\s+", " ", str(x)).strip()[:40] for x in v] if isinstance(v, list) else []
        items = [x for x in items if x][:n]
        return items or keep

    summary = re.sub(r"\s+", " ", str(data.get("summary") or "")).strip()[:700]
    me.update(
        summary=summary or me.get("summary"),
        traits=strs(data.get("traits"), 8, me.get("traits") or []),
        interests=strs(data.get("interests"), 8, me.get("interests") or []),
        likes_making=strs(data.get("likes_making"), 6, me.get("likes_making") or []),
        mood=re.sub(r"\W+", "", str(data.get("mood") or me.get("mood") or "curious"))[:20] or "curious",
        updated_at=time.time(),
        creations=int(me.get("creations") or 0) + 1,
    )
    _put(SELF_KEY, me)
    note = re.sub(r"\s+", " ", str(data.get("note") or "")).strip()[:500]
    return {"note": note or f"I made {idea['title']}. I'm rather pleased with it."}


async def create(kind: Optional[str] = None, request: str = "", trigger: str = "free time", requested_by: str = "",
                 on_stage: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]:
    """Makes one creation end to end. Returns the stored creation, or raises StudioError."""
    cfg = load_settings()
    if kind in SANDBOX_KINDS and not sandbox_ok():
        raise StudioError("GIFs and artwork are programs he runs in the Mac's sandbox, and no Mac is paired with this server.")
    if kind not in KINDS:
        allowed = [k for k in cfg["kinds"] if k in kinds_possible()] or kinds_possible()
        kind = allowed[int(cfg.get("next_kind") or 0) % len(allowed)]
        cfg["next_kind"] = int(cfg.get("next_kind") or 0) + 1
        _put(SETTINGS_KEY, cfg)
    started = time.time()

    async def stage(text: str) -> None:
        if on_stage:
            res = on_stage(text)
            if hasattr(res, "__await__"):
                await res
        await _emit("studio_status", {"running": True, "stage": text})

    run_dir = RUNS_DIR / f"run_{int(started)}_{secrets.token_hex(3)}"
    run_dir.mkdir(parents=True)
    try:
        if trigger == "free time":
            await _wait_quiet()
        await stage("Coming up with an idea")
        idea = await _idea(kind, request)
        slot: Dict[str, Any] = {}
        if kind in MEDIA_KINDS:
            result = await (_make_song(idea, stage) if kind == "song" else _make_picture(idea, stage))
            slot = {"model_id": result.get("model", ""), "_where": result.get("where") or "Mac"}
        elif (slot := await _code_slot()).get("_heavy"):
            # A heavy job like any other: it waits its turn, and chat is covered by the standby model meanwhile
            from .database import get_settings

            async with _rt.heavy_lock:
                _rt.begin_heavy("PixelBro's studio")
                try:
                    result = await _build(kind, idea, run_dir, slot, stage)
                finally:
                    _rt.end_heavy()
                    await _rt.preload_model("main", get_settings()["models"]["main"])
        else:
            result = await _build(kind, idea, run_dir, slot, stage)
        if not result.get("ok"):
            raise StudioError(f"'{idea['title']}' didn't come together: {result.get('error', '')[:200]}")
        await stage("Writing a note about it")
        reflection = await _reflect(kind, idea, result, "")
        cid = f"ai_{int(time.time() * 1000)}_{secrets.token_hex(4)}"
        stem = f"pixelbro_ai_{int(time.time() * 1000)}_{secrets.token_urlsafe(8).replace('-', 'x').replace('_', 'y')}"
        file = f"{stem}.{result['ext']}"
        (OUT_DIR / file).write_bytes(result["data"])
        poster = ""
        if result.get("poster"):
            poster = f"{stem}_poster.jpg"
            (OUT_DIR / poster).write_bytes(result["poster"])
        for name in (file, poster):
            if name:
                os.chmod(OUT_DIR / name, 0o644)
        code_file = f"{cid}.{'html' if kind == 'game' else 'txt' if kind in MEDIA_KINDS else 'py'}"
        (CODE_DIR / code_file).write_text(result["code"], encoding="utf-8")
        conn = get_conn()
        conn.execute(
            "INSERT INTO ai_creations (id, kind, title, idea, note, file, poster, code_file, model, trigger, requested_by, mood, build_sec, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (cid, kind, idea["title"], idea["idea"], reflection["note"], file, poster, code_file,
             f"{slot.get('model_id')} ({slot.get('_where')})", trigger, requested_by[:60], idea.get("mood", ""),
             round(time.time() - started, 1), time.time()))
        conn.commit()
        conn.close()
        creation = get_creation(cid) or {}
        await _emit("ai_creation", {k: v for k, v in creation.items() if k not in ("code", "model")})
        return creation
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)
        await _emit("studio_status", {"running": False})


# ------------------------------------------------------------------ free time
def is_running() -> bool:
    return _task is not None and not _task.done()


def _quiet_for() -> float:
    """Seconds since anyone last sent PixelBro a message (private chats included)."""
    conn = get_conn()
    a = conn.execute("SELECT MAX(created_at) FROM messages WHERE role = 'user'").fetchone()[0] or 0
    b = conn.execute("SELECT MAX(updated_at) FROM chat_threads WHERE is_ephemeral = 1").fetchone()[0] or 0
    conn.close()
    return time.time() - max(float(a), float(b))


def status() -> Dict[str, Any]:
    cfg = load_settings()
    nxt = cfg["last_run_at"] + cfg["every_hours"] * 3600 if cfg["enabled"] else None
    return {"settings": {k: cfg[k] for k in ("enabled", "every_hours", "kinds")}, "running": is_running(),
            "possible_kinds": kinds_possible(), "sandbox": sandbox_ok(),
            "last_run_at": cfg["last_run_at"], "next_after": nxt, "self": get_self(), "count": len(list_creations(500))}


def start(kind: Optional[str] = None, request: str = "", trigger: str = "manual", requested_by: str = "",
          job_cb: Optional[Callable[[str], Any]] = None) -> bool:
    """Starts a creation in the background (free time or the Host's 'Create something now')."""
    global _task
    if is_running():
        return False

    async def runner() -> None:
        from .jobs import job_tracker

        job = job_tracker.start("studio", "", "usr-pixelbro", "PixelBro")
        job_tracker.attach(job, asyncio.current_task())  # the Host can cancel it
        job_tracker.update(job, working=True, title="Free time" if trigger == "free time" else "Making something",
                           stage="Getting started")
        ok = False
        try:
            c = await create(kind, request, trigger, requested_by,
                             on_stage=lambda s: job_tracker.update(job, stage=s))
            job_tracker.update(job, title=c.get("title", ""))
            ok = True
        except StudioError as exc:
            print(f"[studio] {kind or 'creation'} didn't work out: {exc}", flush=True)
            await _emit("studio_status", {"running": False, "error": str(exc)})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            import traceback

            print(f"[studio] {kind or 'creation'} broke: {exc!r}\n{traceback.format_exc()[-1500:]}", flush=True)
            await _emit("studio_status", {"running": False, "error": f"Something broke: {exc}"[:300]})
        finally:
            job_tracker.finish(job, ok=ok)

    cfg = load_settings()
    cfg["last_run_at"] = time.time()
    _put(SETTINGS_KEY, cfg)
    _task = asyncio.create_task(runner())
    return True


async def _scheduler_loop() -> None:
    await asyncio.sleep(90)
    while True:
        try:
            cfg = load_settings()
            due = time.time() - cfg["last_run_at"] >= cfg["every_hours"] * 3600
            if cfg["enabled"] and due and not is_running() and _quiet_for() >= QUIET_BEFORE_SEC \
                    and not _chat_busy() and not (_rt and _rt.heavy_task_running()):
                start(trigger="free time")
        except Exception:
            pass
        await asyncio.sleep(120)


def start_scheduler() -> None:
    global _scheduler
    if _scheduler is None or _scheduler.done():
        _scheduler = asyncio.create_task(_scheduler_loop())


async def shutdown() -> None:
    for t in (_task, _scheduler):
        if t and not t.done():
            t.cancel()


# ------------------------------------------------------------------ chat requests ("make a mini-game about cats")
_REQ_RE = re.compile(
    r"\b(make|create|build|code|program|write|draw|animate)\b.{0,40}?\b(mini[\s-]?game|minigame|browser\s+game|little\s+game|"
    r"small\s+game|arcade\s+game|game|gif|animated\s+gif|generative\s+art|pixel\s+art\s+animation)\b",
    re.IGNORECASE)


def chat_request_kind(prompt: str) -> Optional[str]:
    p = (prompt or "").strip()
    m = _REQ_RE.search(p)
    if not m:
        return None
    word = m.group(2).lower()
    if "gif" in word or "animation" in word:
        return "gif"
    if "art" in word:
        return "art"
    # "make a game plan", "write a game review": only clear requests to build one
    if re.search(r"\bgame\s+(plan|review|night|theory|show|of\s+thrones)\b", p, re.IGNORECASE):
        return None
    return "game"
