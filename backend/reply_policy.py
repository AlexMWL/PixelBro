"""
The server's say in how PixelBro talks to each person: a reply policy, and a filter every chat reply passes through
on the brain before anyone sees it.

The policy is written by the background optimizer (backend/optimizer.py), which studies past replies against the
persona directives and each person's dossier. It never answers anyone itself. What it decides reaches replies two
ways:
  1. `guide_block(profile_id)`: a short "how to reply to this person" guide placed in the main model's system prompt
     (beside their own style requests, which always win);
  2. `filter_reply(...)`: deterministic clean-up of the finished reply (no model, adds no time): leaked prompt text
     and labels, emojis for people who don't want them, phrases the optimizer found PixelBro overusing with them,
     and runaway length when they asked something short.

Stored in the settings table under "reply_policy":
  {"global": {"avoid_phrases": [...]},
   "profiles": {pid: {"guide": [...], "target_words": int, "emoji": "none|few|any", "avoid_phrases": [...],
                      "score": float, "version": int, "updated_at": ts, "pending": {...}, "history": [...]}}}
"""
import json
import re
import time
from typing import Any, Dict, List, Optional

from .database import get_conn

KEY = "reply_policy"
GUIDE_MAX = 6
_cache: Dict[str, Any] = {"at": 0.0, "data": None}
CACHE_SEC = 30.0


def load() -> Dict[str, Any]:
    if _cache["data"] is not None and time.time() - _cache["at"] < CACHE_SEC:
        return _cache["data"]
    data: Dict[str, Any] = {}
    try:
        conn = get_conn()
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (KEY,)).fetchone()
        conn.close()
        data = json.loads(row["value"]) if row else {}
    except Exception:
        data = {}
    data.setdefault("global", {}).setdefault("avoid_phrases", [])
    data.setdefault("profiles", {})
    _cache.update(at=time.time(), data=data)
    return data


def save(data: Dict[str, Any]) -> None:
    conn = get_conn()
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (KEY, json.dumps(data)))
    conn.commit()
    conn.close()
    _cache.update(at=time.time(), data=data)


def for_profile(profile_id: str) -> Dict[str, Any]:
    return (load().get("profiles") or {}).get(profile_id or "") or {}


# ------------------------------------------------------------------ their own requests come first
# 2026-11-29, the user's order for every reply: (1) how the person asked PixelBro to talk to them, kept until they take
# it back > (2) their dossier > (3) safety and staying on track > (4) PixelBro's general instructions.
# 2026-12-07: short responses are the default across all non-reasoning models; only the reasoning model is expected
# to produce long responses unless the user explicitly asks for long-form output (a story, file, detailed breakdown).
_SHORT_RE = re.compile(r"\b(short|shorter|brief|briefly|concise|succinct|few words|one[- ]liners?|to the point|less wordy|"
                       r"no long|not long|don'?t ramble)\b", re.I)
_LONG_RE = re.compile(r"(?<!no )(?<!not )\b(detailed|thorough|in[- ]depth|elaborate|long(?:er)? (?:answers|replies|responses))\b",
                      re.I)
# Explicit request for long-form depth on this specific message (avoids tripping on casual words like "why", "plan",
# "how do", "to-do list", "everything", or "summarize").
_ASKS_LONG_RE = re.compile(
    r"\b(?:in[- ]depth|in\s+detail|detailed|elaborate|thorough(?:ly)?|comprehensive|deep\s+dive|full\s+breakdown|"
    r"step[- ]by[- ]step|walk\s+me\s+through|tell\s+me\s+everything|tell\s+me\s+more\s+about|go\s+deeper|"
    r"long(?:er)?\s+(?:answer|reply|response|version|explanation)|explain\s+(?:fully|thoroughly|in\s+detail|everything)|"
    r"give\s+me\s+(?:a\s+)?(?:full|complete|detailed)\s+list|list\s+(?:all|every|\d+)|"
    r"compare\s+\S+(?:\s+\S+){0,5}\s+(?:and|vs\.?|versus|with))\b",
    re.I,
)
# Requests that produce a creative piece, structured artifact, or saved document (<CREATE_FILE>) and need room to finish.
_ASKS_FILE_OR_STORY_RE = re.compile(
    r"\b(?:(?:write|tell|compose|draft|create|make|generate)\s+(?:me\s+)?(?:(?:a|an|the|some)\s+)?"
    r"(?:short\s+)?(?:stor(?:y|ies)|essay|article|blog(?:\s+post)?|letter|email|report|speech|poem|lyrics|chapter|"
    r"scene|fanfic|guide|tutorial|manual|script|document|doc|file|readme|markdown)|"
    r"save\s+(?:this|that|it|a|an|the)\s+(?:as\s+a\s+)?(?:file|doc|document|note)|"
    r"recipe\s+(?:for|to\s+make))\b",
    re.I,
)

