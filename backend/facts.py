"""
What PixelBro knows about each person: short facts ("their sister is called Ana", "allergic to peanuts"), kept per
person and private to them (table profile_facts, created in database.init_db).

Saved three ways:
- right away when someone asks PixelBro to remember something ("remember that my sister is called Ana") or to forget
  it ("forget that I live in Denver") - capture(), called by the chat pipeline before the reply;
- by the server's dossier keeper (backend/dossier_keeper.py), which reads their new messages shortly after they go
  quiet and adds, confirms, corrects or retires facts;
- by hand in the dossier editor (pinned: the keeper never rewrites or retires those).

Recalled two ways (backend/orchestrator.py):
- core facts (asked-for and most-mentioned ones, in a stable order) sit in the system prompt's speaker profile, so the
  prompt cache keeps working between messages;
- facts that match the newest message (shared words, weighted by rarity) ride along with that message.

Privacy: facts only ever reach the person's own replies and dossier views (and the Host's). A fact learned in their
own locked chat (scope "private") is only used in their locked or private chats, never in a shared chat where
others would read the reply.
"""
import math
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .database import get_conn

CATEGORIES: List[Tuple[str, str]] = [
    ("identity", "About them"),
    ("people", "People & pets"),
    ("work", "Work & school"),
    ("interests", "Interests"),
    ("preferences", "Likes & dislikes"),
    ("routine", "Routine"),
    ("health", "Health"),
    ("other", "Other"),
]
CATEGORY_IDS = [c for c, _ in CATEGORIES]
SOURCES = ("asked", "chat", "hand")
MAX_FACTS = 150  # per person; the least useful unpinned ones go first
CORE_MAX = 12  # facts always in the system prompt
RELEVANT_MAX = 6  # extra facts that match the newest message
FACT_MAX_CHARS = 240

_STOP = set("""a an the and or but if so of to in on at for with without from by as is are was were be been being am
it its it's this that these those there here then than too very just really also still even ever never not no nor
i me my mine myself you your yours we us our they them their theirs he him his she her hers who whom whose what which
when where why how all any some each every both few more most other such own same can can't could would should will
won't shall may might must do does did done doing have has had having get got gets getting make made like likes liked
about into over under up down out off again once only now one two lot lots thing things stuff really pretty kind sort
yeah yes okay ok oh hey hi hello please thanks thank want wants wanted need needs know think thought say said tell
told going gonna wanna let lets let's ill i'll i'm i've i'd im ive id you're you've you'd youre dont don't doesn't
didn't isn't aren't wasn't weren't haven't hasn't hadn't cant couldn't wouldn't shouldn't pixelbro bro dude""".split())


# ------------------------------------------------------------------ text helpers
def normalize(text: str) -> str:
    t = re.sub(r"[^\w\s']", " ", (text or "").lower())
    t = re.sub(r"^(?:that|this)\s+", "", re.sub(r"\s+", " ", t).strip())
    return t


