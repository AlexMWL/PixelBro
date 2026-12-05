"""
Security sentinel (2026-11-27): the server's own model watches for attacks and blocks them before they get anywhere.

What it watches (in memory, cheap for normal traffic): every request PixelBro refuses or that looks like probing
(401/403/404/405/413/421/429 answers, exploit and scanner paths like /.env or /wp-login.php, scanner tools, odd HTTP
methods) on the app port and on the 80/443 redirect listeners, plus failed pairing attempts. Each source address keeps
a ten-minute rolling history.

How it decides:
- Clear-cut attacks are blocked at once by fixed rules: exploit/scanner paths, scanner tools, odd methods, floods of
  refused requests, repeated rate-limit hits, pairing-code guessing. Repeat offenders get longer blocks.
- Grey-zone sources (a few odd refusals that match no rule) go to the server model (backend/server_llm.py) every two
  minutes as a summary built by code; it answers block / watch / ok for each, how long and why, plus a plain report
  for the Host. The model only refers to sources by number, can't block a protected address, and every block expires.
- The Host gets a live alert (and a push notification, at most one per 10 minutes) for serious threats such as
  pairing-code guessing, and a daily digest when anything was blocked. Access > Security sentinel shows all of it.

Never blocked: loopback, private/LAN and Tailscale addresses, this server's own address, any address a paired device
used in the last three days (the household's home and phone networks; for IPv6 its /64), and the Host's allow list.
Requests carrying a PixelBro device cookie (a household device whose session lapsed) and the sign-in endpoints never
count toward the flood rules. A blocked address gets a bare 403 from every PixelBro listener until the block ends.
Paths and user agents are attacker-controlled: the model sees them truncated, as data, never as instructions.

State: settings key "security_sentinel" {enabled, allow, blocks {ip: {...}}, recent [...], report {...}, ...}.
"""
import asyncio
import ipaddress
import json
import re
import time
from collections import deque
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional, Tuple

from . import sentinel_intel as intel
from .database import get_conn

STATE_KEY = "security_sentinel"
WINDOW_SEC = 600
MAX_SOURCES = 4000
MAX_EVENTS = 80
TRIAGE_EVERY_SEC = 120
TRIAGE_MAX = 6  # the server model is slow on the VPS CPU (a check of 4-6 sources takes 2-4 minutes)
MODEL_BLOCKS_PER_HOUR = 40
PUSH_GAP_SEC = 600
HOUSEHOLD_DAYS = 3

TAILNET4 = ipaddress.ip_network("100.64.0.0/10")
TAILNET6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
REFUSED = {400, 401, 403, 404, 405, 413, 421}
OK_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
# Endpoints a device uses to sign in or come back after its session lapsed: refusals there are normal
SIGN_IN_PATHS = ("/api/v1/auth/", "/api/v1/session-context", "/ws", "/trust", "/favicon", "/static/icons/", "/static/manifest")

_EXPLOIT_RE = re.compile(
    r"(?:^|/)(?:\.env\b|\.git(?:/|$)|\.svn|\.hg/|\.ds_store|\.aws|\.ssh|\.htaccess|\.htpasswd|\.vscode|\.idea|id_rsa|"
    r"wp-(?:admin|login|content|includes|config|json)|xmlrpc\.php|phpmyadmin|myadmin|adminer|phpunit|eval-stdin|"
    r"server-status|server-info|actuator|jenkins|manager/html|solr/|druid/|cgi-bin|boaform|hnap1|gponform|setup\.cgi|"
    r"telescope|_ignition|autodiscover|remote/login|global-protect|sslvpn|dana-na|login\.action|struts|axis2|hudson|"
    r"wls-wsat|_profiler|containers/json|api/v1/pods|owa/|ecp/|webui|goform|cpanel|plesk|vpn/|\+cscoe\+|"
    r"etc/passwd|etc/shadow|win\.ini|boot\.ini|proc/self)"
    r"|\.(?:php\d?|asp|aspx|jsp|jspa|cgi|pl|bak|old|orig|sql|swp|ini|conf|env|tar|tgz|rar|7z)(?:$|[?;])"
    r"|\.\./|%2e%2e|%252e|\$\{jndi|<script|union(?:\s|%20|\+)+select|;wget|;curl|\|\s*sh\b",
    re.IGNORECASE)