STRICT_SHORT_CAP_CHARS = 340   # when the person explicitly asked for short replies
DEFAULT_SHORT_CAP_CHARS = 500  # universal default for non-reasoning chat replies
SHORT_CAP_CHARS = DEFAULT_SHORT_CAP_CHARS
VOICE_CAP_CHARS = 320
DEFAULT_TARGET_WORDS = 45
MAX_TARGET_WORDS = 55
HISTORY_SHORT_MAX = 220
HISTORY_CHAT_MAX = 260


def style_requests(profile: Optional[Dict[str, Any]]) -> List[str]:
    return [str(x).strip() for x in ((profile or {}).get("style_requests") or []) if str(x).strip()]


def wants_short(profile: Optional[Dict[str, Any]]) -> bool:
    reqs = " ".join(style_requests(profile))
    return bool(reqs and _SHORT_RE.search(reqs) and not _LONG_RE.search(reqs))


def wants_long(profile: Optional[Dict[str, Any]]) -> bool:
    reqs = " ".join(style_requests(profile))
    return bool(reqs and _LONG_RE.search(reqs) and not _SHORT_RE.search(reqs))


def asks_file_or_story(prompt: str) -> bool:
    return bool(_ASKS_FILE_OR_STORY_RE.search(prompt or ""))


def asks_long(prompt: str) -> bool:
    return bool(_ASKS_LONG_RE.search(prompt or "") or _ASKS_FILE_OR_STORY_RE.search(prompt or ""))


def short_cap(profile: Optional[Dict[str, Any]], prompt: str, voice_mode: bool = False) -> int:
    """Characters a non-reasoning chat reply may run to. Active by default for everyone unless this message
    explicitly asks for long-form output (or the user has a standing request for detailed replies)."""
    if asks_long(prompt):
        return 0
    if voice_mode:
        return VOICE_CAP_CHARS
    if wants_long(profile):
        return 0
    return STRICT_SHORT_CAP_CHARS if wants_short(profile) else DEFAULT_SHORT_CAP_CHARS


def turn_max_tokens(
    profile: Optional[Dict[str, Any]],
    prompt: str,
    slot_name: str = "main",
    voice_mode: bool = False,
) -> int:
    """Per-turn Ollama num_predict budget. Only `reasoning` is unbounded (uses its 12k slot cap); `coding` uses its
    slot cap so runnable code finishes; `main`, `standby`, and `vision` get tight budgets by default."""
    if slot_name in ("reasoning", "coding"):
        return 0
    if voice_mode:
        return 360 if asks_long(prompt) else 150
    if asks_file_or_story(prompt) or wants_long(profile):
        return 1200
    if asks_long(prompt):
        return 600
    if wants_short(profile):
        return 180
    return 240


def first_sentences(text: str, limit: int) -> str:
    """Clean opening sentences within `limit` characters (flattens line breaks cleanly for history condensation)."""
    clean = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", text.strip(), flags=re.M)
    clean = re.sub(r"\s*\n+\s*", " ", clean).strip()
    out = ""
    for sent in _SENT_SPLIT_RE.split(clean):
        if out and len(out) + len(sent) > limit:
            break
        out = (out + " " + sent).strip()
    return out[: limit * 2]


def style_note(profile: Optional[Dict[str, Any]], name: str = "") -> str:
    """One line for any prompt that writes to this person (replies, check-ins, briefings, the phone fallback)."""
    reqs = style_requests(profile)
    if not reqs:
        return ""
    who = name or (profile or {}).get("display_name") or "They"
    return (f"{who} asked you to talk to them this way, and it comes before everything else here until they take it "
            f"back: " + " ".join(r if r.endswith((".", "!", "?")) else r + "." for r in reqs))


