"""
Notifications for the iPhone and Android apps (2026-11-19).

What can notify you (each person chooses in You › Notifications):
  - your own events: PixelBro replied to you, your picture / song / video / movie is ready, reminders, the morning
    check-in, and PixelBro's free-time creations;
  - people you follow: their messages, and their pictures / songs / videos, ONLY in channels you can open yourself
    (never their locked or private chats: following someone never shows you anything you couldn't already read).
Delivery:
  - iPhone: Apple Push Notification service, signed by this server with the APNs key the Host uploaded
    (certs/apns.p8 + Key ID + Team ID; scripts/set_apns_key.py). Sent with curl over HTTP/2 (no extra packages);
    the JWT is ES256-signed with openssl.
  - Android: the app keeps a light link to this server in the background and shows what arrives as a "notify"
    WebSocket event (the same event reaches open apps; they decide whether to show it).
Every hook goes through on_message() (each chat message the server broadcasts) and on_creation() (studio).
"""
import asyncio
import base64
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from .database import get_conn

PROJECT = Path(__file__).resolve().parent.parent
APNS_KEY = PROJECT / "certs" / "apns.p8"
BUNDLE_ID = "com.alexanderwitlock.PixelBro"
APNS_HOSTS = {"development": "https://api.sandbox.push.apple.com", "production": "https://api.push.apple.com"}
PREFS_KEY, DEVICES_KEY, APNS_KEY_SETTINGS = "notify_prefs", "push_devices", "apns"
OWN_EVENTS = ("reply", "job", "reminder", "checkin", "creation")
OWN_DEFAULTS = {"reply": True, "job": True, "reminder": True, "checkin": True, "creation": False}
FOLLOW_EVENTS = ("messages", "media")
COALESCE_SEC = 60  # a followed person's messages in one channel: at most one notification a minute

Sender = Callable[[str, Dict[str, Any], Callable[[Dict[str, Any]], bool]], Awaitable[None]]
_ws_send: Dict[str, Optional[Sender]] = {"fn": None}
_recent: Dict[str, float] = {}
_jwt: Dict[str, Any] = {"token": "", "at": 0.0}


def set_ws_sender(fn: Sender) -> None:
    """main.py: fn(event, payload, accept(ctx)) sends a WebSocket event to the clients `accept` approves."""
    _ws_send["fn"] = fn


# ------------------------------------------------------------------ storage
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


def prefs_for(profile_id: str) -> Dict[str, Any]:
    p = _read(PREFS_KEY).get(profile_id) or {}
    own = {k: bool((p.get("own") or {}).get(k, OWN_DEFAULTS[k])) for k in OWN_EVENTS}
    follow = {}
    for pid, ev in (p.get("follow") or {}).items():
        if isinstance(ev, dict):
            follow[str(pid)[:64]] = {k: bool(ev.get(k)) for k in FOLLOW_EVENTS}
    return {"own": own, "follow": {k: v for k, v in follow.items() if any(v.values())}}