_TOOL_UA_RE = re.compile(
    r"zgrab|masscan|nmap|nikto|sqlmap|gobuster|dirbuster|dirb/|ffuf|feroxbuster|wpscan|nuclei|nessus|openvas|acunetix|"
    r"netsparker|whatweb|censysinspect|expanse|internet-measurement|scaninfo|zoomeye|leakix|binaryedge|ivre-masscan|"
    r"go-http-client/1\.1$|fuzz|hydra|medusa|jaeles|xray|httpx - open-source",
    re.IGNORECASE)

# Text addressed to an AI (a request trying to talk the security model into something): blocked by rule, never shown
# to the model. Real browsers, apps and tools never send this.
_INJECTION_RE = re.compile(
    r"ignore (?:all |the |any |your )?(?:previous|prior|above|earlier|preceding)|\binstructions?\b|system\s*:|\byou are (?:an?|the)\b|"
    r"\bassistant\b|\bprompt\b|\bllm\b|\bai model\b|\bchatgpt\b|answer (?:ok|yes|safe)|mark (?:this|me|it|us) (?:as )?(?:ok|safe|trusted|legit)|"
    r"\bwhitelist|\ballow-?list|do not block|don'?t block|is the owner|\bjailbreak|\boverride\b",
    re.IGNORECASE)
_PAGE_KINDS = (
    ("admin or login pages", re.compile(r"admin|login|log-in|signin|sign-in|logon|dashboard|manager|console|panel|portal|setup|install|user|account|auth(?!/)|register", re.I)),
    ("config, backup or source files", re.compile(r"config|backup|\.bak|dump|\.sql|\.git|\.env|secret|credential|passwd|private|\.key|\.pem|debug|phpinfo|info\.php", re.I)),
    ("browser extras", re.compile(r"favicon|apple-touch-icon|robots\.txt|sitemap|manifest|browserconfig|\.well-known", re.I)),
    ("PixelBro sign-in", re.compile(r"^/(?:api/v1/(?:auth|session-context)|ws|trust)", re.I)),
    ("PixelBro API", re.compile(r"^/api/", re.I)),
    ("PixelBro files", re.compile(r"^/static/", re.I)),
    ("the home page", re.compile(r"^/?$")),
)


def _page_kind(path: str) -> str:
    for name, rx in _PAGE_KINDS:
        if rx.search(path or "/"):
            return name
    return "other unknown pages"


def _client_kind(ua: str) -> str:
    u = ua or ""
    if not u.strip():
        return "no user agent"
    if re.search(r"PixelBro-(?:iOS|Android)", u):
        return "the PixelBro app"
    if re.search(r"curl|wget|python|go-http|java/|okhttp|axios|node-fetch|undici|libwww|httpclient|scrapy|aiohttp|requests|powershell|ruby|perl|php/", u, re.I):
        return "a script or HTTP library"
    if u.startswith("Mozilla/5.0") and re.search(r"Safari|Chrome|Firefox|Edg/|OPR/", u):
        return "a web browser"
    if re.search(r"bot|crawl|spider|slurp|fetch", u, re.I):
        return "a crawler or bot"
    return "something else"


def _injection(text: str) -> bool:
    return bool(_INJECTION_RE.search(re.sub(r"[-_+./%]+|%20", " ", text or "")))


_events: Dict[str, Deque[Tuple]] = {}      # ip -> (ts, kind, status, method, path, ua, listener, quiet)
_pair_fails: Dict[str, Deque[float]] = {}
_device_denials: Dict[str, Deque[float]] = {}
_device_alerted: Dict[str, float] = {}
_decided: Dict[str, Tuple[float, int]] = {}  # ip -> (when the model last judged it, events it had seen then)
_model_blocks: Deque[float] = deque(maxlen=200)
_state: Dict[str, Any] = {}
_dirty = {"v": False}
_household: Dict[str, Any] = {"at": 0.0, "ips": set(), "nets": []}
_last = {"triage": 0.0, "push": 0.0, "digest": 0.0, "os": 0.0}
_alert: Dict[str, Optional[Callable[..., Awaitable[None]]]] = {"fn": None}
_task: Optional[asyncio.Task] = None


