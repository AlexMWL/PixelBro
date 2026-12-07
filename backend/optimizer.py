"""
Background reply optimizer, on the server (brain) itself.

The server's own model (backend/server_llm.py: Qwen3 4B Instruct on the CPU, always loaded) studies PixelBro's recent replies to each person against two references:
  - the persona directives (Settings › Persona: system_persona),
  - that person's dossier (how PixelBro should answer them, their humour, their own style requests),
and keeps a short per-person reply guide in backend/reply_policy.py. It never answers anyone.

Self-evolving, with selection: each pass scores the replies made under the current guide (1-10 fit, plus the
person's own thumbs up/down, which weigh more), then proposes a revised guide. The revision goes live as a trial;
the next pass scores the replies made under it, and keeps it only if it scored at least as well as the guide it
replaced, otherwise the previous guide comes back. A short history is kept.

Privacy: private (ephemeral) chats are never read. Only people with new replies since the last pass are studied.
"""
import asyncio
import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from . import reply_policy, server_llm
from .database import get_conn, get_settings, get_user_profile

PASS_EVERY_SEC = 30 * 60
MIN_NEW_REPLIES = 4  # a person needs this many new replies before another pass on them
SAMPLE = 10
STATE_KEY = "optimizer_state"

_state: Dict[str, Any] = {"running": False, "last_pass": 0.0, "last_error": "", "current": "", "passes": 0}
_task: Optional[asyncio.Task] = None


def available() -> bool:
    return server_llm.available()


def enabled() -> bool:
    return bool(_load_state().get("enabled", True)) and available()


def _load_state() -> Dict[str, Any]:
    try:
        conn = get_conn()
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (STATE_KEY,)).fetchone()
        conn.close()
        return json.loads(row["value"]) if row else {}
    except Exception:
        return {}


def _save_state(st: Dict[str, Any]) -> None:
    conn = get_conn()
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (STATE_KEY, json.dumps(st)))
    conn.commit()
    conn.close()


def set_enabled(on: bool) -> None:
    st = _load_state()
    st["enabled"] = bool(on)
    _save_state(st)


# ------------------------------------------------------------------ the server model (backend/server_llm.py)
async def _ask(system: str, user: str, max_tokens: int = 700) -> Dict[str, Any]:
    """One JSON answer from the server's model, at the lowest priority (dossiers and summaries go first)."""
    return await server_llm.ask(system, user, max_tokens=max_tokens, priority=server_llm.LOW, label="reply optimizer")


# ------------------------------------------------------------------ what to study
def _recent_exchanges(profile_id: str, since_id: int, limit: int) -> List[Dict[str, Any]]:
    """(user message, PixelBro's reply) pairs for this person from shared and their own locked chats, newest last.
    Private (ephemeral) chats are never read."""
    conn = get_conn()
    rows = conn.execute(
        "SELECT m.id, m.role, m.content, m.metadata, m.chat_id FROM messages m "
        "LEFT JOIN chat_threads t ON t.chat_id = m.chat_id "
        "WHERE COALESCE(t.is_ephemeral, 0) = 0 AND m.id > ? ORDER BY m.id DESC LIMIT 1500", (max(0, since_id - 400),)
    ).fetchall()
    conn.close()
    rows = list(reversed(rows))
    pairs: List[Dict[str, Any]] = []
    last_user: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        try:
            meta = json.loads(r["metadata"] or "{}")
        except ValueError:
            meta = {}
        if r["role"] == "user":
            last_user[r["chat_id"]] = {"text": r["content"], "pid": meta.get("profile_id")}
        elif r["role"] == "assistant" and r["id"] > since_id and meta.get("profile_id") == profile_id \
                and meta.get("handled_by") in ("main", "standby", None) and not meta.get("proactive"):
            u = last_user.get(r["chat_id"])
            if u and (u.get("pid") in (None, profile_id)):
                pairs.append({"id": r["id"], "user": u["text"][:600], "reply": r["content"][:1500]})
    return pairs[-limit:]


def _ratings(ids: List[int]) -> Dict[int, int]:
    if not ids:
        return {}
    conn = get_conn()
    q = ",".join("?" * len(ids))
    rows = conn.execute(f"SELECT message_id, rating FROM message_feedback WHERE message_id IN ({q})", ids).fetchall()
    conn.close()
    return {r["message_id"]: int(r["rating"]) for r in rows}