def save_prefs(profile_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    cur = prefs_for(profile_id)
    for k, v in (body.get("own") or {}).items():
        if k in OWN_EVENTS:
            cur["own"][k] = bool(v)
    for pid, ev in (body.get("follow") or {}).items():
        if not isinstance(ev, dict) or str(pid) == profile_id:
            continue
        cur["follow"][str(pid)[:64]] = {k: bool(ev.get(k, cur["follow"].get(str(pid), {}).get(k, False))) for k in FOLLOW_EVENTS}
    cur["follow"] = {k: v for k, v in cur["follow"].items() if any(v.values())}
    allp = _read(PREFS_KEY)
    allp[profile_id] = cur
    _write(PREFS_KEY, allp)
    return cur


def register_device(device_id: str, profile_id: str, platform: str, token: str = "", env: str = "") -> None:
    devs = _read(DEVICES_KEY)
    devs[device_id] = {"profile_id": profile_id, "platform": platform if platform in ("ios", "android") else "ios",
                       "token": re.sub(r"[^0-9a-fA-F]", "", token)[:200], "updated": time.time(),
                       "env": env if env in APNS_HOSTS else "development"}
    _write(DEVICES_KEY, devs)


def unregister_device(device_id: str) -> None:
    devs = _read(DEVICES_KEY)
    if devs.pop(device_id, None) is not None:
        _write(DEVICES_KEY, devs)


def device_registered(device_id: str) -> bool:
    return device_id in _read(DEVICES_KEY)


# ------------------------------------------------------------------ APNs
def apns_config() -> Dict[str, Any]:
    cfg = _read(APNS_KEY_SETTINGS)
    return {"configured": APNS_KEY.is_file() and bool(cfg.get("key_id")) and bool(cfg.get("team_id")),
            "key_id": cfg.get("key_id", ""), "team_id": cfg.get("team_id", ""), "uploaded_at": cfg.get("uploaded_at", 0)}


def set_apns_key(p8: str, key_id: str, team_id: str) -> Dict[str, Any]:
    if "BEGIN PRIVATE KEY" not in p8 or not re.fullmatch(r"[A-Z0-9]{10}", key_id or "") or not re.fullmatch(r"[A-Z0-9]{10}", team_id or ""):
        raise ValueError("Give the .p8 file's contents, its 10-character Key ID and your 10-character Team ID.")
    with tempfile.NamedTemporaryFile("w", suffix=".p8", delete=False) as f:
        f.write(p8)
    try:
        r = subprocess.run(["openssl", "pkey", "-in", f.name, "-noout"], capture_output=True, timeout=20)
        if r.returncode != 0:
            raise ValueError("That isn't a readable APNs key (.p8).")
    finally:
        Path(f.name).unlink(missing_ok=True)
    APNS_KEY.parent.mkdir(mode=0o700, exist_ok=True)
    tmp = APNS_KEY.with_suffix(".tmp")
    tmp.write_text(p8)
    tmp.chmod(0o600)
    tmp.replace(APNS_KEY)
    _write(APNS_KEY_SETTINGS, {"key_id": key_id, "team_id": team_id, "uploaded_at": time.time()})
    _jwt.update(token="", at=0.0)
    return apns_config()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _der_to_raw(der: bytes) -> bytes:
    """ECDSA signature DER (SEQUENCE{INTEGER r, INTEGER s}) -> raw r||s, 32 bytes each (JWS ES256)."""
    def read_int(buf: bytes, i: int):
        assert buf[i] == 0x02
        n = buf[i + 1]
        return int.from_bytes(buf[i + 2:i + 2 + n], "big"), i + 2 + n
    i = 2 if der[1] < 0x80 else 3
    r, i = read_int(der, i)
    s, _ = read_int(der, i)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _apns_jwt() -> str:
    if _jwt["token"] and time.time() - _jwt["at"] < 45 * 60:  # Apple accepts a token for an hour
        return _jwt["token"]
    cfg = apns_config()
    head = _b64(json.dumps({"alg": "ES256", "kid": cfg["key_id"]}, separators=(",", ":")).encode())
    claims = _b64(json.dumps({"iss": cfg["team_id"], "iat": int(time.time())}, separators=(",", ":")).encode())
    signing = f"{head}.{claims}".encode()
    r = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(APNS_KEY)], input=signing, capture_output=True, timeout=20)
    if r.returncode != 0:
        raise RuntimeError("openssl couldn't sign the APNs token")
    token = f"{head}.{claims}.{_b64(_der_to_raw(r.stdout))}"
    _jwt.update(token=token, at=time.time())
    return token