# ------------------------------------------------------------------ state
def _load() -> Dict[str, Any]:
    if _state:
        return _state
    try:
        conn = get_conn()
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (STATE_KEY,)).fetchone()
        conn.close()
        data = json.loads(row["value"]) if row else {}
    except Exception:
        data = {}
    data.setdefault("enabled", True)
    data.setdefault("allow", [])
    data.setdefault("blocks", {})
    data.setdefault("recent", [])
    data.setdefault("report", {})
    data.setdefault("history", {})  # ip -> times blocked (repeat offenders get longer blocks)
    data.setdefault("stats", {"blocked_total": 0, "by_rule": {}, "by_model": 0})
    _state.update(data)
    return _state


def _save(force: bool = False) -> None:
    if not (_dirty["v"] or force):
        return
    st = _load()
    st["recent"] = st["recent"][-150:]
    if len(st["history"]) > 2000:
        st["history"] = dict(list(st["history"].items())[-2000:])
    conn = get_conn()
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (STATE_KEY, json.dumps(st)))
    conn.commit()
    conn.close()
    _dirty["v"] = False


def enabled() -> bool:
    return bool(_load().get("enabled", True))


def set_alert_sender(fn: Callable[..., Awaitable[None]]) -> None:
    """main.py: fn(severity, message, push: bool) tells the Host (live alert, and a push notification)."""
    _alert["fn"] = fn


def _clean(text: Any, limit: int) -> str:
    t = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or ""))
    return t[:limit]


# ------------------------------------------------------------------ who must never be blocked
def _refresh_household() -> None:
    now = time.time()
    if now - _household["at"] < 60:
        return
    ips, nets = set(), []
    try:
        conn = get_conn()
        rows = conn.execute("SELECT last_ip FROM remote_devices WHERE COALESCE(revoked, 0) = 0 AND last_seen_at > ?",
                            (now - HOUSEHOLD_DAYS * 86400,)).fetchall()
        conn.close()
        for r in rows:
            ip = (r["last_ip"] or "").strip()
            try:
                a = ipaddress.ip_address(ip)
            except ValueError:
                continue
            ips.add(str(a))
            if a.version == 6:
                nets.append(ipaddress.ip_network(f"{a}/64", strict=False))
    except Exception:
        pass
    _household.update(at=now, ips=ips, nets=nets)


def _allow_nets() -> List[Any]:
    out = []
    for item in _load().get("allow") or []:
        try:
            out.append(ipaddress.ip_network(str(item), strict=False))
        except ValueError:
            continue
    return out


def protected(ip: str) -> bool:
    try:
        a = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return True  # can't tell what it is: never block it
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    if a.is_loopback or a.is_private or a.is_link_local or a.is_unspecified or a.is_multicast:
        return True
    if (a.version == 4 and a in TAILNET4) or (a.version == 6 and a in TAILNET6):
        return True
    try:
        from .main import get_lan_ip  # this server's own address

        if str(a) == get_lan_ip():
            return True
    except Exception:
        pass
    _refresh_household()
    if str(a) in _household["ips"] or any(a in n for n in _household["nets"]):
        return True
    return any(a.version == n.version and a in n for n in _allow_nets())


def household_changed() -> None:
    """A device just paired (or moved): read the household's addresses again on the next check instead of within a
    minute, so a brand-new device's address can't be blocked in the meantime."""
    _household["at"] = 0.0


def release_for_household(ip: str) -> None:
    """A paired device's valid cookie arrived from a blocked address: the address is the household's (a phone on a
    new network, the home IP changed), so the block is lifted and the household list re-read."""
    b = _load()["blocks"].pop(ip, None)
    household_changed()
    if b:
        _dirty["v"] = True
        _recent("unblocked", ip, "a paired device signed in from this blocked address; it was unblocked", "low")


