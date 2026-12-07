"""
The brain's scheduler: what PixelBro does at a time of day, in household time (backend/clock.py).

  - Reminders: tasks with a reminder time (set in chat: "remind me tomorrow at 9 to call mom" -> the main model writes
    <ADD_TASK remind="2026-11-20 09:00">Call mom</ADD_TASK>) are delivered on time, as a PixelBro message in the chat
    where they were set, plus a live "reminder" event so open apps show a banner. Repeating ones (daily, weekdays,
    weekly, monthly) move on to their next time; others stay on the list until ticked off.
  - Morning check-in (proactive): once a day, for each person who chatted in the last week, a short note from
    PixelBro: what's due today, a follow-up on something they mentioned, anything he made in his free time. Posted in
    that person's own locked chat only (never a shared one, so nothing personal is shown to others), never in quiet
    hours, at most once a day, and only while a chat model is available (it waits until late morning, then skips).
  - upcoming(): the next scheduled things (reminders, check-ins, research runs, free time) for the Schedule list.
"""
import asyncio
import calendar
import json
import re
import time
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Dict, List, Optional

from .database import add_message, get_chat_thread, get_conn, get_settings, get_user_profile, list_tasks

TICK_SEC = 30
SETTINGS_KEY = "proactive"
STATE_KEY = "proactive_state"
DEFAULTS: Dict[str, Any] = {
    "enabled": True,          # morning check-ins (reminders always fire: people asked for them)
    "checkin_time": "08:30",  # household time
    "quiet_start": "22:00",   # no unprompted messages between these times
    "quiet_end": "08:00",
    "give_up_after": "11:30",  # a check-in that couldn't be written by then is skipped for the day
    "opted_out": [],          # profile ids that don't want check-ins
    "active_days": 7,         # check in with people who chatted within this many days
}
REPEATS = ("daily", "weekdays", "weekly", "monthly")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

Publisher = Callable[[str, Dict[str, Any]], Awaitable[None]]
_publisher: Dict[str, Optional[Publisher]] = {"fn": None}
_task: Dict[str, Optional[asyncio.Task]] = {"t": None}


def set_publisher(fn: Publisher) -> None:
    """main.py: delivers "chat_message" (to the people who can see that chat), "reminder" (to that person's devices)
    and "tasks_updated" events."""
    _publisher["fn"] = fn


async def _publish(kind: str, payload: Dict[str, Any]) -> None:
    fn = _publisher["fn"]
    if fn:
        try:
            await fn(kind, payload)
        except Exception as exc:
            print(f"[scheduler] couldn't publish {kind}: {exc}", flush=True)


# ------------------------------------------------------------------ settings
def _read(key: str) -> Dict[str, Any]:
    conn = get_conn()
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    finally:
        conn.close()
    try:
        data = json.loads(row["value"]) if row else {}
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _write(key: str, value: Dict[str, Any]) -> None:
    conn = get_conn()
    try:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, json.dumps(value)))
        conn.commit()
    finally:
        conn.close()


def get_cfg() -> Dict[str, Any]:
    cfg = {**DEFAULTS, **{k: v for k, v in _read(SETTINGS_KEY).items() if k in DEFAULTS}}
    for k in ("checkin_time", "quiet_start", "quiet_end", "give_up_after"):
        if not _TIME_RE.match(str(cfg.get(k) or "")):
            cfg[k] = DEFAULTS[k]
    cfg["opted_out"] = [str(p)[:64] for p in (cfg.get("opted_out") or []) if p][:100]
    return cfg


def save_cfg(patch: Dict[str, Any]) -> Dict[str, Any]:
    cfg = get_cfg()
    if "enabled" in patch:
        cfg["enabled"] = bool(patch["enabled"])
    for k in ("checkin_time", "quiet_start", "quiet_end"):
        if k in patch:
            if not _TIME_RE.match(str(patch[k])):
                raise ValueError(f"{k.replace('_', ' ')} must look like 08:30")
            cfg[k] = str(patch[k])
    _write(SETTINGS_KEY, cfg)
    return get_cfg()


def set_opt_out(profile_id: str, opted_out: bool) -> Dict[str, Any]:
    cfg = get_cfg()
    ids = [p for p in cfg["opted_out"] if p != profile_id]
    if opted_out:
        ids.append(profile_id)
    cfg["opted_out"] = ids
    _write(SETTINGS_KEY, cfg)
    return get_cfg()


