"""
Every PixelOS app's code change log (2026-11-30, the user's spec: "an internal detailed change log of every change made
and why, so when the model edits the app it knows what's already been done/tried before"; refined the same day: code
updates only, and only for the model's use in managing and developing the app, not shown to people).

One row per update to the app's code: the build (what was asked, the plan, the parts, what was repaired), each change
or fix (what was asked, what the coding model understood, each section it changed and why, new parts and files, lines
changed, review problems it had to fix, the fix-library entries and research it built on), each attempt that failed
(what was tried and why it failed), and undo / going back to a revision (the code was put back). Settings, imports and
other events are not logged here. The editor reads the latest entries right after the request, before the fix library
and its research, so the plan builds on earlier work, doesn't undo deliberate changes and doesn't repeat what failed.
"""
import json
import time
from typing import Any, Dict, List, Optional

from .database import get_conn

KEPT = 200                 # rows per app (the oldest go first)
MODEL_CHARS = 3500         # of the log shown to the coding model
_ready = False
_KIND_WORDS = {"built": "Built", "change": "Changed", "fix": "Fixed", "failed change": "Change failed",
               "failed fix": "Fix failed", "undo": "Undone (code put back)", "restore": "Went back to an earlier revision"}


def _ensure() -> None:
    global _ready
    if _ready:
        return
    conn = get_conn()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS pixelos_changelog (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            app_id TEXT NOT NULL,
            at REAL NOT NULL,
            by_profile TEXT NOT NULL DEFAULT '',
            by_name TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL,
            request TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '',
            details TEXT NOT NULL DEFAULT '{}',
            outcome TEXT NOT NULL DEFAULT 'ok',     -- ok | failed
            error TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_pixelos_changelog_app ON pixelos_changelog(app_id, id);
        """
    )
    conn.commit()
    conn.close()
    _ready = True


def _name(profile_id: str) -> str:
    if not profile_id:
        return ""
    if profile_id == "usr-pixelbro":
        return "PixelBro"
    try:
        from .database import get_user_profile

        return (get_user_profile(profile_id) or {}).get("display_name") or ""
    except Exception:
        return ""


def record(app_id: str, kind: str, by_profile: str = "", summary: str = "", request: str = "",
           details: Optional[Dict[str, Any]] = None, outcome: str = "ok", error: str = "", by_name: str = "") -> None:
    """Adds one entry (never raises: a log entry must not break the change it describes)."""
    try:
        _ensure()
        conn = get_conn()
        conn.execute("INSERT INTO pixelos_changelog (app_id, at, by_profile, by_name, kind, request, summary, details, outcome, error) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (app_id, time.time(), by_profile or "", (by_name or _name(by_profile))[:60], kind[:30], (request or "")[:2000],
                      (summary or "")[:1500], json.dumps(details or {}, default=str)[:20000], outcome, (error or "")[:1000]))
        conn.execute("DELETE FROM pixelos_changelog WHERE app_id = ? AND id NOT IN (SELECT id FROM pixelos_changelog WHERE app_id = ? "
                     "ORDER BY id DESC LIMIT ?)", (app_id, app_id, KEPT))
        conn.commit()
        conn.close()
    except Exception as exc:
        print(f"[changelog] couldn't record {kind} for {app_id}: {exc}", flush=True)


def entries(app_id: str, limit: int = 100) -> List[Dict[str, Any]]:
    """Newest first."""
    _ensure()
    conn = get_conn()
    rows = conn.execute("SELECT * FROM pixelos_changelog WHERE app_id = ? ORDER BY id DESC LIMIT ?", (app_id, limit)).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["details"] = json.loads(d.get("details") or "{}")
        except ValueError:
            d["details"] = {}
        d["label"] = _KIND_WORDS.get(d["kind"], d["kind"].title())
        out.append(d)
    return out


def forget(app_id: str) -> None:
    _ensure()
    conn = get_conn()
    conn.execute("DELETE FROM pixelos_changelog WHERE app_id = ?", (app_id,))
    conn.commit()
    conn.close()


def _when(at: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(at))


def _entry_text(e: Dict[str, Any]) -> str:
    d = e.get("details") or {}
    who = f" (asked by {e['by_name']})" if e.get("by_name") else ""
    lines = [f"[{_when(e['at'])}] {e['label']}{who}" + (f": {e['summary']}" if e.get("summary") else "")]
    if e.get("request") and e["request"] != e.get("summary"):
        lines.append(f"  Asked for: {e['request'][:400]}")
    for c in (d.get("changes") or [])[:8]:
        lines.append(f"  - section {c.get('n', '?')}: {str(c.get('what', ''))[:200]}")
    for c in (d.get("new") or [])[:4]:
        lines.append(f"  - new {c.get('part', '')}: {str(c.get('what', ''))[:200]}")
    if d.get("parts"):
        lines.append("  Parts: " + "; ".join(str(p)[:80] for p in d["parts"][:12]))
    if d.get("review_problems"):
        lines.append("  Review problems it had to fix: " + "; ".join(str(p)[:140] for p in d["review_problems"][:6]))
    if d.get("issues"):
        lines.append("  Review found: " + "; ".join(str(p)[:140] for p in d["issues"][:6]))
    if d.get("criteria"):
        lines.append("  Wanted: " + "; ".join(str(c)[:140] for c in d["criteria"][:5]) + (" (play-tested)" if d.get("play_tested") else ""))
    if d.get("research"):
        lines.append("  Built on: " + "; ".join(str(p)[:140] for p in d["research"][:4]))
    if d.get("files"):
        lines.append("  Files: " + ", ".join(d["files"][:8]))
    if d.get("lines"):
        st = d["lines"]
        lines.append(f"  Lines: +{st.get('added', 0)} / -{st.get('removed', 0)}, now {st.get('total', '?')}")
    if e.get("outcome") == "failed" and e.get("error"):
        lines.append(f"  FAILED: {e['error'][:400]}")
    return "\n".join(lines)


def for_model(app_id: str, max_chars: int = MODEL_CHARS) -> str:
    """The app's history for the coding model, oldest first, as much of the recent part as fits ('' when there's none)."""
    try:
        items = entries(app_id, 40)
    except Exception:
        return ""
    if not items:
        return ""
    picked: List[str] = []
    used = 0
    for e in items:   # newest first, until the budget is spent
        t = _entry_text(e)
        if used + len(t) > max_chars and picked:
            break
        picked.append(t)
        used += len(t) + 1
    more = len(items) - len(picked)
    return ("The app's change log (oldest first): what was already done to it, why, and what was tried and failed. "
            "Build on it: don't undo deliberate earlier changes unless the request asks, and don't repeat an approach "
            "that already failed." + (f" ({more} older entries not shown.)" if more > 0 else "") + "\n"
            + "\n".join(reversed(picked)))


def similar_requests(app_id: str, request: str) -> str:
    """Earlier changes to this app that look like the same request (it's being asked for again), as a note for the
    coding model ('' when none)."""
    try:
        from .fixlib import _score, keywords

        q = set(keywords(request))
        hits = []
        for e in entries(app_id, 30):
            if e["kind"] not in ("change", "fix") or not e.get("request"):
                continue
            sc = _score(q, set(keywords(e["request"] + " " + (e.get("summary") or ""))))
            if sc >= 0.35:
                hits.append(f"[{_when(e['at'])}] asked: {e['request'][:200]} -> marked done: {e.get('summary', '')[:160]}")
        if not hits:
            return ""
        return ("They have asked for something like this before, and it was marked done, yet they are asking again, so "
                "it did NOT work for them:\n" + "\n".join(hits[:4]))
    except Exception:
        return ""