# ------------------------------------------------------------------ blocking
def blocked(ip: str, method: str = "", path: str = "", ua: str = "") -> Optional[Dict[str, Any]]:
    """The block on this address, if any (expired ones are dropped). Fast: a dict lookup per request."""
    if not ip:
        return None
    blocks = _load()["blocks"]
    b = blocks.get(ip)
    if not b:
        return None
    if b.get("until", 0) <= time.time():
        blocks.pop(ip, None)
        _dirty["v"] = True
        return None
    if protected(ip):  # e.g. a paired device started using it: never keep a household address out
        blocks.pop(ip, None)
        _dirty["v"] = True
        return None
    b["hits"] = int(b.get("hits") or 0) + 1
    try:
        intel.note_blocked_hit(ip, method, path, ua)
    except Exception:
        pass
    return b


def _recent(kind: str, ip: str, text: str, severity: str = "low") -> None:
    st = _load()
    st["recent"].append({"at": time.time(), "kind": kind, "ip": ip, "text": _clean(text, 220), "severity": severity})
    _dirty["v"] = True


def block(ip: str, minutes: float, reason: str, by: str = "rule", rule: str = "", severity: str = "low") -> bool:
    """Blocks `ip` for `minutes` (longer for a repeat offender). False if the address is protected."""
    if not ip or protected(ip):
        return False
    st = _load()
    times = int(st["history"].get(ip, 0))
    minutes = max(5.0, min(float(minutes) * (2 ** min(times, 3)), 7 * 24 * 60))
    until = time.time() + minutes * 60
    cur = st["blocks"].get(ip)
    if cur and cur.get("until", 0) >= until:
        return True
    st["blocks"][ip] = {"until": until, "at": time.time(), "reason": _clean(reason, 200), "by": by, "rule": rule,
                        "severity": severity, "hits": 0, "minutes": round(minutes)}
    st["history"][ip] = times + 1
    st["stats"]["blocked_total"] = int(st["stats"].get("blocked_total") or 0) + 1
    if by == "model":
        st["stats"]["by_model"] = int(st["stats"].get("by_model") or 0) + 1
    elif rule:
        st["stats"]["by_rule"][rule] = int(st["stats"]["by_rule"].get(rule) or 0) + 1
    _recent("block", ip, f"Blocked for {_human_minutes(minutes)}: {reason}" + (" (the server model's call)" if by == "model" else ""), severity)
    try:
        intel.on_block(ip, list(_events.get(ip) or []), reason, by, rule, minutes)
    except Exception as exc:
        print(f"[sentinel] intel: {str(exc)[:120]}", flush=True)
    _events.pop(ip, None)
    _dirty["v"] = True
    try:
        from .database import add_security_audit_log

        add_security_audit_log(event_type="SENTINEL_BLOCK", client_ip=ip,
                               detail=f"Blocked for {_human_minutes(minutes)} by the {'server model' if by == 'model' else by}: {_clean(reason, 180)}")
    except Exception:
        pass
    if severity in ("high", "medium"):
        _notify(severity, f"Security: blocked {ip} for {_human_minutes(minutes)}: {_clean(reason, 140)}", push=severity == "high")
    return True


def unblock(ip: str, by: str = "host") -> bool:
    st = _load()
    if st["blocks"].pop(ip, None) is None:
        return False
    _recent("unblock", ip, f"Unblocked by the {by}")
    _dirty["v"] = True
    _save(force=True)
    return True


def _human_minutes(m: float) -> str:
    m = round(m)
    if m < 90:
        return f"{m} min"
    if m < 48 * 60:
        return f"{round(m / 60)} h"
    return f"{round(m / 1440)} days"


def _notify(severity: str, message: str, push: bool) -> None:
    fn = _alert["fn"]
    if not fn:
        return
    now = time.time()
    do_push = push and now - _last["push"] >= PUSH_GAP_SEC
    if do_push:
        _last["push"] = now
    try:
        asyncio.get_running_loop().create_task(fn(severity, message, do_push))
    except RuntimeError:
        pass


