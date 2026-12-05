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
_SHORT_RE = re.compile(r"\b(short|shorter|brief|briefly|concise|succinct|few words|one[- ]liners?|to the point|less wordy|"
                       r"no long|not long|don'?t ramble)\b", re.I)
_LONG_RE = re.compile(r"(?<!no )(?<!not )\b(detailed|thorough|in[- ]depth|elaborate|long(?:er)? (?:answers|replies|responses))\b",
                      re.I)
# The message itself asks for something that needs room ("unless asked for")
_ASKS_LONG_RE = re.compile(r"\b(stor(?:y|ies)|explain|details?|detailed|in[- ]depth|step by step|everything|list|write|essay|"
                           r"plan|compare|describe|elaborate|tell me (?:about|more|everything)|how (?:do|does|can|to|would)|"
                           r"why|recipe|code|script|poem|lyrics|summar\w*|long)\b", re.I)
SHORT_CAP_CHARS = 700


def style_requests(profile: Optional[Dict[str, Any]]) -> List[str]:
    return [str(x).strip() for x in ((profile or {}).get("style_requests") or []) if str(x).strip()]


HISTORY_SHORT_MAX = 260


def wants_short(profile: Optional[Dict[str, Any]]) -> bool:
    reqs = " ".join(style_requests(profile))
    return bool(reqs and _SHORT_RE.search(reqs) and not _LONG_RE.search(reqs))


def asks_long(prompt: str) -> bool:
    return bool(_ASKS_LONG_RE.search(prompt or ""))


def short_cap(profile: Optional[Dict[str, Any]], prompt: str) -> int:
    """Characters a reply may run to when the person asked for short replies and this message doesn't ask for more."""
    return SHORT_CAP_CHARS if wants_short(profile) and not asks_long(prompt) else 0


def first_sentences(text: str, limit: int) -> str:
    out = ""
    for sent in _SENT_SPLIT_RE.split(re.sub(r"\s*\n+\s*", " ", text.strip())):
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
    p = for_profile(profile_id)
    guide = [str(g).strip() for g in (p.get("guide") or []) if str(g).strip()][:GUIDE_MAX]
    if not guide:
        return ""
    who = (name or "THIS PERSON").upper()
    extra = []
    if p.get("target_words"):
        extra.append(f"- Usual reply length that suits them: about {int(p['target_words'])} words (longer only when they ask "
                     "for detail, code or a list).")
    if p.get("emoji") == "none":
        extra.append("- No emojis.")
    return ("\n=== HOW TO REPLY TO " + who + " (priority 4: learned from your past replies; their own requests win) ===\n"
            + "\n".join(f"- {g}" for g in guide) + ("\n" + "\n".join(extra) if extra else "") + "\n")


# ------------------------------------------------------------------ the filter
_LEAK_LINE_RE = re.compile(
    r"^\s*(\[(?:Speaker|Now|System|Context)[^\]]*\]|\(Context for you[^)]*\)|(?:system|assistant)\s*:|===\s*[A-Z][A-Z ']{3,}===)\s*",
    re.I)
_THINK_RE = re.compile(r"<think>.*?</think>\s*", re.S | re.I)
_EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF‍️]")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+(?=[A-Z\"'(*])")
_CODEISH_RE = re.compile(r"```|^\s*(?:[-*]|\d+\.)\s", re.M)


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


def _trim_runaway(text: str, prompt: str, target: int) -> str:
    """A short question answered with an essay (4x the length that suits them): cut at a sentence end ~2x."""
    if not target or _CODEISH_RE.search(text) or len((prompt or "").split()) > 25:
        return text
    if re.search(r"\b(explain|detail|in depth|step by step|everything|list|write|story|essay|plan|compare)\b", prompt or "", re.I):
        return text
    words = text.split()
    if len(words) <= target * 4:
        return text
    out, n = [], 0
    for s in _SENT_SPLIT_RE.split(text):
        out.append(s)
        n += len(s.split())
        if n >= target * 2:
            break
    return " ".join(out).strip()


def _trim_to_cap(text: str, prompt: str, profile_id: str) -> str:
    """They asked for short replies: a long one is cut back at a sentence end (the stream guard does this live)."""
    from .database import get_user_profile

    cap = short_cap(get_user_profile(profile_id) if profile_id else None, prompt)
    if not cap or len(text) <= cap * 1.2 or _CODEISH_RE.search(text):
        return text
    out = ""
    for sent in _SENT_SPLIT_RE.split(text):
        if out and len(out) + len(sent) > cap:
            break
        out = (out + " " + sent).strip()
    return out or text


def filter_reply(text: str, profile_id: str, prompt: str = "") -> str:
    """The finished reply as the person should see it. Never returns empty when given text."""
    if not text or not text.strip():
        return text
    original = text
    try:
        p = for_profile(profile_id)
        g = load().get("global") or {}
        text = _drop_leaks(text)
        if p.get("emoji") == "none":
            text = re.sub(r"[ \t]+([!?.,;:])", r"\1", re.sub(r"[ \t]{2,}", " ", _EMOJI_RE.sub("", text))).strip()
        text = _drop_phrases(text, list(p.get("avoid_phrases") or []) + list(g.get("avoid_phrases") or []))
        text = _trim_runaway(text, prompt, int(p.get("target_words") or 0))
        text = _trim_to_cap(text, prompt, profile_id)
        return text if text.strip() else original
    except Exception as exc:  # the filter must never cost anyone their reply
        print(f"[reply_policy] filter skipped: {exc}", flush=True)
        return original