def _apns_post(env: str, token: str, payload: Dict[str, Any], collapse: str) -> tuple:
    cmd = ["curl", "--http2", "-s", "-o", "-", "-w", "\n%{http_code}", "-m", "15",
           "-H", f"authorization: bearer {_apns_jwt()}", "-H", f"apns-topic: {BUNDLE_ID}",
           "-H", "apns-push-type: alert", "-H", "apns-priority: 10",
           *(["-H", f"apns-collapse-id: {collapse[:60]}"] if collapse else []),
           "--data-binary", "@-", f"{APNS_HOSTS[env]}/3/device/{token}"]
    r = subprocess.run(cmd, input=json.dumps(payload).encode(), capture_output=True, timeout=25)
    out = r.stdout.decode("utf-8", "replace").rsplit("\n", 1)
    code = int(out[-1]) if out and out[-1].isdigit() else 0
    reason = ""
    try:
        reason = json.loads(out[0]).get("reason", "") if len(out) > 1 and out[0] else ""
    except ValueError:
        pass
    return code, reason


def _send_apns(device_id: str, dev: Dict[str, Any], note: Dict[str, Any]) -> None:
    payload = {"aps": {"alert": {"title": note["title"], "body": note["body"]}, "sound": "default",
                       "thread-id": note.get("chat_id") or note["kind"]},
               "chat_id": note.get("chat_id", ""), "kind": note["kind"], "message_id": note.get("message_id") or 0}
    env = dev.get("env") or "development"
    code, reason = _apns_post(env, dev["token"], payload, note.get("collapse", ""))
    if code == 400 and reason in ("BadDeviceToken", "BadEnvironmentKeyInToken"):
        other = "production" if env == "development" else "development"  # token from the other environment
        code, reason = _apns_post(other, dev["token"], payload, note.get("collapse", ""))
        if code == 200:
            devs = _read(DEVICES_KEY)
            if device_id in devs:
                devs[device_id]["env"] = other
                _write(DEVICES_KEY, devs)
    if code == 410 or reason in ("Unregistered", "BadDeviceToken"):
        unregister_device(device_id)
    if code != 200:
        print(f"[notify] APNs {code} {reason} for {device_id}", flush=True)


# ------------------------------------------------------------------ delivery
async def deliver(profile_id: str, note: Dict[str, Any]) -> None:
    """Sends one notification to every device of `profile_id`: APNs for iPhones, the WebSocket for the rest."""
    from .database import get_active_device

    if note.get("chat_id") and note.get("message_id"):
        _last_sent[(profile_id, note["chat_id"])] = int(note["message_id"])
        if len(_last_sent) > 2000:
            for k in list(_last_sent)[:500]:
                _last_sent.pop(k, None)
    fn = _ws_send["fn"]
    if fn:
        await fn("notify", note, lambda ctx: ctx.get("profile_id") == profile_id)
    if not apns_config()["configured"]:
        return
    for device_id, dev in list(_read(DEVICES_KEY).items()):
        if dev.get("profile_id") != profile_id or dev.get("platform") != "ios" or not dev.get("token"):
            continue
        if not get_active_device(device_id):  # revoked or unpaired
            unregister_device(device_id)
            continue
        try:
            await asyncio.to_thread(_send_apns, device_id, dev, note)
        except Exception as exc:
            print(f"[notify] APNs send failed: {exc}", flush=True)


# (profile, chat) -> the message the newest notification was about. Phone shells from before 2026-11-29 only hand the
# page the chat id on a tap; the page asks for this to open the chat at that message.
_last_sent: Dict[tuple, int] = {}


def last_message_for(profile_id: str, chat_id: str) -> int:
    return _last_sent.get((profile_id, chat_id), 0)


def _clean(text: str, limit: int = 160) -> str:
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text or "")
    t = re.sub(r"[*_`#>]+", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit - 1] + "…" if len(t) > limit else t


def _mid(msg: Dict[str, Any]) -> int:
    try:
        return int(msg.get("id") or 0)
    except (TypeError, ValueError):
        return 0


_MEDIA_WORD = {"diffusion": "picture", "music": "song", "video": "video", "movie": "movie"}