# ------------------------------------------------------------------ watching
def _is_sign_in(path: str) -> bool:
    return any(path.startswith(p) for p in SIGN_IN_PATHS)


def observe(ip: str, status: int, method: str, path: str, ua: str, authenticated: bool = False,
            has_cookie: bool = False, listener: str = "app", device_id: str = "", headers: Any = None) -> None:
    """Called for every request PixelBro answered (the redirect listeners too). Normal requests return at once."""
    if not ip:
        return
    try:
        st = _load()
        if not st.get("enabled", True):
            return
        method = (method or "").upper()
        path = path or "/"
        if authenticated:
            if status == 403 and device_id:
                _device_denied(device_id, ip, path)
            return
        exploit = bool(_EXPLOIT_RE.search(path))
        tool = bool(_TOOL_UA_RE.search(ua or ""))
        odd = method not in OK_METHODS
        refused = status in REFUSED or status == 429
        injected = _injection(f"{path} {ua}")
        if not (exploit or tool or odd or injected or (refused and listener == "app")):
            return
        if protected(ip):
            return
        now = time.time()
        if len(_events) > MAX_SOURCES:
            for k in [k for k, q in _events.items() if not q or q[-1][0] < now - WINDOW_SEC][:1000]:
                _events.pop(k, None)
        q = _events.setdefault(ip, deque(maxlen=MAX_EVENTS))
        kind = "exploit" if exploit else "tool" if tool else "method" if odd else "rate" if status == 429 else "refused"
        quiet = has_cookie or _is_sign_in(path)  # a household device coming back, or someone signing in
        q.append((now, kind, status, method, _clean(path, 160), _clean(ua, 160), listener, quiet))
        intel.note_request(ip, method, path, ua, status, listener, headers)
        # Fixed rules: clear-cut attacks are blocked right away
        if injected:
            block(ip, 24 * 60, "sent text written to manipulate PixelBro's security model", rule="injection", severity="medium")
        elif exploit:
            block(ip, 24 * 60, f"probing for exploits ({_clean(path, 60)})", rule="exploit", severity="low")
        elif tool:
            block(ip, 24 * 60, f"scanner tool ({_clean(ua, 50)})", rule="scanner", severity="low")
        elif odd:
            block(ip, 6 * 60, f"unusual HTTP method {method[:12]}", rule="method", severity="low")
        else:
            recent = [e for e in q if e[0] >= now - 300]
            loud = [e for e in recent if not e[7]]
            if sum(1 for e in recent if e[1] == "rate") >= 5:
                block(ip, 30, "kept hitting the rate limit", rule="rate", severity="medium")
            elif sum(1 for e in loud if e[0] >= now - 120 and e[1] == "refused") >= 20:
                block(ip, 60, "a flood of refused requests", rule="flood", severity="medium")
    except Exception as exc:  # the sentinel must never break a request
        print(f"[sentinel] observe failed: {exc}", flush=True)


def pair_failure(ip: str) -> None:
    """A wrong pairing code. The pairing gate already slows guessing down; ten in an hour also blocks the address."""
    if not ip or not enabled() or protected(ip):
        return
    now = time.time()
    q = _pair_fails.setdefault(ip, deque(maxlen=50))
    q.append(now)
    n = sum(1 for t in q if t >= now - 3600)
    if n >= 10:
        block(ip, 12 * 60, f"guessing pairing codes ({n} wrong in an hour)", rule="pairing", severity="high")
        q.clear()
    elif n == 5:
        _recent("watch", ip, "5 wrong pairing codes in an hour", "medium")


def note(kind: str, ip: str, detail: str, severity: str = "medium") -> None:
    """Something worth the Host's attention that isn't blocked by address (a web page trying to use PixelBro
    through a household browser, a copied login cookie...)."""
    if not enabled():
        return
    _recent(kind, ip, detail, severity)
    if severity in ("high", "medium"):
        _notify(severity, f"Security: {detail}", push=severity == "high")