# ------------------------------------------------------------------ time helpers (household time via clock/TZ)
def _at_today(hhmm: str, now: Optional[datetime] = None) -> datetime:
    now = now or datetime.now()
    h, m = (int(x) for x in hhmm.split(":"))
    return now.replace(hour=h, minute=m, second=0, microsecond=0)


def in_quiet_hours(now: Optional[datetime] = None, cfg: Optional[Dict[str, Any]] = None) -> bool:
    cfg = cfg or get_cfg()
    now = now or datetime.now()
    start, end = _at_today(cfg["quiet_start"], now), _at_today(cfg["quiet_end"], now)
    return (now >= start or now < end) if start > end else (start <= now < end)


def parse_when(text: str, now: Optional[datetime] = None) -> float:
    """'2026-11-20 09:00' (or 'YYYY-MM-DDTHH:MM', or just 'HH:MM' = the next time it's that o'clock) in household time
    -> epoch seconds; 0 when it can't be read or is more than a year away."""
    now = now or datetime.now()
    s = (text or "").strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s, fmt)
            if fmt == "%Y-%m-%d":
                dt = dt.replace(hour=9)
            break
        except ValueError:
            continue
    else:
        m = _TIME_RE.match(s)
        if not m:
            return 0.0
        dt = now.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
        if dt <= now:
            dt += timedelta(days=1)
    if dt < now - timedelta(minutes=10) or dt > now + timedelta(days=366):
        return 0.0
    return dt.timestamp()


def next_occurrence(ts: float, rule: str) -> float:
    """The next time a repeating reminder is due after `ts` (wall-clock arithmetic, so DST keeps the hour)."""
    dt = datetime.fromtimestamp(ts)
    if rule == "daily":
        dt += timedelta(days=1)
    elif rule == "weekdays":
        dt += timedelta(days=1)
        while dt.weekday() >= 5:
            dt += timedelta(days=1)
    elif rule == "weekly":
        dt += timedelta(days=7)
    elif rule == "monthly":
        y, mo = (dt.year + 1, 1) if dt.month == 12 else (dt.year, dt.month + 1)
        dt = dt.replace(year=y, month=mo, day=min(dt.day, calendar.monthrange(y, mo)[1]))
    else:
        return 0.0
    return dt.timestamp()


def describe_when(ts: float) -> str:
    dt, now = datetime.fromtimestamp(ts), datetime.now()
    day = ("today" if dt.date() == now.date() else "tomorrow" if dt.date() == (now + timedelta(days=1)).date()
           else dt.strftime("%a %b %-d"))
    return f"{day} at {dt.strftime('%-I:%M %p').lower()}"


# ------------------------------------------------------------------ reminders
def set_reminder(task_id: int, remind_at: float, repeat: str, profile_id: str, chat_id: str) -> None:
    conn = get_conn()
    try:
        conn.execute("UPDATE tasks SET remind_at = ?, repeat_rule = ?, reminded_at = 0, remind_profile = ?, remind_chat = ? "
                     "WHERE id = ?", (float(remind_at), repeat if repeat in REPEATS else "", profile_id[:64], chat_id[:64], int(task_id)))
        conn.commit()
    finally:
        conn.close()