def guide_block(profile_id: str, name: str = "") -> str:
    """System-prompt lines from the optimizer for this person ('' until it has studied them). Stable between
    optimizer updates, so the prompt cache keeps working."""
    from .database import get_user_profile

    p = for_profile(profile_id)
    guide = [str(g).strip() for g in (p.get("guide") or []) if str(g).strip()][:GUIDE_MAX]
    if not guide:
        return ""
    who = (name or "THIS PERSON").upper()
    prof = get_user_profile(profile_id) if profile_id else None
    extra = []
    if p.get("target_words"):
        tw = int(p["target_words"])
        if not wants_long(prof):
            tw = min(tw, MAX_TARGET_WORDS)
        extra.append(f"- Usual reply length that suits them: about {tw} words (1-3 short sentences; longer only when "
                     "explicitly asked).")
    if p.get("emoji") == "none":
        extra.append("- No emojis.")
    return ("\n=== HOW TO REPLY TO " + who + " (priority 4: learned from your past replies; their own requests win) ===\n"
            + "\n".join(f"- {g}" for g in guide) + ("\n" + "\n".join(extra) if extra else "") + "\n")


# ------------------------------------------------------------------ the filter
_LEAK_LINE_RE = re.compile(
    r"^\s*(\[(?:Speaker|Now|System|Context)[^\]]*\]|\(Context for you[^)]*\)|(?:system|assistant)\s*:|===\s*[A-Z][A-Z ']{3,}===)\s*",
    re.I)
_THINK_RE = re.compile(r"<think>.*?</think>\s*", re.S | re.I)


def _is_emoji_char(ch: str) -> bool:
    cp = ord(ch)
    return (
        0x1F300 <= cp <= 0x1FAFF
        or 0x2600 <= cp <= 0x27BF
        or 0x1F1E6 <= cp <= 0x1F1FF
        or cp in (0x200D, 0xFE0F)
    )