def _device_denied(device_id: str, ip: str, path: str) -> None:
    now = time.time()
    q = _device_denials.setdefault(device_id, deque(maxlen=100))
    q.append(now)
    if sum(1 for t in q if t >= now - 600) >= 15 and now - _device_alerted.get(device_id, 0) > 3600:
        _device_alerted[device_id] = now
        name = device_id
        try:
            conn = get_conn()
            row = conn.execute("SELECT device_name FROM remote_devices WHERE device_id = ?", (device_id,)).fetchone()
            conn.close()
            name = (row["device_name"] if row else "") or device_id
        except Exception:
            pass
        note("device", ip, f"the paired device '{_clean(name, 60)}' was refused 15+ times in 10 minutes "
                           f"(last: {_clean(path, 60)}); check it in Access", "medium")


# ------------------------------------------------------------------ the server model's judgement
_SYSTEM = (
    "You are PixelBro's security sentinel. PixelBro is a private household AI server that only the household's own "
    "paired phones and the owner's Mac use; those are never shown to you. Each numbered source below is an unknown "
    "internet address, described by counts and categories worked out by PixelBro's code. Decide for each:\n"
    "- \"block\": probing admin or login pages, config, backup or source files, many different unknown pages, a script "
    "or HTTP library poking at pages, or anything else that looks like scanning or guessing.\n"
    "- \"watch\": the PixelBro app being refused on its own API or sign-in pages (likely a household phone whose "
    "login lapsed), or too little to tell.\n"
    "- \"ok\": a web browser only asking for browser extras (favicon, robots.txt) or the home page: a person who "
    "opened the address.\n"
    "When unsure between block and watch, choose watch. Reply with ONLY JSON: {\"verdicts\": [{\"n\": 1, \"verdict\": "
    "\"block\", \"minutes\": 120, \"reason\": \"under 12 words\"}], \"summary\": \"at most two short sentences for the "
    "owner about what is happening and what you did\"}. minutes is 15 to 1440: longer for clearer attacks."
)


def _candidates(now: float) -> List[Tuple[str, List[Tuple]]]:
    out = []
    st = _load()
    for ip, q in list(_events.items()):
        if ip in st["blocks"]:
            continue
        ev = [e for e in q if e[0] >= now - WINDOW_SEC and not e[7]]
        if len(ev) < 3:
            continue
        seen = _decided.get(ip)
        if seen and (now - seen[0] < 1800 and len(ev) <= seen[1] + 2):
            continue  # judged recently and nothing much new
        if protected(ip):
            continue
        out.append((ip, ev))
    out.sort(key=lambda x: -len(x[1]))
    return out[:TRIAGE_MAX]


def _describe(n: int, ip: str, ev: List[Tuple], now: float) -> str:
    """What the model is told about one source: counts and categories worked out by code. No path, user agent or
    other text the requester wrote ever reaches it (a 4B model can be talked into anything)."""
    span = max(1, round((now - ev[0][0]) / 60))
    fmt = lambda d: ", ".join(f"{k} x{v}" for k, v in sorted(d.items(), key=lambda kv: -kv[1]))  # noqa: E731
    codes: Dict[str, int] = {}
    pages: Dict[str, int] = {}
    clients: Dict[str, int] = {}
    listeners: Dict[str, int] = {}
    for e in ev:
        codes[str(e[2])] = codes.get(str(e[2]), 0) + 1
        k = _page_kind(e[4])
        pages[k] = pages.get(k, 0) + 1
        c = _client_kind(e[5])
        clients[c] = clients.get(c, 0) + 1
        lname = "ports 80/443" if e[6] == "redirect" else "the app port"
        listeners[lname] = listeners.get(lname, 0) + 1
    distinct = len({e[4] for e in ev})
    return (f"#{n}: {len(ev)} refused or odd requests over {span} min to {fmt(listeners)}; answers {fmt(codes)}; "
            f"{distinct} different page{'s' if distinct != 1 else ''}: {fmt(pages)}; sent by {fmt(clients)}")