def _due_reminders(now: float) -> List[Dict[str, Any]]:
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM tasks WHERE completed = 0 AND remind_at > 0 AND remind_at <= ? "
                            "AND reminded_at < remind_at ORDER BY remind_at LIMIT 20", (now,)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def _reminder_chat(task: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Where to post it: the chat it was set in (if it still exists), else the person's latest locked chat."""
    thread = get_chat_thread(task.get("remind_chat") or "") if task.get("remind_chat") else None
    if thread and not thread.get("is_archived"):
        return thread
    return _own_locked_chat(task.get("remind_profile") or task.get("created_by") or "")


def _own_locked_chat(profile_id: str) -> Optional[Dict[str, Any]]:
    if not profile_id:
        return None
    conn = get_conn()
    try:
        row = conn.execute("SELECT chat_id FROM chat_threads WHERE owner_profile_id = ? AND is_locked = 1 AND "
                           "COALESCE(is_ephemeral, 0) = 0 AND COALESCE(is_archived, 0) = 0 ORDER BY updated_at DESC LIMIT 1",
                           (profile_id,)).fetchone()
    finally:
        conn.close()
    return get_chat_thread(row["chat_id"]) if row else None


async def _deliver_reminder(task: Dict[str, Any]) -> None:
    pid = task.get("remind_profile") or task.get("created_by") or ""
    prof = get_user_profile(pid) or {}
    who = prof.get("honorific") or prof.get("display_name") or ""
    rule = task.get("repeat_rule") or ""
    text = f"⏰ {who + ', ' if who else ''}reminder: **{task['title']}**" + (f" _(repeats {rule})_" if rule else "")
    thread = _reminder_chat(task)
    msg = None
    if thread:
        msg = add_message("assistant", text, {"handled_by": "scheduler", "target_slot": "reminder", "task_id": task["id"],
                                              "profile_id": pid, "proactive": True}, chat_id=thread["chat_id"])
        await _publish("chat_message", {"message": msg, "chat_id": thread["chat_id"]})
    await _publish("reminder", {"task_id": task["id"], "title": task["title"], "profile_id": pid,
                                "chat_id": thread["chat_id"] if thread else "", "repeat": rule})
    nxt = next_occurrence(float(task["remind_at"]), rule) if rule else 0.0
    conn = get_conn()
    try:
        if nxt:
            conn.execute("UPDATE tasks SET reminded_at = ?, remind_at = ? WHERE id = ?", (time.time(), nxt, task["id"]))
        else:
            conn.execute("UPDATE tasks SET reminded_at = ? WHERE id = ?", (time.time(), task["id"]))
        conn.commit()
    finally:
        conn.close()
    await _publish("tasks_updated", {"tasks": list_tasks()})
    print(f"[scheduler] reminder delivered: {task['title'][:60]} -> {pid or 'household'}", flush=True)


# ------------------------------------------------------------------ morning check-ins
def _active_profiles(days: int) -> List[str]:
    since = time.time() - days * 86400
    conn = get_conn()
    try:
        rows = conn.execute("SELECT DISTINCT json_extract(metadata, '$.profile_id') AS pid FROM messages WHERE role = 'user' "
                            "AND created_at > ? AND json_extract(metadata, '$.is_ephemeral') IS NOT 1", (since,)).fetchall()
    finally:
        conn.close()
    return [r["pid"] for r in rows if r["pid"] and r["pid"] not in ("usr-guest",)]


def _recent_words(profile_id: str, limit: int = 8) -> List[str]:
    since = time.time() - 3 * 86400
    conn = get_conn()
    try:
        rows = conn.execute("SELECT content FROM messages WHERE role = 'user' AND created_at > ? AND "
                            "json_extract(metadata, '$.profile_id') = ? AND json_extract(metadata, '$.is_ephemeral') IS NOT 1 "
                            "ORDER BY id DESC LIMIT ?", (since, profile_id, limit)).fetchall()
    finally:
        conn.close()
    return [re.sub(r"\s+", " ", r["content"] or "")[:200] for r in reversed(rows) if (r["content"] or "").strip()]


def _todays_tasks(profile_id: str) -> List[str]:
    out = []
    end_of_day = _at_today("23:59").timestamp()
    for t in list_tasks():
        if t.get("completed"):
            continue
        mine = (t.get("remind_profile") or t.get("created_by") or "") in (profile_id, "")
        due_today = 0 < float(t.get("remind_at") or 0) <= end_of_day or str(t.get("due_date") or "").lower() in ("today", "")
        if mine and due_today:
            when = f" ({describe_when(float(t['remind_at']))})" if float(t.get("remind_at") or 0) > time.time() else ""
            out.append(f"{t['title']}{when}")
    return out[:8]


def _recent_creations() -> List[str]:
    try:
        from . import studio

        return [f"a {c['kind_label'].lower()} called '{c['title']}'" for c in studio.list_creations(limit=5)
                if time.time() - float(c.get("created_at") or 0) < 86400][:2]
    except Exception:
        return []


async def _write_checkin(profile: Dict[str, Any]) -> Optional[str]:
    from .reply_policy import style_note
    from .runtime_manager import runtime_manager

    if runtime_manager.heavy_task_running():
        return None
    name = profile.get("honorific") or profile.get("display_name") or "there"
    tasks, words, made = _todays_tasks(profile["profile_id"]), _recent_words(profile["profile_id"]), _recent_creations()
    facts = (f"Now: {datetime.now():%A %B %-d, %-I:%M %p}.\n"
             f"Their tasks and reminders for today: {'; '.join(tasks) if tasks else 'none'}.\n"
             f"Things they said to you in the last few days (oldest first): {' | '.join(words) if words else 'nothing recent'}.\n"
             f"What you made in your free time since yesterday: {', '.join(made) if made else 'nothing'}.")
    main = get_settings()["models"]["main"]
    res = await runtime_manager.generate_chat(
        "main", {**main, "max_tokens": 110},
        [{"role": "system", "content": (
            f"You are PixelBro, {name}'s witty, warm personal AI. Write a short good-morning check-in message to {name}: "
            "1-2 crisp, natural sentences (under 45 words), in your usual voice. Mention what's due today if anything (keep tasks "
            "brief). If something they said recently invites a follow-up, ask about ONE thing briefly; otherwise skip it. "
            "Mention your new creation only if there is one. Never invent facts, no lists, no bracketed notes, no sign-off."
            + (" " + style_note(profile, name) if style_note(profile, name) else ""))},
         {"role": "user", "content": facts}],
        keep_alive=f"{int(main.get('keep_alive_min', 30))}m", temperature=0.75, silent_bus=True)
    text = (res.get("content") or "").strip() if res.get("ok") else ""
    if text and res.get("cut_short"):
        from .chat_guard import _keep_before

        text = _keep_before(text, len(text)) or text
    return text[:450] or None


async def _checkins(now: datetime, cfg: Dict[str, Any]) -> None:
    if not cfg["enabled"] or in_quiet_hours(now, cfg):
        return
    if now < _at_today(cfg["checkin_time"], now) or now > _at_today(cfg["give_up_after"], now):
        return
    state = _read(STATE_KEY)
    today = now.strftime("%Y-%m-%d")
    for pid in _active_profiles(int(cfg.get("active_days") or 7)):
        if pid in cfg["opted_out"] or state.get(pid) == today:
            continue
        profile = get_user_profile(pid)
        thread = _own_locked_chat(pid)
        if not profile or not thread:
            state[pid] = today  # nowhere private to post: skip today
            continue
        text = await _write_checkin(profile)
        if not text:
            return  # no model right now: try again on a later tick (until give_up_after)
        msg = add_message("assistant", text, {"handled_by": "scheduler", "target_slot": "checkin", "profile_id": pid,
                                              "proactive": True}, chat_id=thread["chat_id"])
        await _publish("chat_message", {"message": msg, "chat_id": thread["chat_id"]})
        state[pid] = today
        _write(STATE_KEY, state)
        print(f"[scheduler] morning check-in posted for {profile.get('display_name')}", flush=True)
    _write(STATE_KEY, state)


# ------------------------------------------------------------------ the loop
async def _loop() -> None:
    await asyncio.sleep(20)  # let the server (and the Mac link) settle first
    while True:
        try:
            now = time.time()
            for task in _due_reminders(now):
                await _deliver_reminder(task)
            await _checkins(datetime.now(), get_cfg())
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[scheduler] tick failed: {exc}", flush=True)
        await asyncio.sleep(TICK_SEC)


def start() -> None:
    if _task["t"] is None or _task["t"].done():
        _task["t"] = asyncio.create_task(_loop())


# ------------------------------------------------------------------ what's coming up
def upcoming(profile_id: str, is_host: bool, limit: int = 12) -> List[Dict[str, Any]]:
    """The next scheduled things this viewer may see: their reminders (all of them for the Host), the next check-in,
    PixelBro's research runs and free time."""
    items: List[Dict[str, Any]] = []
    now = time.time()
    for t in list_tasks():
        ra = float(t.get("remind_at") or 0)
        who = t.get("remind_profile") or t.get("created_by") or ""
        if t.get("completed") or ra <= 0 or (ra <= now and float(t.get("reminded_at") or 0) >= ra):
            continue
        if is_host or who in (profile_id, ""):
            items.append({"at": ra, "kind": "reminder", "title": t["title"], "repeat": t.get("repeat_rule") or "",
                          "task_id": t["id"], "when": describe_when(ra)})
    cfg = get_cfg()
    if cfg["enabled"] and profile_id not in cfg["opted_out"]:
        nxt = _at_today(cfg["checkin_time"])
        if nxt.timestamp() <= now or _read(STATE_KEY).get(profile_id) == datetime.now().strftime("%Y-%m-%d"):
            nxt += timedelta(days=1)
        items.append({"at": nxt.timestamp(), "kind": "checkin", "title": "Morning check-in from PixelBro",
                      "when": describe_when(nxt.timestamp())})
    try:
        from . import elevation

        nr = elevation.status().get("next_run_at")
        if nr:
            items.append({"at": nr, "kind": "research", "title": "PixelBro's research session (Elevation)",
                          "when": describe_when(nr)})
    except Exception:
        pass
    return sorted(items, key=lambda i: i["at"])[:limit]