def _strip_emojis(text: str) -> str:
    return "".join(ch for ch in text if not _is_emoji_char(ch))
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+(?=[A-Z\"'(*])")
_CODEISH_RE = re.compile(r"```|^\s*(?:[-*]|\d+\.)\s", re.M)
_PROTECTED_BLOCK_RE = re.compile(r"```|<CREATE_FILE|<HANDOFF_DIFFUSION", re.I)


def _trim_units(text: str, max_chars: int = 0, max_words: int = 0) -> str:
    """Trims prose (including multi-paragraph or bulleted prose) cleanly at a sentence/line boundary."""
    blocks = [b.strip() for b in re.split(r"\n+", text.strip()) if b.strip()]
    units: List[tuple] = []  # (unit_text, joiner_before)
    for bi, blk in enumerate(blocks):
        sents = _SENT_SPLIT_RE.split(blk)
        for si, s in enumerate(sents):
            s = s.strip()
            if s:
                units.append((s, "\n" if (si == 0 and bi > 0) else " "))
    if not units:
        return text
    out_parts: List[tuple] = []
    char_len = 0
    word_len = 0
    for u, sep in units:
        u_words = len(u.split())
        add_chars = (len(sep) if out_parts else 0) + len(u)
        if out_parts:
            if max_chars and char_len + add_chars > max_chars:
                break
            if max_words and word_len + u_words > max_words:
                break
        out_parts.append((u, sep))
        char_len += add_chars
        word_len += u_words
    # Drop a trailing colon-ended lead-in line if the items after it were cut off
    while len(out_parts) > 1 and out_parts[-1][0].endswith(":"):
        out_parts.pop()
    res = ""
    for i, (u, sep) in enumerate(out_parts):
        res = u if i == 0 else res + sep + u
    return res.strip() or text


def _drop_leaks(text: str) -> str:
    text = _THINK_RE.sub("", text)
    lines = [ln for ln in text.splitlines() if not (_LEAK_LINE_RE.match(ln) and len(_LEAK_LINE_RE.sub("", ln).strip()) < 3)]
    out = "\n".join(_LEAK_LINE_RE.sub("", ln, count=1) if _LEAK_LINE_RE.match(ln) else ln for ln in lines)
    return out.strip()


def _drop_phrases(text: str, phrases: List[str]) -> str:
    """Removes sentences built around a phrase PixelBro overuses with this person, never the whole reply."""
    phrases = [p.lower() for p in phrases if len(p) >= 6]
    if not phrases or _CODEISH_RE.search(text):
        return text
    sentences = _SENT_SPLIT_RE.split(text)
    kept = [s for s in sentences if not any(p in s.lower() for p in phrases)]
    return " ".join(kept).strip() if kept and len(kept) < len(sentences) else text


def _trim_runaway(text: str, prompt: str, target: int, profile: Optional[Dict[str, Any]] = None) -> str:
    """A normal message answered with an essay: cut cleanly at a sentence/line boundary."""
    if _PROTECTED_BLOCK_RE.search(text) or asks_long(prompt) or wants_long(profile):
        return text
    if len((prompt or "").split()) > 45:
        return text
    eff_target = min(int(target), MAX_TARGET_WORDS) if target else DEFAULT_TARGET_WORDS
    eff_target = max(25, eff_target)
    words = text.split()
    if len(words) <= int(eff_target * 2.2):
        return text
    return _trim_units(text, max_words=int(eff_target * 1.45))


def _trim_to_cap(text: str, prompt: str, profile: Optional[Dict[str, Any]]) -> str:
    """Enforces the default (or strict) character cap at a clean sentence/line boundary."""
    cap = short_cap(profile, prompt)
    if not cap or len(text) <= int(cap * 1.05) or _PROTECTED_BLOCK_RE.search(text):
        return text
    return _trim_units(text, max_chars=cap)


def filter_reply(text: str, profile_id: str, prompt: str = "") -> str:
    """The finished reply as the person should see it. Never returns empty when given text."""
    if not text or not text.strip():
        return text
    original = text
    try:
        from .database import get_user_profile

        p = for_profile(profile_id)
        prof = get_user_profile(profile_id) if profile_id else None
        g = load().get("global") or {}
        text = _drop_leaks(text)
        if p.get("emoji") == "none":
            text = re.sub(r"[ \t]([!?.,;:])", r"\1", re.sub(r"[ \t]{2,}", " ", _strip_emojis(text))).strip()
        text = _drop_phrases(text, list(p.get("avoid_phrases") or []) + list(g.get("avoid_phrases") or []))
        text = _trim_runaway(text, prompt, int(p.get("target_words") or 0), profile=prof)
        text = _trim_to_cap(text, prompt, prof)
        return text if text.strip() else original
    except Exception as exc:  # the filter must never cost anyone their reply
        print(f"[reply_policy] filter skipped: {exc}", flush=True)
        return original


# ------------------------------------------------------------------ voice / spoken-friendly formatting
_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((?:https?://|/)[^)]+\)")
_BARE_URL_RE = re.compile(r"https?://\S+")
_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+", re.M)
_MD_BULLET_RE = re.compile(r"^\s*(?:[-*•]+|\d+[.)])\s+", re.M)
_MD_QUOTE_RE = re.compile(r"^\s*>\s?", re.M)
_MD_INLINE_RE = re.compile(r"(\*\*|__|~~|`|\*)")
_VOICE_SENT_BREAK_RE = re.compile(r"([.!?…]+)(?:\s+|$)")
_VOICE_CLAUSE_BREAK_RE = re.compile(r"[,;:\u2014]+(?:\s+|$)")
_VOICE_ABBREV_RE = re.compile(r"(?:^|\s)(?:mr|mrs|ms|dr|prof|st|jr|sr|vs|etc|e\.g|i\.e|[a-z])\.$", re.I)


def spoken_text(text: str) -> str:
    """Turns a PixelBro reply into clean, natural prose suitable for local TTS (Kokoro / Piper):
    no markdown syntax, no raw code dumps, no URLs, and no emojis."""
    if not text or not text.strip():
        return ""
    s = _drop_leaks(text)
    had_code = bool(_FENCED_CODE_RE.search(s))
    s = _FENCED_CODE_RE.sub(" I put the code in your PixelBro chat. ", s)
    s = _MD_LINK_RE.sub(r"\1", s)
    s = _BARE_URL_RE.sub("", s)
    s = _MD_HEADING_RE.sub("", s)
    s = _MD_QUOTE_RE.sub("", s)
    s = _MD_BULLET_RE.sub("", s)
    s = _MD_INLINE_RE.sub("", s)
    s = _strip_emojis(s)
    s = re.sub(r"\s*\n+\s*", " ", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"[ \t]([!?.,;:])", r"\1", s).strip()
    if not s and had_code:
        return "I put the code in your PixelBro chat."
    return s


class VoiceSentenceBuffer:
    """Accumulates streamed LLM text deltas and emits complete spoken sentences as early as possible
    so a voice node can start TTS on sentence 1 while sentence 2 is still generating.
    Buffers silently inside fenced code blocks so raw code is never spoken aloud."""

    def __init__(self, min_chars: int = 12) -> None:
        self._buf = ""
        self._in_code = False
        self._code_noted = False
        self._min_chars = min_chars
        self.emitted_any = False

    def reset(self) -> None:
        self._buf = ""
        self._in_code = False
        self._code_noted = False
        self.emitted_any = False

    def push(self, delta: str) -> List[str]:
        if not delta:
            return []
        self._buf += delta
        out: List[str] = []

        while True:
            if self._in_code:
                end = self._buf.find("```")
                if end == -1:
                    # Keep only last 2 chars in case closing backticks split across chunks
                    self._buf = self._buf[-2:] if len(self._buf) > 2 else self._buf
                    break
                self._buf = self._buf[end + 3:]
                self._in_code = False
                if not self._code_noted:
                    self._code_noted = True
                    out.append("I put the code in your PixelBro chat.")
                continue

            fence = self._buf.find("```")
            if fence != -1:
                before = self._buf[:fence]
                self._buf = self._buf[fence + 3:]
                self._in_code = True
                cleaned = spoken_text(before)
                if cleaned:
                    out.append(cleaned)
                continue

            # Avoid emitting a partial opening fence at the tail ("`" or "``")
            scan = self._buf
            if scan.endswith("``"):
                scan = scan[:-2]
            elif scan.endswith("`"):
                scan = scan[:-1]

            min_sent = 6 if not self.emitted_any else self._min_chars
            sent_hit = None
            for sm in _VOICE_SENT_BREAK_RE.finditer(scan):
                candidate = scan[:sm.end()].strip()
                if len(candidate) < min_sent:
                    continue
                # Avoid splitting on abbreviations like "Dr. Smith", "Mr. Stark", "e.g. foo"
                if sm.group(1) == "." and _VOICE_ABBREV_RE.search(scan[:sm.start() + 1]):
                    continue
                sent_hit = sm
                break
            if sent_hit is not None:
                chunk = scan[:sent_hit.end()]
                self._buf = self._buf[sent_hit.end():]
                cleaned = spoken_text(chunk)
                if cleaned:
                    out.append(cleaned)
                    self.emitted_any = True
                continue

            # Clause-first flush on the opening chunk (or very long clauses) so TTS starts speaking
            # almost immediately instead of waiting for a long first sentence to finish.
            clause_min = 24 if not self.emitted_any else 120
            clause_hit = None
            for cm in _VOICE_CLAUSE_BREAK_RE.finditer(scan):
                if len(scan[:cm.end()].strip()) >= clause_min:
                    clause_hit = cm
                    break
            if clause_hit is not None:
                chunk = scan[:clause_hit.end()]
                self._buf = self._buf[clause_hit.end():]
                cleaned = spoken_text(chunk)
                if cleaned:
                    out.append(cleaned)
                    self.emitted_any = True
                continue

            nl = scan.find("\n")
            if nl != -1 and len(scan[:nl].strip()) >= 16:
                chunk = scan[:nl]
                self._buf = self._buf[nl + 1:]
                cleaned = spoken_text(chunk)
                if cleaned:
                    out.append(cleaned)
                    self.emitted_any = True
                continue
            break

        if out:
            self.emitted_any = True
        return out

    def flush(self) -> List[str]:
        out: List[str] = []
        if self._in_code:
            self._buf = ""
            self._in_code = False
            if not self._code_noted:
                self._code_noted = True
                out.append("I put the code in your PixelBro chat.")
        else:
            cleaned = spoken_text(self._buf)
            self._buf = ""
            if cleaned:
                out.append(cleaned)
        if out:
            self.emitted_any = True
        return out