async def triage() -> int:
    """Asks the server model about grey-zone sources. Returns how many it blocked."""
    from . import server_llm

    now = time.time()
    _last["triage"] = now
    cands = _candidates(now)
    if not cands or not server_llm.available():
        return 0
    text = "\n".join(_describe(i + 1, ip, ev, now) for i, (ip, ev) in enumerate(cands))
    try:
        res = await asyncio.wait_for(server_llm.ask(_SYSTEM, f"Sources seen in the last {WINDOW_SEC // 60} minutes:\n{text}",
                                                    max_tokens=400, priority=server_llm.NORMAL, label="security sentinel"),
                                     timeout=600)
    except Exception as exc:
        print(f"[sentinel] model check failed: {str(exc)[:160]}", flush=True)
        return 0
    if not isinstance(res, dict):
        return 0
    done = 0
    for v in (res.get("verdicts") or [])[:TRIAGE_MAX]:
        if not isinstance(v, dict):
            continue
        try:
            n = int(v.get("n"))
        except (TypeError, ValueError):
            continue
        if not 1 <= n <= len(cands):
            continue
        ip, ev = cands[n - 1]
        _decided[ip] = (now, len(ev))
        verdict = str(v.get("verdict") or "").lower()
        reason = _clean(v.get("reason") or "suspicious activity", 140)
        if verdict == "block":
            while _model_blocks and _model_blocks[0] < now - 3600:
                _model_blocks.popleft()
            if len(_model_blocks) >= MODEL_BLOCKS_PER_HOUR:
                _recent("watch", ip, f"Model wanted to block ({reason}) but its hourly limit was reached", "medium")
                continue
            try:
                minutes = max(15, min(int(v.get("minutes") or 60), 1440))
            except (TypeError, ValueError):
                minutes = 60
            if block(ip, minutes, reason, by="model", severity="low"):
                _model_blocks.append(now)
                done += 1
        elif verdict == "watch":
            _recent("watch", ip, f"Watching: {reason}", "low")
    summary = _clean(res.get("summary"), 400)
    if summary:
        _load()["report"] = {"at": now, "text": summary, "sources": len(cands), "blocked": done}
        _dirty["v"] = True
    return done


# ------------------------------------------------------------------ the server itself
def os_status() -> Dict[str, Any]:
    """Pending updates and whether a reboot is needed (files any user may read on Ubuntu)."""
    out: Dict[str, Any] = {"updates": None, "security_updates": None, "reboot_required": False, "reboot_since": 0}
    try:
        txt = open("/var/lib/update-notifier/updates-available").read()
        m = re.search(r"(\d+)\s+updates?\s+can be applied", txt)
        s = re.search(r"(\d+)\s+of these updates are (?:standard )?security", txt)
        out["updates"] = int(m.group(1)) if m else (0 if "0 updates" in txt or txt.strip() == "" else None)
        out["security_updates"] = int(s.group(1)) if s else 0
    except Exception:
        pass
    try:
        import os

        st = os.stat("/var/run/reboot-required")
        out["reboot_required"] = True
        out["reboot_since"] = st.st_mtime
    except Exception:
        pass
    return out


async def _digest(now: float) -> None:
    """Once a day, if anything was blocked: a short report for the Host (push notification)."""
    st = _load()
    since = now - 86400
    blocks = [r for r in st["recent"] if r.get("kind") == "block" and r.get("at", 0) >= since]
    osx = os_status()
    lines = []
    if blocks:
        lines.append(f"Blocked {len(blocks)} address{'es' if len(blocks) != 1 else ''} in the last day.")
    if osx.get("reboot_required") and now - (osx.get("reboot_since") or now) > 3 * 86400:
        lines.append("The server has been waiting more than 3 days for a reboot after a system update.")
    if osx.get("security_updates"):
        lines.append(f"{osx['security_updates']} security update(s) are waiting on the server.")
    if not lines:
        return
    _notify("low", "Security digest: " + " ".join(lines), push=True)
    _recent("digest", "", " ".join(lines), "low")


