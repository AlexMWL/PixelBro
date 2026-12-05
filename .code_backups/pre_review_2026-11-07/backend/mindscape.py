"""
The Mindscape: what PixelBro has learned on its own through the Elevation Protocol, kept for the Host's and admins'
oversight and searched by the chat (retrieval-augmented generation), like the file library.

- mindscape_entries: one learning note per research session: the question PixelBro set out to answer, what it
  learned (summary, key facts, follow-up questions) and the sources it cited.
- mindscape_sources: every web page PixelBro tried to read and what happened (read, or skipped because of robots.txt,
  an AI opt-out, a bot check, ...), with the notes it took from the page.
- mindscape_seen: every address a page was known by (the one requested, where it redirected to, its canonical
  address). Nothing in here is ever fetched again: PixelBro never reads the same source twice.
- mindscape_runs: each research session's activity log.
- mindscape_fts: SQLite FTS5 index over the notes (porter stemming, BM25 ranking) that the chat searches.
"""

import json
import math
import re
import secrets
import time
from typing import Any, Dict, Iterable, List, Optional

from .database import get_conn
from . import library

_ID_RE = re.compile(r"^m_[0-9a-f]{12}$")
_RUN_RE = re.compile(r"^r_[0-9a-f]{12}$")
_STOPWORDS = library._STOPWORDS | set(
    "learn learned learnt learning know knew research researched study studied think thought mindscape pixelbro "
    "lately recently today yesterday something anything thing things".split()
)
READ_STATUSES = ("read",)

_ready = False