def _stem(w: str) -> str:
    for suf in ("'s", "ing", "ies", "ed", "es", "s"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


def tokens(text: str) -> List[str]:
    return [_stem(w) for w in re.findall(r"[a-z0-9][a-z0-9']+", (text or "").lower()) if w not in _STOP and len(w) > 2]


def similar(a: str, b: str) -> bool:
    """Same fact in other words (or one contains the other)."""
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return False
    if na == nb or (min(len(na), len(nb)) >= 14 and (na in nb or nb in na)):
        return True
    ta, tb = set(tokens(a)), set(tokens(b))
    if not ta or not tb:
        return False
    return len(ta & tb) / len(ta | tb) >= 0.75


_PRONOUNS = [
    (r"\bI am\b", "they are"), (r"\bI'm\b", "they're"), (r"\bIm\b", "they're"), (r"\bI've\b", "they've"),
    (r"\bI have\b", "they have"), (r"\bI'd\b", "they'd"), (r"\bI'll\b", "they'll"), (r"\bI was\b", "they were"),
    (r"\bmyself\b", "themselves"), (r"\bmine\b", "theirs"), (r"\bmy\b", "their"), (r"\bme\b", "them"), (r"\bI\b", "they"),
    (r"\byou're\b", "PixelBro is"), (r"\byour\b", "PixelBro's"), (r"\byou\b", "PixelBro"),
]


def third_person(text: str) -> str:
    """'my sister is Ana' -> 'their sister is Ana' (facts are read by PixelBro about the person)."""
    t = text.strip()
    for pat, rep in _PRONOUNS:
        t = re.sub(pat, rep, t, flags=re.IGNORECASE)
    t = re.sub(r"\s+", " ", t).strip(" .;,-")
    return (t[:1].upper() + t[1:])[:FACT_MAX_CHARS] if t else ""


_CAT_RULES = [
    ("people", r"\b(wife|husband|partner|girlfriend|boyfriend|fianc[eé]e?|son|daughter|kids?|children|child|mom|mum|mother|dad|father|"
               r"parents?|brother|sister|sibling|friend|cousin|aunt|uncle|grand(?:ma|pa|mother|father)|niece|nephew|dog|cat|pet|puppy|kitten|baby|family|roommate)\b"),
    ("identity", r"\b(name|named|called|birthday|born|years? old|age|live[sd]? in|living in|from|moved to|hometown|pronouns?|nationality|address)\b"),
    ("health", r"\b(allerg\w*|diet|vegan|vegetarian|gluten|lactose|medic\w*|doctor|sick|ill|injur\w*|pain|surgery|therapy|anxiety|"
               r"depress\w*|diabet\w*|blood|pregnan\w*|sleep|insomnia|asthma|sober|caffeine)\b"),
    ("work", r"\b(work|works|working|job|boss|office|company|project|client|career|shift|colleague|coworker|business|startup|"
             r"school|class|classes|study|studies|studying|degree|college|university|exam|homework|teacher|student|engineer|developer)\b"),
    ("routine", r"\b(every (?:day|morning|night|evening|week|weekend)|usually|wakes? up|bedtime|gym|workout|commute|weekends?|"
                r"mondays?|tuesdays?|wednesdays?|thursdays?|fridays?|saturdays?|sundays?|schedule|routine|mornings?|nights?)\b"),
    ("interests", r"\b(hobby|hobbies|plays?|playing|game|games|gaming|music|band|movies?|films?|books?|reading|sports?|collect\w*|"
                  r"draw\w*|paint\w*|guitar|piano|anime|cars?|bikes?|motorcycles?|cook\w*|bak\w*|hik\w*|travel\w*|fish\w*|garden\w*)\b"),
    ("preferences", r"\b(likes?|loves?|hates?|prefers?|favou?rite|enjoys?|can't stand|dislikes?|into|fan of|allergic)\b"),
]


def guess_category(text: str) -> str:
    t = (text or "").lower()
    for cat, pat in _CAT_RULES:
        if re.search(pat, t):
            return cat
    return "other"


def clean_category(cat: Any) -> str:
    c = str(cat or "").strip().lower()
    aliases = {"about": "identity", "personal": "identity", "family": "people", "relationships": "people", "pets": "people",
               "job": "work", "school": "work", "hobbies": "interests", "likes": "preferences", "dislikes": "preferences",
               "habits": "routine", "schedule": "routine", "medical": "health"}
    c = aliases.get(c, c)
    return c if c in CATEGORY_IDS else "other"


def clean_fact(text: Any) -> str:
    """One line, no markup or bracketed labels (it goes into a prompt), at most FACT_MAX_CHARS."""
    t = re.sub(r"[\[\]<>{}`]", "", str(text or ""))
    t = re.sub(r"\s+", " ", t).strip(" .;,-\"'")
    return t[:FACT_MAX_CHARS]


# ------------------------------------------------------------------ storage
def _row(r: Any) -> Dict[str, Any]:
    d = dict(r)
    d["pinned"] = bool(d.get("pinned"))
    return d


def list_for(profile_id: str) -> List[Dict[str, Any]]:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM profile_facts WHERE profile_id = ? ORDER BY id", (profile_id,)).fetchall()
    conn.close()
    return [_row(r) for r in rows]


def get(fact_id: int) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    r = conn.execute("SELECT * FROM profile_facts WHERE id = ?", (fact_id,)).fetchone()
    conn.close()
    return _row(r) if r else None


def count_for(profile_id: str) -> int:
    conn = get_conn()
    n = conn.execute("SELECT COUNT(*) FROM profile_facts WHERE profile_id = ?", (profile_id,)).fetchone()[0]
    conn.close()
    return int(n)


def add(profile_id: str, fact: str, category: Optional[str] = None, source: str = "chat", scope: str = "shared",
        pinned: Optional[bool] = None) -> Optional[Dict[str, Any]]:
    """Saves a fact, or folds it into the same fact already known (counts another mention, keeps the more specific
    wording, a fact said in a shared chat stops being private). Returns the row with "created" True/False."""
    text = clean_fact(fact)
    if not profile_id or len(text) < 4:
        return None
    src = source if source in SOURCES else "chat"
    pin = (src in ("asked", "hand")) if pinned is None else bool(pinned)
    scp = "private" if scope == "private" else "shared"
    cat = clean_category(category) if category else guess_category(text)
    now = time.time()
    for f in list_for(profile_id):
        if not similar(f["fact"], text):
            continue
        # Asked for or written by hand: the newer wording wins (it's often a correction). From chat: keep the more specific.
        new_text = text if src in ("hand", "asked") or (len(text) > len(f["fact"]) and normalize(f["fact"]) in normalize(text)) else f["fact"]
        new_scope = "shared" if (scp == "shared" or f["scope"] == "shared") else "private"
        conn = get_conn()
        conn.execute(
            "UPDATE profile_facts SET fact = ?, norm = ?, scope = ?, pinned = ?, mentions = mentions + 1, last_seen_at = ?, "
            "updated_at = ?, category = ? WHERE id = ?",
            (new_text, normalize(new_text), new_scope, int(f["pinned"] or pin), now, now,
             cat if (src == "hand" and category) else f["category"], f["id"]))
        conn.commit()
        conn.close()
        out = get(f["id"]) or f
        return {**out, "created": False}
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO profile_facts (profile_id, category, fact, norm, source, scope, pinned, mentions, created_at, updated_at, "
        "last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
        (profile_id, cat, text, normalize(text), src, scp, int(pin), now, now, now))
    fid = cur.lastrowid
    conn.commit()
    conn.close()
    _trim(profile_id)
    row = get(fid)
    return {**row, "created": True} if row else None


def update(fact_id: int, fact: Optional[str] = None, category: Optional[str] = None, scope: Optional[str] = None,
           pinned: Optional[bool] = True) -> Optional[Dict[str, Any]]:
    cur = get(fact_id)
    if not cur:
        return None
    text = clean_fact(fact) if fact is not None else cur["fact"]
    if len(text) < 4:
        return None
    conn = get_conn()
    conn.execute(
        "UPDATE profile_facts SET fact = ?, norm = ?, category = ?, scope = ?, pinned = ?, updated_at = ? WHERE id = ?",
        (text, normalize(text), clean_category(category) if category is not None else cur["category"],
         ("private" if scope == "private" else "shared") if scope is not None else cur["scope"],
         int(pinned if pinned is not None else cur["pinned"]), time.time(), fact_id))
    conn.commit()
    conn.close()
    return get(fact_id)


def delete(fact_id: int) -> bool:
    conn = get_conn()
    n = conn.execute("DELETE FROM profile_facts WHERE id = ?", (fact_id,)).rowcount
    conn.commit()
    conn.close()
    return n > 0


def delete_all(profile_id: str) -> int:
    conn = get_conn()
    n = conn.execute("DELETE FROM profile_facts WHERE profile_id = ?", (profile_id,)).rowcount
    conn.commit()
    conn.close()
    return n


def move_all(from_pid: str, to_pid: str) -> int:
    """Profiles merged: the facts go along (duplicates fold into the target's)."""
    moved = 0
    for f in list_for(from_pid):
        if add(to_pid, f["fact"], f["category"], f["source"], f["scope"], f["pinned"]):
            moved += 1
    delete_all(from_pid)
    return moved


def _value(f: Dict[str, Any], now: float) -> float:
    age_days = max(0.0, (now - float(f.get("last_seen_at") or f.get("created_at") or now)) / 86400)
    used_days = max(0.0, (now - float(f.get("last_used_at") or 0)) / 86400) if f.get("last_used_at") else 365.0
    return (10.0 if f.get("pinned") else 0.0) + math.log1p(int(f.get("mentions") or 1)) * 2 - age_days / 60 - used_days / 120


def _trim(profile_id: str) -> None:
    facts = list_for(profile_id)
    if len(facts) <= MAX_FACTS:
        return
    now = time.time()
    drop = sorted((f for f in facts if not f["pinned"]), key=lambda f: _value(f, now))[: len(facts) - MAX_FACTS]
    conn = get_conn()
    conn.executemany("DELETE FROM profile_facts WHERE id = ?", [(f["id"],) for f in drop])
    conn.commit()
    conn.close()


def mark_used(ids: Iterable[int]) -> None:
    ids = [int(i) for i in ids]
    if not ids:
        return
    conn = get_conn()
    conn.executemany("UPDATE profile_facts SET last_used_at = ? WHERE id = ?", [(time.time(), i) for i in ids])
    conn.commit()
    conn.close()


# ------------------------------------------------------------------ recall
def usable(profile_id: str, private_ok: bool) -> List[Dict[str, Any]]:
    return [f for f in list_for(profile_id) if private_ok or f["scope"] != "private"]


def core(profile_id: str, private_ok: bool, limit: int = CORE_MAX) -> List[Dict[str, Any]]:
    """The facts that always ride in the system prompt: asked-for/hand-written ones first, then the most mentioned.
    Returned in saving order so the prompt only changes when the facts do (prompt cache)."""
    facts = usable(profile_id, private_ok)
    ranked = sorted(facts, key=lambda f: (not f["pinned"], -int(f.get("mentions") or 1), -float(f.get("last_seen_at") or 0)))
    return sorted(ranked[:limit], key=lambda f: f["id"])


_RECALL_ALL_RE = re.compile(
    r"\b(?:what|everything|anything|things?)\b[^.?!]{0,40}\b(?:know|remember|learned|saved|stored|have)\b[^.?!]{0,25}\b(?:about|on|of)\s+(?:me|myself)\b"
    r"|\btell me about (?:me|myself)\b|\bwhat(?:'s| is) in my (?:dossier|profile|file)\b|\bmy (?:dossier|profile)\b",
    re.IGNORECASE)


def wants_everything(prompt: str) -> bool:
    return bool(_RECALL_ALL_RE.search(prompt or ""))


def relevant(profile_id: str, text: str, private_ok: bool, exclude: Iterable[int] = (), limit: int = RELEVANT_MAX) -> List[Dict[str, Any]]:
    """Facts sharing meaningful words with `text` (rarer words count more), best first."""
    q = set(tokens(text))
    if not q:
        return []
    skip = set(exclude)
    facts = [f for f in usable(profile_id, private_ok) if f["id"] not in skip]
    if not facts:
        return []
    toks = {f["id"]: set(tokens(f["fact"])) for f in facts}
    df: Dict[str, int] = {}
    for ts in toks.values():
        for w in ts:
            df[w] = df.get(w, 0) + 1
    n = len(facts)
    scored = []
    for f in facts:
        hit = q & toks[f["id"]]
        if not hit or not any(len(w) >= 4 for w in hit):
            continue
        score = sum(math.log(1 + n / df[w]) for w in hit) / math.sqrt(max(1, len(toks[f["id"]])))
        scored.append((score, f))
    scored.sort(key=lambda x: -x[0])
    return [f for s, f in scored[:limit] if s >= 0.2]


def recall_block(profile_id: str, name: str, prompt: str, private_ok: bool, core_ids: Iterable[int]) -> Tuple[str, List[int]]:
    """The context block for the newest message: facts that match it (or all of them when the person asks what
    PixelBro knows about them). ('', []) when nothing fits."""
    if wants_everything(prompt):
        picked = usable(profile_id, private_ok)[:60]
        head = f"[Everything you know about {name}: facts they've shared with you]"
    else:
        picked = relevant(profile_id, prompt, private_ok, exclude=core_ids)
        head = f"[What you know about {name} that may matter here]"
    if not picked:
        return "", []
    lines = "\n".join(f"- {f['fact']}" for f in picked)
    return f"{head}\n{lines}", [f["id"] for f in picked]


# ------------------------------------------------------------------ explicit requests in chat
_REMEMBER_RE = re.compile(
    r"\b(?:(?:hey\s+)?(?:pixelbro|bro)[,\s]+)?(?:(?:please|pls|can\s+you|could\s+you|would\s+you|will\s+you)\s+)?"
    r"(?:remember|memori[sz]e|keep\s+in\s+mind|don'?t\s+forget|never\s+forget|make\s+a\s+note|take\s+a\s+note|note|save\s+(?:this|that))"
    r"(?:\s+(?:that|this)(?:\s*:\s*|\s+)|\s*:\s*)(?P<fact>\S[^.!?\n]{3,299})",
    re.IGNORECASE)
# "I can't remember that...", "do you remember that...", "you'll never forget that...": not a request to save anything
_NOT_A_REQUEST_BEFORE = re.compile(
    r"(?:\b(?:i|i'll|i'd|i'm|im|you|you'll|we|they|he|she|it|can't|cant|cannot|don't|dont|didn't|didnt|won't|wont|not|"
    r"to|do|did|does|still|always|ever|might|may|must|should|could|would)\s*)$", re.IGNORECASE)
_FORGET_RE = re.compile(
    r"\b(?:please\s+)?(?:forget|stop\s+remembering|unlearn|erase|delete|remove)\s+"
    r"(?:that|the\s+fact\s+that|about|what\s+i\s+(?:said|told\s+you)\s+about)\s+(?P<q>\S[^.!?\n]{2,199})",
    re.IGNORECASE)
_NOT_A_FACT_RE = re.compile(
    r"^(?:to\b|time\b|day\b|night\b|one\b|song\b|movie\b|when\b|how\b|what\b|where\b|who\b|why\b|it\b|me\b|you\b|this\b$)",
    re.IGNORECASE)


def capture(profile_id: str, prompt: str, scope: str) -> Dict[str, List[Dict[str, Any]]]:
    """Explicit 'remember that ...' / 'forget that ...' in a message: saved or removed right away (pinned, so the
    background keeper never drops it). Questions ('do you remember that ...?') and reminders ('remember to ...',
    which are tasks) are left alone."""
    out: Dict[str, List[Dict[str, Any]]] = {"saved": [], "forgot": []}
    text = (prompt or "").strip()
    if not profile_id or not text or len(text) > 1500:
        return out
    if re.match(r"^\s*(?:do|did|does)\s+(?:you|pixelbro)\s+(?:still\s+)?remember\b", text, re.IGNORECASE):
        return out
    for m in _FORGET_RE.finditer(text):
        q = m.group("q").strip()
        if q.lower() in ("it", "that", "this", "everything", "all of it") or len(tokens(q)) == 0:
            continue
        out["forgot"].extend(forget(profile_id, q))
    if out["forgot"]:
        return out
    for m in _REMEMBER_RE.finditer(text):
        if _NOT_A_REQUEST_BEFORE.search(text[:m.start()]):
            continue
        raw = m.group("fact").strip()
        if _NOT_A_FACT_RE.match(raw) or raw.endswith("?") or text[m.end():m.end() + 1] == "?":
            continue
        fact = third_person(raw)
        if len(tokens(fact)) == 0:
            continue
        row = add(profile_id, fact, None, "asked", "private" if scope == "personal" else "shared")
        if row:
            out["saved"].append(row)
    return out


def forget(profile_id: str, query: str) -> List[Dict[str, Any]]:
    """Removes the facts that best match `query` (all strong matches, at least half of its meaningful words)."""
    q = set(tokens(third_person(query)) or tokens(query))
    if not q:
        return []
    removed = []
    for f in list_for(profile_id):
        ft = set(tokens(f["fact"]))
        if not ft:
            continue
        overlap = len(q & ft)
        if overlap and (overlap / len(q) >= 0.5 or similar(f["fact"], query)):
            if delete(f["id"]):
                removed.append(f)
    return removed


def public(f: Dict[str, Any]) -> Dict[str, Any]:
    """A fact as the dossier editor shows it."""
    return {k: f.get(k) for k in ("id", "category", "fact", "source", "scope", "pinned", "mentions", "created_at",
                                  "updated_at", "last_seen_at", "last_used_at")}