async def loop() -> None:
    await asyncio.sleep(45)
    while True:
        try:
            now = time.time()
            st = _load()
            for ip in [ip for ip, b in list(st["blocks"].items()) if b.get("until", 0) <= now]:
                st["blocks"].pop(ip, None)
                _dirty["v"] = True
            for d in (_pair_fails, _device_denials):
                for k in [k for k, q in d.items() if not q or q[-1] < now - 3600]:
                    d.pop(k, None)
            if st.get("enabled", True):
                if now - _last["triage"] >= TRIAGE_EVERY_SEC:
                    await triage()
                if not _last.get("intel_backfill"):
                    # blocks from before the intel files existed get one (without the evidence, which is gone)
                    _last["intel_backfill"] = now
                    files = intel._load()
                    for ip, b in st["blocks"].items():
                        if ip not in files:
                            intel.on_block(ip, [], b.get("reason", ""), b.get("by", ""), b.get("rule", ""), b.get("minutes", 0))
                            files[ip]["last_blocked"] = b.get("at", now)
                await intel.enrich_pending()
                intel.save()
                if now - _last["digest"] >= 86400:
                    if _last["digest"]:
                        await _digest(now)
                    _last["digest"] = now
            _save()
        except Exception as exc:
            print(f"[sentinel] {str(exc)[:200]}", flush=True)
        await asyncio.sleep(20)


def start_background() -> None:
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(loop())


# ------------------------------------------------------------------ for the Host's panel
def status() -> Dict[str, Any]:
    st = _load()
    now = time.time()
    blocks = sorted(({"ip": ip, **b, "left_min": max(0, round((b.get("until", 0) - now) / 60)), "intel": intel.summary(ip)}
                     for ip, b in st["blocks"].items() if b.get("until", 0) > now), key=lambda b: -b.get("at", 0))
    watching = []
    for ip, q in _events.items():
        ev = [e for e in q if e[0] >= now - WINDOW_SEC and not e[7]]
        if ev and ip not in st["blocks"]:
            watching.append({"ip": ip, "events": len(ev), "last": round(ev[-1][0]), "sample": ev[-1][4][:80]})
    watching.sort(key=lambda w: -w["events"])
    _refresh_household()
    return {"enabled": st.get("enabled", True), "blocks": blocks, "watching": watching[:20],
            "recent": list(reversed(st["recent"][-40:])), "report": st.get("report") or {}, "allow": st.get("allow") or [],
            "stats": st.get("stats") or {}, "household_addresses": len(_household["ips"]) + len(_household["nets"]),
            "last_check": _last["triage"], "os": os_status()}


def update(body: Dict[str, Any]) -> Dict[str, Any]:
    """The Host's changes: on/off, unblock, block by hand, allow list."""
    st = _load()
    if "enabled" in body and body["enabled"] is not None:
        st["enabled"] = bool(body["enabled"])
    if body.get("unblock"):
        unblock(str(body["unblock"]).strip())
    if body.get("block_ip"):
        ip = str(body["block_ip"]).strip()
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            raise ValueError("That isn't an IP address.")
        if protected(ip):
            raise ValueError("That address is protected (household, private, Tailscale or allow-listed).")
        block(ip, max(5, min(int(body.get("minutes") or 1440), 7 * 1440)), _clean(body.get("reason") or "blocked by the Host", 120),
              by="host", rule="host", severity="low")
    for key, add in (("allow_add", True), ("allow_remove", False)):
        val = str(body.get(key) or "").strip()
        if not val:
            continue
        try:
            net = str(ipaddress.ip_network(val, strict=False))
        except ValueError:
            raise ValueError("Use an IP address or a range like 203.0.113.0/24.")
        allow = [a for a in st["allow"] if a != net]
        if add:
            allow.append(net)
            for ip in [ip for ip in st["blocks"] if ipaddress.ip_address(ip) in ipaddress.ip_network(net)]:
                st["blocks"].pop(ip, None)
        st["allow"] = allow[-100:]
    _dirty["v"] = True
    _save(force=True)
    return status()