def _active_profiles(since_id: int) -> List[str]:
    conn = get_conn()
    rows = conn.execute("SELECT metadata FROM messages WHERE role = 'assistant' AND id > ? ORDER BY id DESC LIMIT 2000",
                        (since_id,)).fetchall()
    conn.close()
    seen: Dict[str, int] = {}
    for r in rows:
        try:
            pid = json.loads(r["metadata"] or "{}").get("profile_id")
        except ValueError:
            continue
        if pid:
            seen[pid] = seen.get(pid, 0) + 1
    return [p for p, n in sorted(seen.items(), key=lambda kv: -kv[1]) if n >= MIN_NEW_REPLIES]


def _max_message_id() -> int:
    conn = get_conn()
    row = conn.execute("SELECT MAX(id) AS m FROM messages").fetchone()
    conn.close()
    return int(row["m"] or 0)


# ------------------------------------------------------------------ one pass on one person
_JUDGE = ("You review an AI assistant's chat replies for quality. You are strict and concrete. Answer only with JSON.")


def _references(prof: Dict[str, Any]) -> str:
    persona = str(get_settings().get("system_persona") or "")[:1500]
    styles = "; ".join(str(s) for s in (prof.get("style_requests") or [])) or "none"
    return (f"PERSONA DIRECTIVES (how the assistant, PixelBro, should be):\n{persona}\n\n"
            f"THIS PERSON: {prof.get('display_name')}\n"
            f"- How PixelBro should answer them: {str(prof.get('response_directive') or '')[:600]}\n"
            f"- Their humour and tone: {str(prof.get('humor_and_tone') or '')[:400]}\n"
            f"- What they asked PixelBro to do when talking to them (must be followed): {styles}\n"
            f"- About them: {str(prof.get('bio_summary') or '')[:500]}\n")


_EMOJI_CHARS_RE = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF]")