async def on_message(msg: Dict[str, Any], thread: Optional[Dict[str, Any]]) -> None:
    """Called for every chat message the server broadcasts: works out who wants to hear about it."""
    try:
        await _on_message(msg, thread)
    except Exception as exc:
        print(f"[notify] skipped a message: {exc}", flush=True)


async def _on_message(msg: Dict[str, Any], thread: Optional[Dict[str, Any]]) -> None:
    from .database import can_access_chat_thread, get_user_profile

    if not thread:
        return
    meta = msg.get("metadata") or {}
    private = bool(thread.get("is_ephemeral"))
    chat_id, chat_title = thread.get("chat_id", ""), thread.get("title") or "a chat"
    actor = meta.get("profile_id") or ""
    slot = meta.get("target_slot") or ""
    if msg.get("role") == "assistant":
        if slot in ("reminder", "checkin"):
            kind = slot
        elif slot in _MEDIA_WORD and (meta.get("image_url") or meta.get("audio_url") or meta.get("video_url")):
            kind = "job"
        elif meta.get("handled_by") == "scheduler" or not actor:
            return
        else:
            kind = "reply"
        # The person it was for
        if actor and prefs_for(actor)["own"].get(kind):
            if kind == "job":
                title, body = "PixelBro", f"Your {_MEDIA_WORD.get(slot, 'creation')} is ready" + (
                    f": {meta.get('song_title') or meta.get('title')}" if meta.get("song_title") or meta.get("title") else "")
            elif kind == "reminder":
                title, body = "Reminder", _clean(msg.get("content", "")).replace("⏰", "").strip()
            else:
                title = "PixelBro" if kind == "reply" else "Good morning from PixelBro"
                body = "Replied in a private chat" if private else _clean(msg.get("content", ""))
            await deliver(actor, {"kind": kind, "title": title, "body": body or "New message", "chat_id": chat_id,
                                  "chat_title": chat_title, "collapse": f"{kind}-{chat_id}",
                                  "message_id": _mid(msg)})
        media = kind == "job"
        if not media or private:
            return
        follow_kind, who = "media", actor
    else:
        if private or not actor:
            return
        follow_kind, who = "messages", actor
    # Followers: only where they can open the chat themselves (shared channels; locked/private never)
    who_name = (get_user_profile(who) or {}).get("display_name") or "Someone"
    for follower, prefs in _read(PREFS_KEY).items():
        if follower == who or not prefs_for(follower)["follow"].get(who, {}).get(follow_kind):
            continue
        if not can_access_chat_thread(thread, follower, False):
            continue
        key = f"{follower}|{who}|{chat_id}|{follow_kind}"
        if follow_kind == "messages" and time.time() - _recent.get(key, 0) < COALESCE_SEC:
            continue
        _recent[key] = time.time()
        if follow_kind == "messages":
            title, body = f"{who_name} in {chat_title}", _clean(msg.get("content", ""))
        else:
            title, body = who_name, f"Made a {_MEDIA_WORD.get(slot, 'creation')} in {chat_title}"
        await deliver(follower, {"kind": f"follow_{follow_kind}", "title": title, "body": body or "New message",
                                 "chat_id": chat_id, "chat_title": chat_title, "collapse": f"f-{who}-{chat_id}",
                                 "message_id": _mid(msg)})


async def on_creation(creation: Dict[str, Any]) -> None:
    """PixelBro finished something in his free time: everyone who asked for those."""
    try:
        for pid in list(_read(PREFS_KEY)):
            if prefs_for(pid)["own"].get("creation"):
                await deliver(pid, {"kind": "creation", "title": "PixelBro made something",
                                    "body": f"A {str(creation.get('kind_label') or 'creation').lower()} called {creation.get('title') or 'Untitled'}",
                                    "chat_id": "", "collapse": "creation"})
    except Exception as exc:
        print(f"[notify] creation notice skipped: {exc}", flush=True)