def _ensure() -> None:
    global _ready
    if _ready:
        return
    conn = get_conn()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS mindscape_entries (
            entry_id TEXT PRIMARY KEY,
            topic TEXT NOT NULL,                -- what was studied: the owner's topic, or the subject PixelBro found
            question TEXT DEFAULT '',           -- the specific question this session looked into
            title TEXT NOT NULL,                -- headline of what was learned
            summary TEXT NOT NULL,              -- markdown, citing sources as [1], [2]
            key_facts TEXT DEFAULT '[]',        -- JSON list
            next_questions TEXT DEFAULT '[]',   -- JSON list: what to look into next time
            sources TEXT DEFAULT '[]',          -- JSON list of {n, url, title, domain}
            mode TEXT NOT NULL,                 -- 'topics' (owner's topic) | 'discovery'
            focus TEXT DEFAULT '',              -- the owner's topic text when mode = 'topics'
            model TEXT DEFAULT '',
            run_id TEXT DEFAULT '',
            created_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_mindscape_entries_created ON mindscape_entries (created_at);
        CREATE INDEX IF NOT EXISTS idx_mindscape_entries_focus ON mindscape_entries (focus, created_at);
        CREATE TABLE IF NOT EXISTS mindscape_sources (
            url TEXT PRIMARY KEY,               -- normalized address that was requested
            domain TEXT NOT NULL,
            title TEXT DEFAULT '',
            status TEXT NOT NULL,               -- read | robots | optout | blocked | http | network | thin | offtopic | duplicate | ...
            detail TEXT DEFAULT '',
            fingerprint TEXT DEFAULT '',        -- of the page text, to spot the same article at another address
            notes TEXT DEFAULT '',              -- the facts PixelBro took from the page
            entry_id TEXT DEFAULT '',
            run_id TEXT DEFAULT '',
            fetched_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_mindscape_sources_fp ON mindscape_sources (fingerprint);
        CREATE INDEX IF NOT EXISTS idx_mindscape_sources_time ON mindscape_sources (fetched_at);
        CREATE TABLE IF NOT EXISTS mindscape_seen (
            url TEXT PRIMARY KEY,               -- normalized address
            source_url TEXT NOT NULL,           -- the mindscape_sources row it belongs to
            seen_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS mindscape_runs (
            run_id TEXT PRIMARY KEY,
            trigger TEXT NOT NULL,              -- schedule | manual
            mode TEXT DEFAULT '',
            topic TEXT DEFAULT '',
            question TEXT DEFAULT '',
            status TEXT NOT NULL,               -- running | learned | nothing_new | failed | stopped | skipped
            detail TEXT DEFAULT '',
            entry_id TEXT DEFAULT '',
            pages_read INTEGER DEFAULT 0,
            log TEXT DEFAULT '[]',
            started_at REAL NOT NULL,
            finished_at REAL
        );
        CREATE INDEX IF NOT EXISTS idx_mindscape_runs_started ON mindscape_runs (started_at);
        CREATE VIRTUAL TABLE IF NOT EXISTS mindscape_fts USING fts5(
            text, entry_id UNINDEXED, part UNINDEXED, tokenize = 'porter unicode61'
        );
        """
    )
    conn.commit()
    conn.close()
    _ready = True


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def _loads(value: Any, default: Any) -> Any:
    try:
        out = json.loads(value) if isinstance(value, str) and value else default
    except ValueError:
        return default
    return out if isinstance(out, type(default)) else default


# ---------------------------------------------------------------- sources & "never read twice"

def seen_set(urls: Iterable[str]) -> set:
    """Which of these normalized addresses PixelBro has already visited (or knows as another page's address)."""
    _ensure()
    urls = [u for u in dict.fromkeys(urls) if u]
    if not urls:
        return set()
    out: set = set()
    conn = get_conn()
    for i in range(0, len(urls), 400):
        part = urls[i : i + 400]
        rows = conn.execute(f"SELECT url FROM mindscape_seen WHERE url IN ({','.join('?' * len(part))})", part).fetchall()
        out.update(r["url"] for r in rows)
    conn.close()
    return out


def is_seen(url: str) -> bool:
    return bool(url) and url in seen_set([url])


def mark_seen(urls: Iterable[str], source_url: str) -> None:
    _ensure()
    now = time.time()
    rows = [(u, source_url, now) for u in dict.fromkeys(urls) if u]
    if not rows:
        return
    conn = get_conn()
    conn.executemany("INSERT OR IGNORE INTO mindscape_seen (url, source_url, seen_at) VALUES (?, ?, ?)", rows)
    conn.commit()
    conn.close()


def fingerprint_seen(fingerprint: str) -> Optional[str]:
    """The address of a page already read with exactly this text, if any."""
    if not fingerprint:
        return None
    _ensure()
    conn = get_conn()
    r = conn.execute(
        "SELECT url FROM mindscape_sources WHERE fingerprint = ? AND status = 'read' LIMIT 1", (fingerprint,)
    ).fetchone()
    conn.close()
    return r["url"] if r else None


def record_source(
    url: str,
    domain: str,
    status: str,
    run_id: str,
    title: str = "",
    detail: str = "",
    fingerprint: str = "",
    notes: str = "",
) -> None:
    _ensure()
    conn = get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO mindscape_sources (url, domain, title, status, detail, fingerprint, notes, entry_id, run_id, fetched_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?)",
        (url, domain[:120], (title or "")[:300], status, (detail or "")[:400], fingerprint, (notes or "")[:6000], run_id, time.time()),
    )
    conn.commit()
    conn.close()


def recent_domains(runs: int = 3) -> set:
    """Sites read in the last few sessions (beyond Wikipedia), so new sessions lean toward other sites."""
    _ensure()
    conn = get_conn()
    ids = [r["run_id"] for r in conn.execute("SELECT run_id FROM mindscape_runs ORDER BY started_at DESC LIMIT ?", (runs,)).fetchall()]
    out: set = set()
    if ids:
        rows = conn.execute(
            f"SELECT DISTINCT domain FROM mindscape_sources WHERE status = 'read' AND run_id IN ({','.join('?' * len(ids))})", ids
        ).fetchall()
        out = {r["domain"] for r in rows}
    conn.close()
    return out


def list_sources(limit: int = 400) -> List[Dict[str, Any]]:
    """Visited pages, newest first, with the session they belong to and that session's note (if it learned one)."""
    _ensure()
    conn = get_conn()
    rows = conn.execute(
        "SELECT s.url, s.domain, s.title, s.status, s.detail, s.entry_id, s.run_id, s.fetched_at,"
        " r.topic AS run_topic, r.question AS run_question, r.status AS run_status, r.entry_id AS run_entry_id,"
        " r.started_at AS run_started, e.title AS note_title"
        " FROM mindscape_sources s LEFT JOIN mindscape_runs r ON r.run_id = s.run_id"
        " LEFT JOIN mindscape_entries e ON e.entry_id = COALESCE(NULLIF(s.entry_id, ''), r.entry_id)"
        " ORDER BY s.fetched_at DESC LIMIT ?",
        (max(1, min(2000, limit)),),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- learning notes

def _index_entry(conn: Any, entry: Dict[str, Any], source_notes: List[Dict[str, Any]]) -> None:
    conn.execute("DELETE FROM mindscape_fts WHERE entry_id = ?", (entry["entry_id"],))
    parts: List[str] = []
    head = f"{entry['title']}\nTopic: {entry['topic']}\nQuestion: {entry.get('question', '')}\n\n{entry['summary']}"
    parts += library.chunk_text(head)
    facts = entry.get("key_facts") or []
    if facts:
        parts += library.chunk_text(f"{entry['title']}: key facts\n" + "\n".join(f"- {f}" for f in facts))
    for s in source_notes:
        if s.get("notes"):
            parts += library.chunk_text(f"{entry['title']}: from {s.get('title') or s.get('domain')} ({s.get('domain')})\n{s['notes']}")
    conn.executemany(
        "INSERT INTO mindscape_fts (text, entry_id, part) VALUES (?, ?, ?)",
        [(p, entry["entry_id"], i) for i, p in enumerate(parts) if p.strip()],
    )


def save_entry(
    topic: str,
    question: str,
    title: str,
    summary: str,
    key_facts: List[str],
    next_questions: List[str],
    sources: List[Dict[str, Any]],
    mode: str,
    focus: str,
    model: str,
    run_id: str,
    source_notes: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Stores a learning note, links the sources it used and indexes it for the chat."""
    _ensure()
    entry = {
        "entry_id": _new_id("m"),
        "topic": topic[:200],
        "question": question[:300],
        "title": title[:200],
        "summary": summary[:6000],
        "key_facts": [str(f)[:400] for f in key_facts][:12],
        "next_questions": [str(q)[:300] for q in next_questions][:6],
        "sources": sources[:8],
        "mode": mode,
        "focus": focus[:200],
        "model": model[:120],
        "run_id": run_id,
        "created_at": time.time(),
    }
    conn = get_conn()
    conn.execute(
        "INSERT INTO mindscape_entries (entry_id, topic, question, title, summary, key_facts, next_questions, sources, mode, focus, model, run_id, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            entry["entry_id"], entry["topic"], entry["question"], entry["title"], entry["summary"],
            json.dumps(entry["key_facts"]), json.dumps(entry["next_questions"]), json.dumps(entry["sources"]),
            entry["mode"], entry["focus"], entry["model"], entry["run_id"], entry["created_at"],
        ),
    )
    urls = [s["url"] for s in source_notes if s.get("url")]
    if urls:
        conn.execute(
            f"UPDATE mindscape_sources SET entry_id = ? WHERE url IN ({','.join('?' * len(urls))})", [entry["entry_id"], *urls]
        )
    _index_entry(conn, entry, source_notes)
    conn.commit()
    conn.close()
    return entry


def _entry_row(r: Any) -> Dict[str, Any]:
    d = dict(r)
    d["key_facts"] = _loads(d.get("key_facts"), [])
    d["next_questions"] = _loads(d.get("next_questions"), [])
    d["sources"] = _loads(d.get("sources"), [])
    return d


def get_entry(entry_id: str) -> Optional[Dict[str, Any]]:
    if not _ID_RE.fullmatch(entry_id or ""):
        return None
    _ensure()
    conn = get_conn()
    r = conn.execute("SELECT * FROM mindscape_entries WHERE entry_id = ?", (entry_id,)).fetchone()
    if not r:
        conn.close()
        return None
    entry = _entry_row(r)
    rows = conn.execute(
        "SELECT url, domain, title, status, notes, fetched_at FROM mindscape_sources WHERE entry_id = ? ORDER BY fetched_at",
        (entry_id,),
    ).fetchall()
    conn.close()
    entry["source_notes"] = [dict(x) for x in rows]
    return entry


def list_entries(limit: int = 300) -> List[Dict[str, Any]]:
    _ensure()
    conn = get_conn()
    rows = conn.execute(
        "SELECT entry_id, topic, question, title, summary, sources, mode, focus, model, created_at"
        " FROM mindscape_entries ORDER BY created_at DESC LIMIT ?",
        (max(1, min(1000, limit)),),
    ).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d["sources"] = _loads(d.get("sources"), [])
        d["source_count"] = len(d["sources"])
        d["excerpt"] = re.sub(r"\s*\[\d+(?:,\s*\d+)*\]", "", d.pop("summary") or "")[:280]
        out.append(d)
    return out


def delete_entry(entry_id: str) -> bool:
    """Forgets a note. Its pages stay on the visited list, so PixelBro doesn't simply read them again."""
    if not _ID_RE.fullmatch(entry_id or ""):
        return False
    _ensure()
    conn = get_conn()
    cur = conn.execute("DELETE FROM mindscape_entries WHERE entry_id = ?", (entry_id,))
    conn.execute("DELETE FROM mindscape_fts WHERE entry_id = ?", (entry_id,))
    conn.execute("UPDATE mindscape_sources SET entry_id = '', notes = '' WHERE entry_id = ?", (entry_id,))
    conn.commit()
    conn.close()
    return cur.rowcount > 0


def forget_all() -> int:
    _ensure()
    conn = get_conn()
    n = conn.execute("SELECT COUNT(*) AS n FROM mindscape_entries").fetchone()["n"]
    conn.execute("DELETE FROM mindscape_entries")
    conn.execute("DELETE FROM mindscape_fts")
    conn.execute("UPDATE mindscape_sources SET entry_id = '', notes = ''")
    conn.commit()
    conn.close()
    return int(n)


def focus_history(focus: str, limit: int = 12) -> List[Dict[str, Any]]:
    """What PixelBro already learned about one of the owner's topics, newest first (for planning the next question)."""
    _ensure()
    conn = get_conn()
    rows = conn.execute(
        "SELECT title, question, next_questions, created_at FROM mindscape_entries WHERE focus = ? COLLATE NOCASE"
        " ORDER BY created_at DESC LIMIT ?",
        (focus, limit),
    ).fetchall()
    conn.close()
    return [{**dict(r), "next_questions": _loads(r["next_questions"], [])} for r in rows]


def last_studied(focus: str) -> float:
    _ensure()
    conn = get_conn()
    r = conn.execute(
        "SELECT MAX(created_at) AS t, COUNT(*) AS n FROM mindscape_entries WHERE focus = ? COLLATE NOCASE", (focus,)
    ).fetchone()
    conn.close()
    return float(r["t"] or 0.0)


def focus_counts() -> Dict[str, Dict[str, Any]]:
    _ensure()
    conn = get_conn()
    rows = conn.execute(
        "SELECT focus, COUNT(*) AS n, MAX(created_at) AS t FROM mindscape_entries WHERE focus != '' GROUP BY focus COLLATE NOCASE"
    ).fetchall()
    conn.close()
    return {r["focus"].lower(): {"notes": int(r["n"]), "last": float(r["t"] or 0)} for r in rows}


def recent_titles(limit: int = 30) -> List[str]:
    _ensure()
    conn = get_conn()
    rows = conn.execute("SELECT title, topic FROM mindscape_entries ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [f"{r['title']} ({r['topic']})" for r in rows]


def recent(limit: int = 5) -> List[Dict[str, Any]]:
    _ensure()
    conn = get_conn()
    rows = conn.execute(
        "SELECT entry_id, title, topic, summary, sources, created_at FROM mindscape_entries ORDER BY created_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d["sources"] = _loads(d.get("sources"), [])
        out.append(d)
    return out


def stats() -> Dict[str, Any]:
    _ensure()
    conn = get_conn()
    notes = conn.execute("SELECT COUNT(*) AS n FROM mindscape_entries").fetchone()["n"]
    by_status = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) AS n FROM mindscape_sources GROUP BY status").fetchall()}
    domains = conn.execute("SELECT COUNT(DISTINCT domain) AS n FROM mindscape_sources WHERE status = 'read'").fetchone()["n"]
    conn.close()
    read = int(by_status.get("read", 0))
    return {
        "notes": int(notes),
        "sources_read": read,
        "sources_skipped": int(sum(by_status.values()) - read),
        "sites": int(domains),
        "by_status": by_status,
    }


# ---------------------------------------------------------------- search (for the chat)

def _terms(query: str) -> List[str]:
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'_-]{2,}", (query or "").lower())
    out: List[str] = []
    for w in words:
        w = w.strip("'_-")
        if len(w) >= 3 and w not in _STOPWORDS and w not in out:
            out.append(w)
    return out[:16]


def search(query: str, limit: int = 2, min_match: Optional[int] = None) -> List[Dict[str, Any]]:
    """The note passages that best match a message. A passage must contain at least half of the message's key
    words (two at least), so small talk never pulls research notes into the prompt. One passage per note."""
    _ensure()
    terms = _terms(query)
    if not terms:
        return []
    need = min_match if min_match is not None else max(2 if len(terms) > 1 else 1, math.ceil(len(terms) * 0.5))
    match = " OR ".join('"' + t.replace('"', "") + '"*' if len(t) > 4 else '"' + t.replace('"', "") + '"' for t in terms)
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT mindscape_fts.text, mindscape_fts.entry_id, mindscape_fts.part, bm25(mindscape_fts) AS score,"
            " e.title, e.topic, e.sources, e.created_at FROM mindscape_fts JOIN mindscape_entries e"
            " ON e.entry_id = mindscape_fts.entry_id WHERE mindscape_fts MATCH ? ORDER BY score LIMIT 40",
            (match,),
        ).fetchall()
    except Exception:
        rows = []
    conn.close()
    hits = []
    for r in rows:
        low = r["text"].lower()
        n = sum(1 for t in terms if (t[:5] if len(t) > 4 else t) in low)
        if n >= need:
            srcs = _loads(r["sources"], [])
            hits.append({
                "entry_id": r["entry_id"], "part": int(r["part"]), "text": r["text"], "title": r["title"],
                "topic": r["topic"], "created_at": r["created_at"], "score": r["score"], "hits": n,
                "domains": list(dict.fromkeys(s.get("domain", "") for s in srcs if s.get("domain")))[:4],
            })
    hits.sort(key=lambda h: (-h["hits"], h["score"]))
    picked, used = [], set()
    for h in hits:
        if h["entry_id"] in used:
            continue
        used.add(h["entry_id"])
        picked.append(h)
        if len(picked) >= limit:
            break
    return picked


# ---------------------------------------------------------------- research sessions

def start_run(trigger: str, mode: str = "") -> str:
    _ensure()
    run_id = _new_id("r")
    conn = get_conn()
    conn.execute(
        "INSERT INTO mindscape_runs (run_id, trigger, mode, status, started_at) VALUES (?, ?, ?, 'running', ?)",
        (run_id, trigger, mode, time.time()),
    )
    conn.commit()
    conn.close()
    return run_id


def update_run(run_id: str, **fields: Any) -> None:
    allowed = {"mode", "topic", "question", "status", "detail", "entry_id", "pages_read", "finished_at"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets or not _RUN_RE.fullmatch(run_id or ""):
        return
    _ensure()
    conn = get_conn()
    conn.execute(
        f"UPDATE mindscape_runs SET {', '.join(f'{k} = ?' for k in sets)} WHERE run_id = ?", [*sets.values(), run_id]
    )
    conn.commit()
    conn.close()


def log_run(run_id: str, line: str) -> None:
    if not _RUN_RE.fullmatch(run_id or ""):
        return
    _ensure()
    conn = get_conn()
    r = conn.execute("SELECT log FROM mindscape_runs WHERE run_id = ?", (run_id,)).fetchone()
    if r:
        log = _loads(r["log"], [])
        log.append({"t": time.time(), "text": line[:400]})
        conn.execute("UPDATE mindscape_runs SET log = ? WHERE run_id = ?", (json.dumps(log[-120:]), run_id))
        conn.commit()
    conn.close()


def finish_run(run_id: str, status: str, detail: str = "", entry_id: str = "", pages_read: int = 0) -> None:
    update_run(run_id, status=status, detail=detail[:400], entry_id=entry_id, pages_read=pages_read, finished_at=time.time())


def list_runs(limit: int = 8) -> List[Dict[str, Any]]:
    _ensure()
    conn = get_conn()
    rows = conn.execute("SELECT * FROM mindscape_runs ORDER BY started_at DESC LIMIT ?", (max(1, min(50, limit)),)).fetchall()
    conn.close()
    return [{**dict(r), "log": _loads(r["log"], [])} for r in rows]


def close_stale_runs() -> None:
    """Sessions still marked running after a restart were cut off by it."""
    _ensure()
    conn = get_conn()
    conn.execute(
        "UPDATE mindscape_runs SET status = 'stopped', detail = 'PixelBro restarted during this session.', finished_at = ?"
        " WHERE status = 'running'",
        (time.time(),),
    )
    conn.commit()
    conn.close()


def topic_last_runs() -> Dict[str, float]:
    """When each of the owner's topics last had a session (learned something or not), by lower-cased topic."""
    _ensure()
    conn = get_conn()
    rows = conn.execute(
        "SELECT topic, MAX(started_at) AS t FROM mindscape_runs WHERE mode = 'topics' AND topic != '' GROUP BY topic COLLATE NOCASE"
    ).fetchall()
    conn.close()
    return {r["topic"].lower(): float(r["t"] or 0) for r in rows}


def known_topics() -> set:
    """Lower-cased subjects PixelBro already has notes on (so discovery picks something new)."""
    _ensure()
    conn = get_conn()
    rows = conn.execute("SELECT DISTINCT topic FROM mindscape_entries").fetchall()
    conn.close()
    return {(r["topic"] or "").lower() for r in rows}


CLOSED_STATUSES = ("optout", "closed", "blocked", "gone")


def closed_domains(days: int = 30) -> set:
    """Sites that recently opted out of AI, turned bots away, showed a bot check or no longer exist: not worth an
    attempt (robots.txt is checked again once this window passes)."""
    _ensure()
    conn = get_conn()
    rows = conn.execute(
        f"SELECT DISTINCT domain FROM mindscape_sources WHERE status IN ({','.join('?' * len(CLOSED_STATUSES))})"
        " AND fetched_at > ? AND detail NOT LIKE '%private address%' AND detail NOT LIKE '%public internet%'",
        (*CLOSED_STATUSES, time.time() - days * 86400),
    ).fetchall()
    conn.close()
    return {r["domain"] for r in rows}