def _measure(pairs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Plain numbers about the replies, so the judge argues from facts and not impressions."""
    words = [len(p["reply"].split()) for p in pairs]
    asked = [len(p["user"].split()) for p in pairs]
    grams: Dict[str, int] = {}
    for p in pairs:
        toks = re.findall(r"[a-z']+", p["reply"].lower())
        for g in {" ".join(toks[i:i + 4]) for i in range(len(toks) - 3)}:
            grams[g] = grams.get(g, 0) + 1
    repeated = sorted((g for g, n in grams.items() if n >= max(3, len(pairs) // 3)), key=lambda g: -grams[g])[:8]
    return {"reply_words": words, "their_words": asked,
            "median_reply_words": sorted(words)[len(words) // 2] if words else 0,
            "replies_with_emojis": sum(1 for p in pairs if _EMOJI_CHARS_RE.search(p["reply"])),
            "phrases_repeated_across_replies": repeated}


async def _score(prof: Dict[str, Any], pairs: List[Dict[str, Any]]) -> Tuple[float, Dict[str, Any]]:
    """(average fit 0-10 with the person's own ratings folded in, the model's notes)."""
    listing = "\n\n".join(f"#{i + 1} THEM ({len(p['user'].split())} words): {p['user']}\n"
                           f"PIXELBRO ({len(p['reply'].split())} words): {p['reply']}" for i, p in enumerate(pairs))
    facts = _measure(pairs)
    out = await _ask(_JUDGE, _references(prof) + (
        f"\nRECENT EXCHANGES:\n{listing}\n\nMEASURED FACTS: {json.dumps(facts)}\n\n"
        "Score each PIXELBRO reply on this scale: 10 = exceptional, could not be better (rare); 8 = good with one small "
        "flaw; 6 = acceptable but clearly improvable; 4 = misses what they wanted or ignores the persona/their requests; "
        "2 = bad. Judge: does it answer what they actually said; is the length short and punchy (the main model should "
        "normally answer in 1-3 concise sentences, ~15-50 words, unless the user explicitly asks for detail — long "
        "answers belong to the separate reasoning model; penalize rambling or multi-paragraph padding); does it repeat "
        "wording, imagery or jokes from the other replies; filler or lecturing; does it follow their own requests and the "
        "persona. Most real replies score 5-8. You MUST name the two weakest replies and say exactly what is wrong with them.\n"
        'JSON: {"scores": [n, ...], "weakest": [{"n": 0, "why": "..."}], "problems": ["general patterns"], '
        '"works": ["..."], "overused_phrases": ["exact phrases PixelBro repeats across several replies"], '
        '"typical_good_length_words": n}'), max_tokens=700)
    out["facts"] = facts
    scores = [float(s) for s in (out.get("scores") or []) if isinstance(s, (int, float)) and 1 <= s <= 10][:len(pairs)]
    if not scores:
        return 0.0, out
    rated = _ratings([p["id"] for p in pairs])
    # Their own thumbs count three times as much as the model's opinion: up = 10, down = 1
    total, weight = sum(scores), len(scores)
    for rating in rated.values():
        total += (10.0 if rating > 0 else 1.0) * 3
        weight += 3
    out["thumbs"] = {"up": sum(1 for r in rated.values() if r > 0), "down": sum(1 for r in rated.values() if r < 0)}
    return round(total / weight, 2), out


async def _propose(prof: Dict[str, Any], current: List[str], notes: Dict[str, Any]) -> Dict[str, Any]:
    out = await _ask(_JUDGE, _references(prof) + (
        f"\nCURRENT REPLY GUIDE FOR THIS PERSON:\n" + ("\n".join(f"- {g}" for g in current) or "(none yet)") +
        f"\n\nREVIEW OF RECENT REPLIES:\nproblems: {notes.get('problems')}\nworks: {notes.get('works')}\n"
        f"their thumbs: {notes.get('thumbs')}\n\n"
        f"weakest replies: {notes.get('weakest')}\nmeasured: {notes.get('facts')}\n\n"
        "Write an improved reply guide: at most 6 short, concrete, actionable rules for HOW PixelBro should reply to "
        "this person (length, tone, humour, structure, what to avoid), keeping what works and fixing the problems. "
        "Main-model chat replies should stay short (1-3 crisp sentences, under ~55 words) unless they explicitly ask "
        "for detail, so never tell PixelBro to write long paragraphs or aim above 55 words. "
        "Every rule must apply to ANY future topic: never mention a specific topic, event, title, picture, song or "
        "anything from these particular chats, and no facts about the person. Never contradict their own requests or "
        "the persona. Each rule under 25 words.\n"
        'JSON: {"guide": ["..."], "why": "one sentence"}'), max_tokens=500)
    allowed = {w.lower() for w in re.findall(r"[A-Za-z]+", f"{prof.get('display_name') or ''} {prof.get('honorific') or ''} PixelBro")}
    guide = []
    for g in out.get("guide") or []:
        g = re.sub(r"\s+", " ", str(g)).strip()[:200]
        # A rule naming something from the chats (two capitalised words, a quoted title) is about content, not style
        names = [m for m in re.findall(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+\b", g) if not set(m.lower().split()) <= allowed]
        if g and not names and not re.search(r"[“\"'][A-Z][^”\"']{2,40}[”\"']", g):
            guide.append(g)
    return {"guide": guide[:reply_policy.GUIDE_MAX], "why": str(out.get("why") or "")[:300]}


async def _study(pid: str, since_id: int) -> Optional[str]:
    prof = get_user_profile(pid)
    if not prof:
        return None
    pairs = _recent_exchanges(pid, since_id, SAMPLE)
    if len(pairs) < MIN_NEW_REPLIES:
        return None
    _state["current"] = prof.get("display_name") or pid
    score, notes = await _score(prof, pairs)
    if not score:
        return None
    policy = reply_policy.load()
    entry = dict(policy["profiles"].get(pid) or {})
    history = list(entry.get("history") or [])
    pending = entry.get("pending")
    verdict = "first look"
    if pending:
        # The trial guide was live for these replies: keep it only if it did at least as well as the one before
        if score >= float(pending.get("baseline", 0)):
            verdict = f"kept trial guide ({pending.get('baseline')} -> {score})"
        else:
            verdict = f"reverted trial guide ({pending.get('baseline')} -> {score})"
            entry["guide"] = pending.get("previous") or []
        entry.pop("pending", None)
    # Plain facts the filter can act on without a model. Emojis only change when the person said so themselves.
    asked = " ".join(str(r) for r in (prof.get("style_requests") or [])).lower()
    if re.search(r"\b(no|without|stop|don't|dont|never)\b[^.]{0,20}emoji", asked):
        entry["emoji"] = "none"
    elif re.search(r"\b(more|use|lots of|add)\b[^.]{0,20}emoji", asked):
        entry["emoji"] = "any"
    else:
        entry.pop("emoji", None)
    try:
        tw = int(notes.get("typical_good_length_words") or 0)
        if 8 <= tw <= 400:
            cap_w = 200 if reply_policy.wants_long(prof) else reply_policy.MAX_TARGET_WORDS
            tw = min(cap_w, max(18, tw))
            prev_tw = min(cap_w, int(entry.get("target_words") or tw))
            entry["target_words"] = int(round(prev_tw * 0.5 + tw * 0.5))
    except (TypeError, ValueError):
        pass
    phrases = [str(p).strip()[:80] for p in (notes.get("overused_phrases") or []) if 6 <= len(str(p).strip()) <= 80]
    replies_text = " ".join(p["reply"].lower() for p in pairs)
    # Only phrases that really recur (at least 3 times in these replies) are filtered
    entry["avoid_phrases"] = [p for p in dict.fromkeys(phrases + list(entry.get("avoid_phrases") or []))
                              if replies_text.count(p.lower()) >= 3][:8]
    # Propose the next trial
    current = list(entry.get("guide") or [])
    prop = await _propose(prof, current, notes)
    if prop["guide"] and prop["guide"] != current:
        entry["pending"] = {"baseline": score, "previous": current, "since": time.time(), "why": prop["why"]}
        entry["guide"] = prop["guide"]
        entry["version"] = int(entry.get("version") or 0) + 1
    entry["score"] = score
    entry["updated_at"] = time.time()
    entry["last_notes"] = {"problems": (notes.get("problems") or [])[:5], "works": (notes.get("works") or [])[:5],
                           "weakest": (notes.get("weakest") or [])[:2], "thumbs": notes.get("thumbs")}
    history.append({"at": time.time(), "score": score, "verdict": verdict, "version": entry.get("version", 0)})
    entry["history"] = history[-8:]
    policy = reply_policy.load()  # re-read: another pass or the host may have changed it meanwhile
    policy["profiles"][pid] = entry
    reply_policy.save(policy)
    return f"{prof.get('display_name')}: {score}/10, {verdict}"


async def run_pass() -> List[str]:
    if _state["running"]:
        return []
    _state["running"] = True
    done: List[str] = []
    try:
        st = _load_state()
        since = int(st.get("since_id") or 0)
        people = _active_profiles(since)
        if not people:
            return []
        if not await server_llm.ensure_running():
            _state["last_error"] = "the server model didn't start"
            return []
        for pid in people:
            try:
                res = await _study(pid, since)
                if res:
                    done.append(res)
                    print(f"[optimizer] {res}", flush=True)
            except Exception as exc:
                _state["last_error"] = f"{pid}: {str(exc)[:200]}"
                print(f"[optimizer] {pid} skipped: {str(exc)[:200]}", flush=True)
        st = _load_state()
        st["since_id"] = _max_message_id()
        _save_state(st)
        _state["passes"] += 1
        _state["last_error"] = ""
        return done
    finally:
        _state["running"] = False
        _state["current"] = ""
        _state["last_pass"] = time.time()


async def loop() -> None:
    await asyncio.sleep(120)
    while True:
        try:
            if enabled():
                await run_pass()
        except Exception as exc:
            _state["last_error"] = str(exc)[:200]
        await asyncio.sleep(PASS_EVERY_SEC)


def start_background() -> None:
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(loop())


def status() -> Dict[str, Any]:
    policy = reply_policy.load()
    people = []
    for pid, e in (policy.get("profiles") or {}).items():
        prof = get_user_profile(pid) or {}
        people.append({"profile_id": pid, "name": prof.get("display_name") or pid, "score": e.get("score"),
                       "version": e.get("version", 0), "guide": e.get("guide") or [], "trial": bool(e.get("pending")),
                       "target_words": e.get("target_words"), "emoji": e.get("emoji"),
                       "avoid_phrases": e.get("avoid_phrases") or [], "updated_at": e.get("updated_at"),
                       "history": e.get("history") or [], "notes": e.get("last_notes") or {}})
    people.sort(key=lambda p: -(p.get("updated_at") or 0))
    return {"available": available(), "enabled": enabled(), "running": _state["running"], "current": _state["current"],
            "last_pass": _state["last_pass"], "last_error": _state["last_error"], "every_min": PASS_EVERY_SEC // 60,
            "model": server_llm.status().get("file") or "", "people": people}
