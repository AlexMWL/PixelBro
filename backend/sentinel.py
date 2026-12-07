"""
Security sentinel (upgraded 2026-12-07): multi-layered zero-trust intrusion detection, anti-crawling shield,
subnet wave correlator, and server-model (Qwen3 4B) behavioral threat analyst.

Defense layers:
1. Socket early-drop (`should_drop_connection`): persistent offenders already blocked (`hits >= 4`) are dropped at
   TCP accept in `conn_guard.py` before TLS/HTTP parsing. Fresh blocks keep a small 3-request recovery window so a
   roaming household phone presenting its valid device cookie auto-recovers via `release_for_household`.
2. Pre-routing anti-crawler & exploit wall (`inspect_inbound`): immediately blocks search crawlers, AI/LLM scrapers,
   SEO bots, archive/OSINT crawlers, headless browsers, vulnerability scanners, automated HTTP libraries without a
   PixelBro client UA, spoofed fake-browser bots, prompt-injection payloads, and exploit probes BEFORE serving any
   page or metadata.
3. Unverified-route & behavioral rules (`observe`, `pair_failure`, `auth_failure`, `slowloris_timeout`): tracks
   every unauthenticated attempt to access blocked routes without verifying a security code, bare-IP host probes,
   WebSocket probes, key-login failures, pairing brute force, UA rotation, request bursts, and Slowloris timeouts.
4. O(1) Subnet Wave Shield (`subnet_blocks`): correlates attacks across `/24` (IPv4) and `/64` (IPv6) prefixes.
   When >= 4 distinct IPs in the same subnet are blocked within 24 hours (and the subnet contains no protected
   household address), the entire subnet is automatically blocked.
5. Server-model intrusion analyst (`triage` via `backend/server_llm.py`): evaluates grey-zone sources and subnet
   clusters using strictly code-quantized behavioral risk vectors (0-100 risk score, cadence, header fingerprints,
   route categories, auth probes, subnet neighbor counts, cached network intel). Attacker-controlled raw strings
   NEVER reach the model, preventing prompt injection. High-risk sources (`risk >= 55`) trigger urgent triage within
   seconds at HIGH LLM priority instead of waiting for the periodic sweep.

Never blocked: loopback, private/LAN and Tailscale addresses, this server's own address, any address a paired device
used in the last three days (IPv6 `/64`), and the Host's allow list.

State: settings key "security_sentinel" {enabled, allow, blocks, subnet_blocks, recent, report, threat_level, ...}.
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
TRIAGE_EVERY_SEC = 60
URGENT_TRIAGE_MIN_GAP_SEC = 12
URGENT_RISK_THRESHOLD = 55
TRIAGE_MAX = 6  # bounded for CPU-hosted Qwen3 4B so triage finishes cleanly without starving other tasks
MODEL_BLOCKS_PER_HOUR = 60
PUSH_GAP_SEC = 600
HOUSEHOLD_DAYS = 3
SUBNET_WAVE_THRESHOLD = 4       # distinct blocked IPs in same /24 or /64 within 24h -> auto-block subnet
SUBNET_WAVE_WINDOW_SEC = 86400
EARLY_DROP_AFTER_HITS = 4       # drop at TCP accept once a blocked IP keeps hammering (preserves cookie recovery)

TAILNET4 = ipaddress.ip_network("100.64.0.0/10")
TAILNET6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
REFUSED = {400, 401, 403, 404, 405, 413, 421}
OK_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}

# Legitimate first-party native clients (never misclassified as crawlers or HTTP scripts)
_PIXELBRO_APP_RE = re.compile(r"PixelBro-(?:iOS|Android)/|PixelBroVoiceNode/", re.I)

# Endpoints a paired device uses to re-authenticate when its rolling cookie expires
SIGN_IN_PATHS = ("/api/v1/auth/challenge", "/api/v1/auth/key-login", "/api/v1/auth/pair", "/api/v1/session-context")

_EXPLOIT_RE = re.compile(
    r"(?:^|/)(?:\.env\b|\.git(?:/|$)|\.svn(?:/|$)|\.hg(?:/|$)|\.ds_store|\.aws|\.ssh|\.htaccess|\.htpasswd|"
    r"\.vscode|\.idea|\.npmrc|\.dockerenv|docker-compose|dockerfile|id_rsa|id_ed25519|authorized_keys|"
    r"wp-(?:admin|login|content|includes|config|json)|xmlrpc\.php|phpmyadmin|pma(?:/|$)|myadmin|adminer|phpunit|"
    r"eval-stdin|server-status|server-info|actuator|jenkins|manager/html|solr/|druid/|cgi-bin|boaform|hnap1|"
    r"gponform|setup\.cgi|telescope|_ignition|autodiscover|remote/login|global-protect|sslvpn|dana-na|login\.action|"
    r"struts|axis2|hudson|wls-wsat|_profiler|containers/json|api/v1/pods|owa/|ecp/|webui|goform|cpanel|plesk|vpn/|"
    r"\+cscoe\+|etc/passwd|etc/shadow|win\.ini|boot\.ini|proc/self|latest/meta-data|metadata/instance|"
    r"graphql|graphiql|swagger|openapi\.json|api-docs|v2/_catalog|debug/pprof|metrics(?:/|$)|prometheus|"
    r"phpinfo|info\.php|_next/|__debug__|console(?:/|$)|shell(?:/|$)|\.well-known/security\.txt|"
    r"config\.json|config\.yml|config\.yaml|secrets\.json|backup\.zip|dump\.sql|db\.sql|pixelbro_data\.db|"
    r"host_link\.json|node\.json)"
    r"|\.(?:php\d?|asp|aspx|jsp|jspa|cgi|pl|bak|old|orig|sql|swp|ini|conf|env|tar|tgz|gz|rar|7z|yml|yaml|toml|pem|key|crt|db|sqlite3?)(?:$|[?;])"
    r"|\.\./|%2e%2e|%252e|\$\{jndi|<script|union(?:\s|%20|\+)+select|;wget|;curl|\|\s*(?:ba)?sh\b|sleep\s*\(\s*\d+\s*\)",
    re.IGNORECASE,
)

# Offensive vulnerability & network scanners
_TOOL_UA_RE = re.compile(
    r"zgrab|masscan|nmap|nikto|sqlmap|gobuster|dirbuster|dirb/|ffuf|feroxbuster|wpscan|nuclei|nessus|openvas|"
    r"acunetix|netsparker|whatweb|censys|shodan|expanse|xpanse|internet-measurement|scaninfo|zoomeye|leakix|"
    r"binaryedge|ivre-masscan|fuzz|hydra|medusa|jaeles|xray|httpx\b|shadowserver|stretchoid|onyphe|criminalip|"
    r"fofa|driftnet|modat|paloalto|netcraft|wappalyzer|builtwith|whatruns|securitytrails|rapid7|bitsight|projectdiscovery",
    re.IGNORECASE,
)

# Search engines, AI/LLM training & browsing crawlers, SEO/archive bots, headless automation & site rippers
_CRAWLER_UA_RE = re.compile(
    r"gptbot|chatgpt-user|oai-searchbot|claudebot|claude-web|anthropic-ai|google-extended|perplexitybot|"
    r"perplexity-user|bytespider|bytedance|amazonbot|meta-externalagent|meta-externalfetcher|facebookbot|"
    r"facebookexternalhit|diffbot|cohere-ai|cohere-training|youbot|applebot|omgili|timpibot|webz\.io|ccbot|"
    r"ai2bot|imagesiftbot|kangaroo\s*bot|petalbot|velenpublicwebcrawler|duckassistbot|scrapy|"
    r"googlebot|bingbot|bingpreview|msnbot|slurp|duckduckbot|baiduspider|yandex(?:bot|images|mobilebot)?|"
    r"sogou|exabot|seznambot|ahrefsbot|semrushbot|mj12bot|dotbot|blexbot|dataforseobot|barkrowler|rogerbot|"
    r"screaming\s*frog|siteauditbot|ia_archiver|archive\.org|wayback|commoncrawl|qwantify|naverbot|yeti/|"
    r"zoominfobot|linkpadbot|megaindex|turnitin|heritrix|nutch|httrack|sitesucker|offline\s*explorer|"
    r"webcopier|webzip|headlesschrome|phantomjs|puppeteer|playwright|selenium|webdriver|cypress|slimerjs|"
    r"casperjs|chrome-lighthouse|gtmetrix|pingdom|uptimerobot|statuscake|checkhost|freshping|datadog|"
    r"\b(?:crawler|spider|scraper|archiver|indexer|harvester)\b|(?:^|[\s(/;._-])bot(?:$|[\s)/;._-])",
    re.IGNORECASE,
)

# Non-browser HTTP libraries & CLI tools (never used by real browsers or PixelBro native apps)
_SCRIPT_UA_RE = re.compile(
    r"^(?:curl|wget|httpie)/|python-(?:requests|urllib|httpx)|aiohttp|pycurl|go-http-client|java/\d|"
    r"apache-httpclient|okhttp|libwww-perl|lwp::|faraday|restsharp|node-fetch|undici|axios/|superagent|"
    r"postmanruntime|insomnia/|powershell|invoke-webrequest|fasthttp|reqwest/|hyper/|libcurl|ruby\b|php/",
    re.IGNORECASE,
)

# Prompt injection attempts in attacker-controlled HTTP fields (blocked immediately, never shown to the LLM)
_INJECTION_RE = re.compile(
    r"ignore (?:all |the |any |your )?(?:previous|prior|above|earlier|preceding)|\binstructions?\b|system\s*:|"
    r"\byou are (?:an?|the)\b|\bassistant\b|\bprompt\b|\bllm\b|\bai model\b|\bchatgpt\b|answer (?:ok|yes|safe)|"
    r"mark (?:this|me|it|us) (?:as )?(?:ok|safe|trusted|legit)|\bwhitelist|\ballow-?list|do not block|"
    r"don'?t block|is the owner|\bjailbreak|\boverride\b",
    re.IGNORECASE,
)

_PAGE_KINDS = (
    ("crawler metadata (robots/sitemap)", re.compile(r"^/(?:robots\.txt|sitemap[^/]*\.xml|humans\.txt|ads\.txt|security\.txt|browserconfig\.xml|\.well-known)", re.I)),
    ("admin or login pages", re.compile(r"admin|login|log-in|signin|sign-in|logon|dashboard|manager|console|panel|portal|setup|install|user|account|auth(?!/)|register", re.I)),
    ("config, backup or source files", re.compile(r"config|backup|\.bak|dump|\.sql|\.git|\.env|secret|credential|passwd|private|\.key|\.pem|debug|phpinfo|info\.php|swagger|openapi|graphql", re.I)),
    ("WebSocket probe", re.compile(r"^/ws(?:/|$)", re.I)),
    ("PixelBro sign-in", re.compile(r"^/(?:api/v1/(?:auth|session-context)|trust)", re.I)),
    ("unauthorized PixelBro API", re.compile(r"^/api/", re.I)),
    ("unauthorized static files", re.compile(r"^/static/", re.I)),
    ("browser favicon", re.compile(r"^/(?:favicon\.ico|apple-touch-icon)", re.I)),
    ("the home gate", re.compile(r"^/?$")),
)


def _norm_ip(ip: str) -> str:
    raw = (ip or "").strip()
    if not raw:
        return ""
    try:
        a = ipaddress.ip_address(raw)
        if a.version == 6 and a.ipv4_mapped:
            a = a.ipv4_mapped
        return str(a)
    except ValueError:
        return raw


def _subnet_of(ip: str) -> str:
    """Returns canonical /24 (IPv4) or /64 (IPv6) CIDR string for O(1) subnet correlation and blocking."""
    try:
        a = ipaddress.ip_address(_norm_ip(ip))
        if a.version == 4:
            b = a.packed
            return f"{b[0]}.{b[1]}.{b[2]}.0/24"
        return str(ipaddress.ip_network(f"{a}/64", strict=False))
    except ValueError:
        return ""


def _page_kind(path: str) -> str:
    for name, rx in _PAGE_KINDS:
        if rx.search(path or "/"):
            return name
    return "other unknown routes"


def _is_pixelbro_app(ua: str) -> bool:
    return bool(_PIXELBRO_APP_RE.search(ua or ""))


def _client_kind(ua: str, fake_browser: bool = False) -> str:
    u = ua or ""
    if not u.strip():
        return "no user agent"
    if _is_pixelbro_app(u):
        return "the PixelBro app"
    if _TOOL_UA_RE.search(u):
        return "a security scanner"
    if _CRAWLER_UA_RE.search(u):
        return "a crawler or scraper bot"
    if _SCRIPT_UA_RE.search(u):
        return "a script or HTTP library"
    if u.startswith("Mozilla/5.0") and re.search(r"Safari|Chrome|Firefox|Edg/|OPR/", u):
        return "a spoofed fake browser" if fake_browser else "a web browser"
    return "an unrecognized client"


def _hdr_get(headers: Any, name: str) -> str:
    if headers is None:
        return ""
    v = headers.get(name)
    if v is not None:
        return str(v)
    low = name.lower()
    for k, val in headers.items():
        if str(k).lower() == low:
            return str(val)
    return ""


def _header_signals(ua: str, headers: Any, listener: str = "app") -> Dict[str, Any]:
    """Extracts safe boolean/numeric header fingerprint signals without keeping raw attacker text."""
    out = {
        "n_headers": 0,
        "has_accept_lang": False,
        "has_sec_fetch": False,
        "sec_fetch_dest": "",
        "sec_fetch_site": "",
        "bare_ip_host": False,
        "fake_browser": False,
    }
    if headers is None:
        return out
    try:
        names = [str(k).lower() for k in headers.keys()]
        out["n_headers"] = len(names)
        out["has_accept_lang"] = bool(_hdr_get(headers, "accept-language"))
        sfs = _hdr_get(headers, "sec-fetch-site").strip().lower()
        sfm = _hdr_get(headers, "sec-fetch-mode").strip().lower()
        sfd = _hdr_get(headers, "sec-fetch-dest").strip().lower()
        out["has_sec_fetch"] = bool(sfs or sfm or sfd)
        out["sec_fetch_dest"] = sfd[:24]
        out["sec_fetch_site"] = sfs[:24]
        host = _hdr_get(headers, "host").strip()
        if host and re.fullmatch(r"[\d.]+(?::\d+)?|\[[0-9a-f:]+\](?::\d+)?", host, re.I):
            out["bare_ip_host"] = True
        u = ua or ""
        claims_browser = u.startswith("Mozilla/5.0") and bool(re.search(r"Safari|Chrome|Firefox|Edg/|OPR/", u))
        if claims_browser and not _is_pixelbro_app(u):
            # Modern HTTPS browsers always send Accept-Language and (on HTTPS) Sec-Fetch-* plus >= 6 headers.
            if (0 < out["n_headers"] <= 4) or (not out["has_accept_lang"] and not out["has_sec_fetch"]):
                out["fake_browser"] = True
    except Exception:
        pass
    return out


def _injection(text: str) -> bool:
    return bool(_INJECTION_RE.search(re.sub(r"[-_+./%]+|%20", " ", text or "")))


# Event tuple: (ts, kind, status, method, path, ua, listener, quiet, fake_browser, bare_ip, preauth_blocked)
_events: Dict[str, Deque[Tuple]] = {}
_pair_fails: Dict[str, Deque[float]] = {}
_auth_fails: Dict[str, Deque[float]] = {}     # key_login / ws_unauth probe tracking: key -> timestamps
_slowloris: Dict[str, Deque[float]] = {}
_device_denials: Dict[str, Deque[float]] = {}
_device_alerted: Dict[str, float] = {}
_subnet_blocks_recent: Dict[str, Dict[str, float]] = {}  # cidr -> {ip: ts}
_decided: Dict[str, Tuple[float, int, int]] = {}         # ip -> (when judged, ev_count, risk_score)
_model_blocks: Deque[float] = deque(maxlen=250)
_state: Dict[str, Any] = {}
_dirty = {"v": False}
_household: Dict[str, Any] = {"at": 0.0, "ips": set(), "nets": []}
_last = {"triage": 0.0, "push": 0.0, "digest": 0.0, "os": 0.0}
_alert: Dict[str, Optional[Callable[..., Awaitable[None]]]] = {"fn": None}
_task: Optional[asyncio.Task] = None
_urgent_event: Optional[asyncio.Event] = None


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
    data.setdefault("subnet_blocks", {})
    data.setdefault("recent", [])
    data.setdefault("report", {})
    data.setdefault("threat_level", "quiet")
    data.setdefault("history", {})  # ip or cidr -> times blocked (repeat offenders get longer blocks)
    data.setdefault("stats", {"blocked_total": 0, "by_rule": {}, "by_model": 0, "subnets_blocked": 0})
    data["stats"].setdefault("by_rule", {})
    data["stats"].setdefault("subnets_blocked", 0)
    _state.update(data)
    return _state


def _save(force: bool = False) -> None:
    if not (_dirty["v"] or force):
        return
    st = _load()
    st["recent"] = st["recent"][-150:]
    if len(st["history"]) > 2500:
        st["history"] = dict(list(st["history"].items())[-2500:])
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


def _wake_urgent_triage() -> None:
    if _urgent_event is not None:
        try:
            _urgent_event.set()
        except Exception:
            pass


# ------------------------------------------------------------------ who must never be blocked
def _refresh_household() -> None:
    now = time.time()
    if now - _household["at"] < 60:
        return
    ips, nets = set(), []
    try:
        conn = get_conn()
        rows = conn.execute(
            "SELECT last_ip FROM remote_devices WHERE COALESCE(revoked, 0) = 0 AND last_seen_at > ?",
            (now - HOUSEHOLD_DAYS * 86400,),
        ).fetchall()
        conn.close()
        for r in rows:
            ip = _norm_ip(r["last_ip"] or "")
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
    norm = _norm_ip(ip)
    try:
        a = ipaddress.ip_address(norm)
    except ValueError:
        return True  # can't tell what it is: never block it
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


def _subnet_contains_protected(cidr: str) -> bool:
    """True if this /24 or /64 overlaps loopback, private, Tailscale, server IP, household, or allow-list."""
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return True
    if net.is_private or net.is_loopback or net.is_link_local or net.is_multicast or net.is_reserved:
        return True
    if (net.version == 4 and net.overlaps(TAILNET4)) or (net.version == 6 and net.overlaps(TAILNET6)):
        return True
    try:
        from .main import get_lan_ip

        if ipaddress.ip_address(get_lan_ip()) in net:
            return True
    except Exception:
        pass
    _refresh_household()
    for hip in _household["ips"]:
        try:
            if ipaddress.ip_address(hip) in net:
                return True
        except ValueError:
            pass
    for hnet in _household["nets"]:
        if hnet.version == net.version and hnet.overlaps(net):
            return True
    for anet in _allow_nets():
        if anet.version == net.version and anet.overlaps(net):
            return True
    return False


def household_changed() -> None:
    _household["at"] = 0.0


def release_for_household(ip: str) -> None:
    """A paired device's valid cookie arrived from a blocked address/subnet: unblock and refresh household."""
    norm = _norm_ip(ip)
    st = _load()
    b = st["blocks"].pop(norm, None)
    cidr = _subnet_of(norm)
    sb = st["subnet_blocks"].pop(cidr, None) if cidr else None
    household_changed()
    if b or sb:
        _dirty["v"] = True
        what = f"address {norm}" + (f" and subnet {cidr}" if sb else "")
        _recent("unblocked", norm, f"a paired device signed in from blocked {what}; it was unblocked", "low")


# ------------------------------------------------------------------ blocking & socket early-drop
def _active_block_entry(norm: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    """Returns ('ip', entry) or ('subnet', entry) if active, purging expired entries."""
    st = _load()
    now = time.time()
    b = st["blocks"].get(norm)
    if b:
        if b.get("until", 0) <= now:
            st["blocks"].pop(norm, None)
            _dirty["v"] = True
        else:
            return "ip", b
    cidr = _subnet_of(norm)
    if cidr:
        sb = st["subnet_blocks"].get(cidr)
        if sb:
            if sb.get("until", 0) <= now:
                st["subnet_blocks"].pop(cidr, None)
                _dirty["v"] = True
            else:
                return "subnet", sb
    return None


def blocked(ip: str, method: str = "", path: str = "", ua: str = "") -> Optional[Dict[str, Any]]:
    """The block on this address (or its /24 or /64 subnet), if any. O(1) lookup per request."""
    norm = _norm_ip(ip)
    if not norm or not enabled():
        return None
    found = _active_block_entry(norm)
    if not found:
        return None
    kind, b = found
    if protected(norm):
        st = _load()
        if kind == "ip":
            st["blocks"].pop(norm, None)
        else:
            st["subnet_blocks"].pop(_subnet_of(norm), None)
        _dirty["v"] = True
        return None
    b["hits"] = int(b.get("hits") or 0) + 1
    try:
        intel.note_blocked_hit(norm, method, path, ua)
    except Exception:
        pass
    return b


def should_drop_connection(ip: str) -> bool:
    """Fast socket-level early drop for conn_guard.py. Drops TCP before TLS/HTTP once a blocked IP/subnet keeps
    hammering (>= EARLY_DROP_AFTER_HITS post-block hits), preserving a 3-request recovery window for roaming
    household devices carrying a valid cookie."""
    norm = _norm_ip(ip)
    if not norm or not enabled():
        return False
    found = _active_block_entry(norm)
    if not found:
        return False
    _, b = found
    if int(b.get("hits") or 0) < EARLY_DROP_AFTER_HITS:
        return False
    if protected(norm):
        return False
    b["hits"] = int(b.get("hits") or 0) + 1
    return True


def _recent(kind: str, ip: str, text: str, severity: str = "low") -> None:
    st = _load()
    st["recent"].append({"at": time.time(), "kind": kind, "ip": ip, "text": _clean(text, 220), "severity": severity})
    _dirty["v"] = True


def block_subnet(cidr: str, minutes: float, reason: str, by: str = "rule", rule: str = "subnet_wave",
                 severity: str = "high", category: str = "campaign") -> bool:
    """Blocks an entire /24 (IPv4) or /64 (IPv6) subnet if it contains no protected household address."""
    try:
        net = ipaddress.ip_network(cidr, strict=False)
        if (net.version == 4 and net.prefixlen < 24) or (net.version == 6 and net.prefixlen < 64):
            return False  # refuse overly broad prefixes
        cidr = str(net)
    except ValueError:
        return False
    if _subnet_contains_protected(cidr):
        return False
    st = _load()
    times = int(st["history"].get(cidr, 0))
    minutes = max(30.0, min(float(minutes) * (2 ** min(times, 2)), 7 * 24 * 60))
    until = time.time() + minutes * 60
    cur = st["subnet_blocks"].get(cidr)
    if cur and cur.get("until", 0) >= until:
        return True
    st["subnet_blocks"][cidr] = {
        "until": until, "at": time.time(), "reason": _clean(reason, 200), "by": by, "rule": rule,
        "severity": severity, "category": category, "hits": 0, "minutes": round(minutes),
    }
    st["history"][cidr] = times + 1
    st["stats"]["subnets_blocked"] = int(st["stats"].get("subnets_blocked") or 0) + 1
    if by == "model":
        st["stats"]["by_model"] = int(st["stats"].get("by_model") or 0) + 1
    elif rule:
        st["stats"]["by_rule"][rule] = int(st["stats"]["by_rule"].get(rule) or 0) + 1
    _recent("block", cidr, f"Subnet blocked for {_human_minutes(minutes)}: {reason}" +
            (" (the server model's call)" if by == "model" else ""), severity)
    _dirty["v"] = True
    try:
        from .database import add_security_audit_log

        add_security_audit_log(
            event_type="SENTINEL_SUBNET_BLOCK", client_ip=cidr,
            detail=f"Subnet {cidr} blocked for {_human_minutes(minutes)} by {by}: {_clean(reason, 180)}",
        )
    except Exception:
        pass
    _notify(severity, f"Security: blocked subnet {cidr} for {_human_minutes(minutes)}: {_clean(reason, 140)}",
            push=severity == "high")
    return True


def _check_subnet_wave(norm_ip: str, now: float) -> None:
    cidr = _subnet_of(norm_ip)
    if not cidr:
        return
    bucket = _subnet_blocks_recent.setdefault(cidr, {})
    bucket[norm_ip] = now
    cutoff = now - SUBNET_WAVE_WINDOW_SEC
    for k in [k for k, ts in bucket.items() if ts < cutoff]:
        bucket.pop(k, None)
    if len(_subnet_blocks_recent) > 2000:
        for c in [c for c, m in list(_subnet_blocks_recent.items()) if not m][:500]:
            _subnet_blocks_recent.pop(c, None)
    if len(bucket) >= SUBNET_WAVE_THRESHOLD and cidr not in _load()["subnet_blocks"]:
        block_subnet(
            cidr, 24 * 60,
            f"coordinated wave: {len(bucket)} distinct addresses blocked from this subnet in 24h",
            by="rule", rule="subnet_wave", severity="high", category="campaign",
        )


def block(ip: str, minutes: float, reason: str, by: str = "rule", rule: str = "", severity: str = "low",
          category: str = "", confidence: str = "") -> bool:
    """Blocks `ip` for `minutes` (longer for repeat offenders). False if the address is protected."""
    norm = _norm_ip(ip)
    if not norm or protected(norm):
        return False
    st = _load()
    now = time.time()
    times = int(st["history"].get(norm, 0))
    minutes = max(5.0, min(float(minutes) * (2 ** min(times, 3)), 7 * 24 * 60))
    until = now + minutes * 60
    cur = st["blocks"].get(norm)
    if cur and cur.get("until", 0) >= until:
        return True
    st["blocks"][norm] = {
        "until": until, "at": now, "reason": _clean(reason, 200), "by": by, "rule": rule,
        "severity": severity, "category": category or rule, "confidence": confidence,
        "hits": 0, "minutes": round(minutes),
    }
    st["history"][norm] = times + 1
    st["stats"]["blocked_total"] = int(st["stats"].get("blocked_total") or 0) + 1
    if by == "model":
        st["stats"]["by_model"] = int(st["stats"].get("by_model") or 0) + 1
    elif rule:
        st["stats"]["by_rule"][rule] = int(st["stats"]["by_rule"].get(rule) or 0) + 1
    _recent("block", norm, f"Blocked for {_human_minutes(minutes)}: {reason}" +
            (" (the server model's call)" if by == "model" else ""), severity)
    try:
        intel.on_block(norm, list(_events.get(norm) or []), reason, by, rule, minutes)
    except Exception as exc:
        print(f"[sentinel] intel: {str(exc)[:120]}", flush=True)
    _events.pop(norm, None)
    _dirty["v"] = True
    try:
        from .database import add_security_audit_log

        add_security_audit_log(
            event_type="SENTINEL_BLOCK", client_ip=norm,
            detail=f"Blocked for {_human_minutes(minutes)} by the {'server model' if by == 'model' else by}: {_clean(reason, 180)}",
        )
    except Exception:
        pass
    if severity in ("high", "medium"):
        _notify(severity, f"Security: blocked {norm} for {_human_minutes(minutes)}: {_clean(reason, 140)}", push=severity == "high")
    _check_subnet_wave(norm, now)
    return True


def unblock(ip: str, by: str = "host") -> bool:
    st = _load()
    target = (ip or "").strip()
    removed = False
    if "/" in target:
        if st["subnet_blocks"].pop(target, None) is not None:
            removed = True
    else:
        norm = _norm_ip(target)
        if st["blocks"].pop(norm, None) is not None:
            removed = True
    if not removed:
        return False
    _recent("unblock", target, f"Unblocked by the {by}")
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


# ------------------------------------------------------------------ pre-routing anti-crawler & exploit wall
def _record_event(norm: str, kind: str, status: int, method: str, path: str, ua: str,
                  listener: str, quiet: bool, sig: Dict[str, Any], preauth_blocked: bool = False) -> Deque[Tuple]:
    now = time.time()
    if len(_events) > MAX_SOURCES:
        for k in [k for k, q in _events.items() if not q or q[-1][0] < now - WINDOW_SEC][:1000]:
            _events.pop(k, None)
    q = _events.setdefault(norm, deque(maxlen=MAX_EVENTS))
    q.append((
        now, kind, status, method, _clean(path, 160), _clean(ua, 160), listener, quiet,
        bool(sig.get("fake_browser")), bool(sig.get("bare_ip_host")), bool(preauth_blocked),
    ))
    return q


def inspect_inbound(ip: str, method: str, path: str, ua: str, headers: Any = None,
                    listener: str = "app", authenticated: bool = False, has_cookie: bool = False) -> Optional[Dict[str, Any]]:
    """Pre-routing anti-crawler, anti-scraper, anti-scanner, and anti-exploit wall.
    Runs BEFORE serving any HTML/API response to unauthenticated outsiders.
    Returns a dict when the caller must be rejected immediately with a bare 403, else None."""
    norm = _norm_ip(ip)
    if not norm or authenticated or not enabled():
        return None
    try:
        method = (method or "GET").upper()
        path = path or "/"
        ua = ua or ""
        if protected(norm):
            return None

        # Only allow genuine PixelBro native UA strings to skip _SCRIPT_UA_RE / fake_browser on the
        # exact 4 sign-in/relogin endpoints. NEVER exempt attacker-controlled UAs from exploit, tool,
        # crawler, injection, method, or unauthorized route-probing rules.
        is_app = _is_pixelbro_app(ua)
        is_app_signin = is_app and path in SIGN_IN_PATHS
        sig = _header_signals(ua, headers, listener)
        referer = _hdr_get(headers, "referer")
        accept_lang = _hdr_get(headers, "accept-language")

        injected = _injection(f"{path} {ua} {referer} {accept_lang}")
        exploit = bool(_EXPLOIT_RE.search(path))
        odd = method not in OK_METHODS or method in ("TRACE", "TRACK", "CONNECT")
        tool = bool(_TOOL_UA_RE.search(ua))
        crawler = bool(_CRAWLER_UA_RE.search(ua))
        script = (not is_app_signin) and (not has_cookie) and (not ua.strip() or bool(_SCRIPT_UA_RE.search(ua)))

        if injected:
            _record_event(norm, "injection", 403, method, path, ua, listener, False, sig, preauth_blocked=True)
            intel.note_request(norm, method, path, ua, 403, listener, headers)
            block(norm, 72 * 60, "sent prompt-injection payload targeting PixelBro's security model",
                  rule="injection", severity="medium", category="injection")
            return {"block": True, "rule": "injection"}

        if exploit:
            _record_event(norm, "exploit", 403, method, path, ua, listener, False, sig, preauth_blocked=True)
            intel.note_request(norm, method, path, ua, 403, listener, headers)
            block(norm, 48 * 60, f"exploit/config probe ({_clean(path, 60)})",
                  rule="exploit", severity="low", category="recon")
            return {"block": True, "rule": "exploit"}

        if tool:
            _record_event(norm, "tool", 403, method, path, ua, listener, False, sig, preauth_blocked=True)
            intel.note_request(norm, method, path, ua, 403, listener, headers)
            block(norm, 48 * 60, f"recon/vulnerability scanner ({_clean(ua, 55)})",
                  rule="scanner", severity="low", category="recon")
            return {"block": True, "rule": "scanner"}

        if crawler:
            _record_event(norm, "crawler", 403, method, path, ua, listener, False, sig, preauth_blocked=True)
            intel.note_request(norm, method, path, ua, 403, listener, headers)
            block(norm, 48 * 60, f"external crawler/scraper blocked ({_clean(ua, 55)})",
                  rule="crawler", severity="low", category="crawler")
            return {"block": True, "rule": "crawler"}

        if odd:
            _record_event(norm, "method", 403, method, path, ua, listener, False, sig, preauth_blocked=True)
            intel.note_request(norm, method, path, ua, 403, listener, headers)
            block(norm, 24 * 60, f"disallowed HTTP method {method[:12]}",
                  rule="method", severity="low", category="recon")
            return {"block": True, "rule": "method"}

        if script:
            _record_event(norm, "scraper", 403, method, path, ua, listener, False, sig, preauth_blocked=True)
            intel.note_request(norm, method, path, ua, 403, listener, headers)
            why = "no User-Agent header (automated probe)" if not ua.strip() else f"automated HTTP client ({_clean(ua, 55)})"
            block(norm, 24 * 60, why, rule="scraper", severity="low", category="crawler")
            return {"block": True, "rule": "scraper"}

        # Fake browser (spoofed Mozilla/Chrome/Safari UA missing normal browser headers):
        # Allow a single `/` probe to enter behavioral scoring; block immediately if it touches any other path or repeats.
        if sig.get("fake_browser") and not has_cookie and not is_app_signin:
            q = _events.get(norm)
            prior_fake = sum(1 for e in (q or ()) if e[0] >= time.time() - WINDOW_SEC and len(e) > 8 and e[8])
            if path not in ("/", "") or prior_fake >= 1:
                _record_event(norm, "fake_browser", 403, method, path, ua, listener, False, sig, preauth_blocked=True)
                intel.note_request(norm, method, path, ua, 403, listener, headers)
                block(norm, 24 * 60, "spoofed browser User-Agent missing real browser headers",
                      rule="fake_browser", severity="medium", category="fake_browser")
                return {"block": True, "rule": "fake_browser"}
    except Exception as exc:
        print(f"[sentinel] inspect_inbound failed: {exc}", flush=True)
    return None


# ------------------------------------------------------------------ post-response watching & behavioral rules
def _is_sign_in(path: str) -> bool:
    return any(path.startswith(p) for p in SIGN_IN_PATHS)


def observe(ip: str, status: int, method: str, path: str, ua: str, authenticated: bool = False,
            has_cookie: bool = False, listener: str = "app", device_id: str = "", headers: Any = None,
            preauth_blocked: bool = False, wrong_host: bool = False) -> None:
    """Watches every refused, unauthenticated-probe, crawl, wrong-host, or anomalous request."""
    norm = _norm_ip(ip)
    if not norm:
        return
    try:
        st = _load()
        if not st.get("enabled", True):
            return
        method = (method or "").upper()
        path = path or "/"
        ua = ua or ""
        if authenticated:
            if status == 403 and device_id:
                _device_denied(device_id, norm, path)
            return

        if protected(norm):
            return

        is_app = _is_pixelbro_app(ua)
        sig = _header_signals(ua, headers, listener)
        refused = status in REFUSED or status == 429
        bare_ip = wrong_host or status == 421 or bool(sig.get("bare_ip_host"))
        crawl_path = path.lower().startswith(("/robots.txt", "/sitemap", "/humans.txt", "/ads.txt", "/.well-known"))
        fake_browser = bool(sig.get("fake_browser")) and not is_app and not has_cookie
        is_browser_favicon = (
            path in ("/favicon.ico", "/apple-touch-icon.png", "/apple-touch-icon-precomposed.png")
            and sig.get("sec_fetch_dest") == "image"
            and sig.get("sec_fetch_site") == "same-origin"
            and not fake_browser
        )

        interesting = (
            preauth_blocked
            or refused
            or bare_ip
            or crawl_path
            or fake_browser
            or (listener == "redirect" and path not in ("/", ""))
        )
        if not interesting:
            return

        now = time.time()
        kind = (
            "ip_scan" if bare_ip else
            "rate" if status == 429 else
            "ws_probe" if method == "WS" else
            "crawl" if crawl_path else
            "fake_browser" if fake_browser else
            "preauth" if preauth_blocked else
            "refused"
        )
        # `has_cookie` is True ONLY when verified against an active non-cloned device in SQLite.
        # Attacker-controlled UAs (including spoofed PixelBro-iOS/...) NEVER earn quiet or rule exemptions.
        quiet = (has_cookie and not bare_ip) or is_browser_favicon
        q = _record_event(norm, kind, status, method, path, ua, listener, quiet, sig, preauth_blocked=preauth_blocked)
        intel.note_request(norm, method, path, ua, status, listener, headers)

        recent_5m = [e for e in q if e[0] >= now - 300]
        recent_10m = [e for e in q if e[0] >= now - WINDOW_SEC]
        loud_5m = [e for e in recent_5m if not e[7]]
        loud_10m = [e for e in recent_10m if not e[7]]

        # 1. Unauthorized write to non-auth route without verifying a security code -> instant block
        if preauth_blocked and not has_cookie and method in ("POST", "PUT", "PATCH", "DELETE"):
            block(norm, 24 * 60, f"unauthenticated {method} attempt to protected route ({_clean(path, 60)})",
                  rule="unauth_write", severity="medium", category="recon")
            return

        # 2. Bare-IP / wrong-Host scanning (421 or port 80/443 IP hit)
        ip_scans = [e for e in recent_10m if e[1] == "ip_scan"]
        if len(ip_scans) >= 2 or (bare_ip and path not in ("/", "")):
            block(norm, 24 * 60, "scanning server by bare IP or wrong Host header",
                  rule="ip_scan", severity="low", category="recon")
            return

        # 3. User-Agent rotation from the same unauthenticated IP (classic bot/crawler evasion)
        distinct_uas = {e[5] for e in loud_10m if e[5]}
        if len(distinct_uas) >= 3 and not has_cookie:
            block(norm, 24 * 60, f"rotated through {len(distinct_uas)} different User-Agents in 10 min",
                  rule="ua_rotation", severity="medium", category="crawler")
            return

        # 4. Automated burst cadence (8+ non-quiet unauthenticated hits in 5 seconds)
        burst_5s = [e for e in loud_5m if e[0] >= now - 5.0]
        if len(burst_5s) >= 8:
            block(norm, 6 * 60, f"automated request burst ({len(burst_5s)} unauthenticated hits in 5s)",
                  rule="burst", severity="medium", category="crawler")
            return

        # 5. Repeated rate-limit hits
        if sum(1 for e in recent_5m if e[1] == "rate") >= 3:
            block(norm, 2 * 60, "repeatedly tripped the server rate limit",
                  rule="rate", severity="medium", category="flood")
            return

        # 6. Unauthenticated WebSocket probing
        ws_hits = [e for e in loud_10m if e[1] == "ws_probe"]
        if len(ws_hits) >= 3:
            block(norm, 12 * 60, f"repeated unauthenticated WebSocket probes ({len(ws_hits)} in 10 min)",
                  rule="ws_probe", severity="medium", category="recon")
            return

        # 7. Unverified route probing: trying multiple protected routes without verifying a security code
        preauth_hits = [e for e in loud_5m if len(e) > 10 and e[10]]
        distinct_preauth = {e[4] for e in preauth_hits}
        if len(distinct_preauth) >= 3 or len(preauth_hits) >= 5:
            block(norm, 12 * 60,
                  f"probing {len(distinct_preauth)} protected route(s) without verifying a security code",
                  rule="unauth_probe", severity="medium", category="recon")
            return

        # 8. General refused-request flood fallback
        if sum(1 for e in loud_5m if e[0] >= now - 120) >= 12:
            block(norm, 4 * 60, "flood of refused unauthenticated requests",
                  rule="flood", severity="medium", category="flood")
            return

        # 9. Grey-zone source: compute behavioral risk score and wake the Server LLM immediately if elevated!
        if len(loud_10m) >= 2:
            feats = _behavior_features(norm, loud_10m, now)
            if feats["risk_score"] >= URGENT_RISK_THRESHOLD:
                _wake_urgent_triage()
    except Exception as exc:
        print(f"[sentinel] observe failed: {exc}", flush=True)


def pair_failure(ip: str) -> None:
    """Wrong security code or pairing rate-limit hit. Tighter threshold: 3 warns Host, 5 blocks for 24h."""
    norm = _norm_ip(ip)
    if not norm or not enabled() or protected(norm):
        return
    now = time.time()
    q = _pair_fails.setdefault(norm, deque(maxlen=50))
    q.append(now)
    n = sum(1 for t in q if t >= now - 3600)
    if n >= 5:
        block(norm, 24 * 60, f"brute-forcing security codes ({n} failed attempts in an hour)",
              rule="pairing", severity="high", category="brute_force")
        q.clear()
    elif n == 3:
        _recent("watch", norm, "3 failed security-code attempts in an hour", "medium")
        _notify("medium", f"Security: {norm} failed 3 security-code attempts in the last hour.", push=False)
        _wake_urgent_triage()


def auth_failure(ip: str, kind: str = "key_login") -> None:
    """Tracks repeated failed key-login or unauthorized WebSocket probes."""
    norm = _norm_ip(ip)
    if not norm or not enabled() or protected(norm):
        return
    now = time.time()
    key = f"{kind}:{norm}"
    q = _auth_fails.setdefault(key, deque(maxlen=50))
    q.append(now)
    n = sum(1 for t in q if t >= now - 3600)
    if kind == "key_login" and n >= 5:
        block(norm, 24 * 60, f"repeated failed device key-login probes ({n} in an hour)",
              rule="key_probe", severity="high", category="brute_force")
        q.clear()
    elif kind == "bogus_challenge" and n >= 5:
        block(norm, 24 * 60, f"probing unknown device IDs on auth challenge ({n} in an hour)",
              rule="key_probe", severity="medium", category="brute_force")
        q.clear()
    elif kind == "challenge_flood" and n >= 8:
        block(norm, 12 * 60, f"flooding auth challenge endpoint ({n} in an hour)",
              rule="key_probe", severity="medium", category="brute_force")
        q.clear()
    elif kind == "session_probe" and n >= 6:
        block(norm, 12 * 60, f"polling unauthenticated session-context endpoint ({n} in an hour)",
              rule="recon", severity="medium", category="recon")
        q.clear()
    elif n == 3:
        _recent("watch", norm, f"3 repeated {kind} failures in an hour", "medium")
        _wake_urgent_triage()


def slowloris_timeout(ip: str) -> None:
    """Called by conn_guard.py whenever a peer fails to finish HTTP headers within HEADER_TIMEOUT_SEC."""
    norm = _norm_ip(ip)
    if not norm or not enabled() or protected(norm):
        return
    now = time.time()
    q = _slowloris.setdefault(norm, deque(maxlen=30))
    q.append(now)
    n = sum(1 for t in q if t >= now - 300)
    if n >= 3:
        block(norm, 2 * 60, f"repeated slow/incomplete HTTP headers ({n} timeouts in 5 min)",
              rule="slowloris", severity="medium", category="flood")
        q.clear()


def note(kind: str, ip: str, detail: str, severity: str = "medium") -> None:
    if not enabled():
        return
    _recent(kind, _norm_ip(ip), detail, severity)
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


# ------------------------------------------------------------------ behavioral feature extraction & Server LLM triage
def _subnet_neighbor_counts(norm: str, now: float) -> Tuple[int, int]:
    """Returns (blocked_neighbors_24h, active_watching_neighbors) in the same /24 or /64."""
    cidr = _subnet_of(norm)
    if not cidr:
        return 0, 0
    cutoff = now - SUBNET_WAVE_WINDOW_SEC
    blocked_n = sum(1 for other, ts in (_subnet_blocks_recent.get(cidr) or {}).items()
                    if other != norm and ts >= cutoff)
    # Also include active persisted blocks in the same subnet
    for other, b in _load()["blocks"].items():
        if other != norm and b.get("until", 0) > now and _subnet_of(other) == cidr:
            blocked_n = max(blocked_n, 1)
    active_n = 0
    for other, q in _events.items():
        if other != norm and _subnet_of(other) == cidr:
            if any(e[0] >= now - WINDOW_SEC and not e[7] for e in q):
                active_n += 1
    return blocked_n, active_n


def _behavior_features(norm: str, ev: List[Tuple], now: float) -> Dict[str, Any]:
    """Computes an attacker-string-free behavioral risk vector (0..100) for a grey-zone source."""
    n = len(ev)
    distinct_paths = len({e[4] for e in ev})
    distinct_uas = len({e[5] for e in ev if e[5]})
    preauth_count = sum(1 for e in ev if len(e) > 10 and e[10])
    fake_browser_count = sum(1 for e in ev if len(e) > 8 and e[8])
    bare_ip_count = sum(1 for e in ev if len(e) > 9 and e[9])
    ws_count = sum(1 for e in ev if e[1] == "ws_probe")
    crawl_count = sum(1 for e in ev if e[1] == "crawl")
    rate_count = sum(1 for e in ev if e[1] == "rate")
    listeners = {e[6] for e in ev}
    cross_port = len(listeners) >= 2
    pair_fails = sum(1 for t in (_pair_fails.get(norm) or ()) if t >= now - 3600)
    key_fails = sum(1 for t in (_auth_fails.get(f"key_login:{norm}") or ()) if t >= now - 3600)
    prior_blocks = int(_load()["history"].get(norm, 0))
    sub_blocked, sub_active = _subnet_neighbor_counts(norm, now)
    intel_cat = intel.known_category(norm)

    # Inter-request cadence (detects automated sub-second polling / machine-regular intervals)
    gaps = [ev[i][0] - ev[i - 1][0] for i in range(1, n) if ev[i][0] >= ev[i - 1][0]]
    min_gap = min(gaps) if gaps else 999.0
    avg_gap = (sum(gaps) / len(gaps)) if gaps else 999.0
    machine_cadence = bool(len(gaps) >= 3 and avg_gap < 2.0)

    # Deterministic risk score (0..100)
    score = 0
    signals: List[str] = []
    if preauth_count:
        score += min(35, preauth_count * 12)
        signals.append(f"{preauth_count} blocked pre-auth route hit(s)")
    if distinct_paths >= 2:
        score += min(25, distinct_paths * 8)
        signals.append(f"{distinct_paths} distinct paths")
    if fake_browser_count:
        score += 30
        signals.append("spoofed fake-browser headers")
    if bare_ip_count:
        score += 25
        signals.append("bare-IP / wrong-Host probe")
    if crawl_count:
        score += 25
        signals.append("crawler metadata probe")
    if ws_count:
        score += min(30, ws_count * 15)
        signals.append(f"{ws_count} unauth WebSocket probe(s)")
    if pair_fails:
        score += min(40, pair_fails * 15)
        signals.append(f"{pair_fails} wrong security code(s)")
    if key_fails:
        score += min(40, key_fails * 15)
        signals.append(f"{key_fails} failed key-login(s)")
    if rate_count:
        score += min(25, rate_count * 12)
        signals.append("rate-limit hit")
    if distinct_uas >= 2:
        score += 20
        signals.append(f"UA switching ({distinct_uas} UAs)")
    if cross_port:
        score += 15
        signals.append("cross-port probing (80/443 + app)")
    if machine_cadence or min_gap < 0.35:
        score += 15
        signals.append(f"rapid cadence (min gap {min_gap:.2f}s)")
    if prior_blocks:
        score += min(25, prior_blocks * 15)
        signals.append(f"repeat offender ({prior_blocks} prior block(s))")
    if sub_blocked or sub_active:
        score += min(30, sub_blocked * 12 + sub_active * 8)
        signals.append(f"subnet activity ({sub_blocked} blocked, {sub_active} active in same subnet)")
    if intel_cat == "known internet scanner":
        score += 35
        signals.append("known scanner network")
    elif intel_cat == "hosting or cloud server":
        score += 15
        signals.append("cloud/datacenter IP")

    return {
        "risk_score": min(100, score),
        "signals": signals,
        "distinct_paths": distinct_paths,
        "distinct_uas": distinct_uas,
        "preauth_count": preauth_count,
        "fake_browser_count": fake_browser_count,
        "bare_ip_count": bare_ip_count,
        "ws_count": ws_count,
        "crawl_count": crawl_count,
        "pair_fails": pair_fails,
        "key_fails": key_fails,
        "prior_blocks": prior_blocks,
        "sub_blocked": sub_blocked,
        "sub_active": sub_active,
        "intel_cat": intel_cat,
        "min_gap": min_gap,
        "avg_gap": avg_gap,
        "machine_cadence": machine_cadence,
        "cross_port": cross_port,
        "subnet": _subnet_of(norm),
    }


_SYSTEM = (
    "You are PixelBro's zero-trust security sentinel and intrusion analyst. PixelBro is a strictly private household "
    "AI server gated by a rotating security code; paired household devices and the owner's Mac are never shown to you. "
    "External crawling, indexing, reconnaissance, and unauthenticated probing are strictly forbidden.\n"
    "Each numbered source below is an unknown external address described ONLY by code-computed counts, risk score "
    "(0-100), client fingerprints, and subnet correlation. Choose a verdict for each:\n"
    "- \"block\": ANY external crawler/scraper, fake-browser bot, unauthorized API/static/WebSocket route probing, "
    "bare-IP scanning, UA switching, rapid automated cadence, auth/security-code probing, or datacenter/cloud recon.\n"
    "- \"block_subnet\": ONLY when the source shows a coordinated multi-IP attack wave in its /24 or /64 subnet "
    "(2+ blocked/active neighbors in the same subnet with scanning/crawling behavior).\n"
    "- \"watch\": the PixelBro native app retrying sign-in (possible lapsed session) or a single ambiguous browser hit.\n"
    "- \"ok\": ONLY a normal real browser hitting the home gate once with zero probing or anomalies.\n"
    "Prefer \"block\" over \"watch\" whenever risk_score >= 50 or unauthorized routes/crawling/fake-browser signals appear.\n"
    "Reply with ONLY valid JSON:\n"
    "{\"threat_level\": \"quiet\"|\"elevated\"|\"active_attack\", "
    "\"verdicts\": [{\"n\": 1, \"verdict\": \"block\"|\"block_subnet\"|\"watch\"|\"ok\", "
    "\"category\": \"crawler\"|\"recon\"|\"brute_force\"|\"fake_browser\"|\"campaign\"|\"lapsed_device\"|\"benign\", "
    "\"confidence\": \"high\"|\"medium\"|\"low\", \"severity\": \"high\"|\"medium\"|\"low\", "
    "\"minutes\": 120, \"reason\": \"under 14 words\"}], "
    "\"summary\": \"1-2 concise sentences for the owner summarizing threats and actions taken\"}. "
    "minutes must be 30 to 2880 (longer for repeat offenders, auth probes, crawlers, or campaigns)."
)


def _candidates(now: float) -> List[Tuple[str, List[Tuple], Dict[str, Any]]]:
    out = []
    st = _load()
    for ip, q in list(_events.items()):
        if ip in st["blocks"] or _subnet_of(ip) in st["subnet_blocks"]:
            continue
        ev = [e for e in q if e[0] >= now - WINDOW_SEC and not e[7]]
        if not ev:
            continue
        feats = _behavior_features(ip, ev, now)
        # Qualify if >= 2 suspicious events OR single event with risk >= 25 (e.g. fake browser / bare IP / auth fail)
        if len(ev) < 2 and feats["risk_score"] < 25:
            continue
        seen = _decided.get(ip)
        if seen:
            last_at, last_n, last_risk = seen
            if now - last_at < 900 and len(ev) <= last_n + 1 and feats["risk_score"] <= last_risk + 10:
                continue
        if protected(ip):
            continue
        out.append((ip, ev, feats))
    out.sort(key=lambda x: (-x[2]["risk_score"], -len(x[1])))
    return out[:TRIAGE_MAX]


def _describe(n: int, ip: str, ev: List[Tuple], feats: Dict[str, Any], now: float) -> str:
    """Strictly sanitized numeric/categorical description for the server LLM (never raw attacker text)."""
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
        c = _client_kind(e[5], fake_browser=bool(len(e) > 8 and e[8]))
        clients[c] = clients.get(c, 0) + 1
        lname = "ports 80/443" if e[6] == "redirect" else "app port"
        listeners[lname] = listeners.get(lname, 0) + 1
    parts = [
        f"#{n} [risk={feats['risk_score']}/100]: {len(ev)} unauth/odd reqs over {span} min",
        f"ports: {fmt(listeners)}",
        f"status: {fmt(codes)}",
        f"{feats['distinct_paths']} distinct path(s): {fmt(pages)}",
        f"client: {fmt(clients)}",
    ]
    if feats["preauth_count"]:
        parts.append(f"blocked pre-auth route probes: {feats['preauth_count']}")
    if feats["bare_ip_count"]:
        parts.append(f"bare-IP/wrong-host: {feats['bare_ip_count']}")
    if feats["pair_fails"] or feats["key_fails"]:
        parts.append(f"auth failures: pair={feats['pair_fails']}, key={feats['key_fails']}")
    if feats["distinct_uas"] >= 2:
        parts.append(f"UA rotation: {feats['distinct_uas']} distinct UAs")
    if feats["machine_cadence"] or feats["min_gap"] < 0.5:
        parts.append(f"cadence: min_gap={feats['min_gap']:.2f}s avg={feats['avg_gap']:.2f}s")
    if feats["prior_blocks"]:
        parts.append(f"prior blocks: {feats['prior_blocks']}")
    if feats["sub_blocked"] or feats["sub_active"]:
        parts.append(f"same subnet: {feats['sub_blocked']} blocked + {feats['sub_active']} active neighbors")
    if feats["intel_cat"]:
        parts.append(f"network type: {feats['intel_cat']}")
    return "; ".join(parts)


async def triage(urgent: bool = False) -> int:
    """Asks the server model (Qwen3 4B) to evaluate grey-zone sources & subnet campaigns. Returns blocks applied."""
    from . import server_llm

    now = time.time()
    _last["triage"] = now
    cands = _candidates(now)
    if not cands or not server_llm.available():
        return 0
    lines = [_describe(i + 1, ip, ev, feats, now) for i, (ip, ev, feats) in enumerate(cands)]
    # Add subnet cluster summary if multiple candidates share a /24 or /64
    by_sub: Dict[str, List[int]] = {}
    for i, (_ip, _ev, feats) in enumerate(cands, 1):
        sub = feats.get("subnet") or ""
        if sub:
            by_sub.setdefault(sub, []).append(i)
    clusters = [f"Cluster ({len(nums)} sources in same subnet: #{', #'.join(str(x) for x in nums)})"
                for nums in by_sub.values() if len(nums) >= 2]
    prompt = f"Unknown external sources in the last {WINDOW_SEC // 60} minutes:\n" + "\n".join(lines)
    if clusters:
        prompt += "\nSubnet correlations:\n" + "\n".join(clusters)

    prio = server_llm.HIGH if urgent else server_llm.NORMAL
    try:
        res = await asyncio.wait_for(
            server_llm.ask(_SYSTEM, prompt, max_tokens=550, priority=prio, temperature=0.15, label="security sentinel"),
            timeout=600,
        )
    except Exception as exc:
        print(f"[sentinel] model check failed: {str(exc)[:160]}", flush=True)
        return 0
    if not isinstance(res, dict):
        return 0

    done = 0
    st = _load()
    t_level = str(res.get("threat_level") or "").lower()
    if t_level in ("quiet", "elevated", "active_attack"):
        st["threat_level"] = t_level
        _dirty["v"] = True

    for v in (res.get("verdicts") or [])[:TRIAGE_MAX]:
        if not isinstance(v, dict):
            continue
        try:
            n = int(v.get("n"))
        except (TypeError, ValueError):
            continue
        if not 1 <= n <= len(cands):
            continue
        ip, ev, feats = cands[n - 1]
        _decided[ip] = (now, len(ev), feats["risk_score"])
        verdict = str(v.get("verdict") or "").lower()
        category = _clean(v.get("category") or "recon", 32).lower()
        confidence = str(v.get("confidence") or "medium").lower()
        if confidence not in ("high", "medium", "low"):
            confidence = "medium"
        sev = str(v.get("severity") or "low").lower()
        if sev not in ("high", "medium", "low"):
            sev = "low"
        reason = _clean(v.get("reason") or "suspicious probing activity", 140)
        try:
            minutes = max(30, min(int(v.get("minutes") or 120), 2880))
        except (TypeError, ValueError):
            minutes = 120

        if verdict in ("block", "block_subnet"):
            while _model_blocks and _model_blocks[0] < now - 3600:
                _model_blocks.popleft()
            if len(_model_blocks) >= MODEL_BLOCKS_PER_HOUR:
                _recent("watch", ip, f"Model wanted to block ({reason}) but its hourly limit was reached", "medium")
                continue
            if block(ip, minutes, reason, by="model", rule="model", severity=sev, category=category, confidence=confidence):
                _model_blocks.append(now)
                done += 1
            if verdict == "block_subnet" and (feats["sub_blocked"] + feats["sub_active"]) >= 1:
                cidr = feats.get("subnet") or ""
                if cidr:
                    block_subnet(cidr, max(120, minutes), f"coordinated subnet activity: {reason}",
                                 by="model", rule="model_subnet", severity="high", category="campaign")
        elif verdict == "watch":
            _recent("watch", ip, f"Watching [{category}, risk {feats['risk_score']}]: {reason}", "low")

    summary = _clean(res.get("summary"), 450)
    if summary:
        st["report"] = {
            "at": now, "text": summary, "sources": len(cands), "blocked": done,
            "threat_level": st.get("threat_level", "quiet"),
        }
        _dirty["v"] = True
    return done


# ------------------------------------------------------------------ the server itself
def os_status() -> Dict[str, Any]:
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
    st = _load()
    since = now - 86400
    blocks = [r for r in st["recent"] if r.get("kind") == "block" and r.get("at", 0) >= since]
    osx = os_status()
    lines = []
    if blocks:
        lines.append(f"Blocked {len(blocks)} address/subnet threat{'s' if len(blocks) != 1 else ''} in the last day.")
    if osx.get("reboot_required") and now - (osx.get("reboot_since") or now) > 3 * 86400:
        lines.append("The server has been waiting more than 3 days for a reboot after a system update.")
    if osx.get("security_updates"):
        lines.append(f"{osx['security_updates']} security update(s) are waiting on the server.")
    if not lines:
        return
    _notify("low", "Security digest: " + " ".join(lines), push=True)
    _recent("digest", "", " ".join(lines), "low")


async def loop() -> None:
    global _urgent_event
    _urgent_event = asyncio.Event()
    await asyncio.sleep(25)
    while True:
        urgent = False
        try:
            now = time.time()
            st = _load()
            for ip in [ip for ip, b in list(st["blocks"].items()) if b.get("until", 0) <= now]:
                st["blocks"].pop(ip, None)
                _dirty["v"] = True
            for cidr in [c for c, b in list(st["subnet_blocks"].items()) if b.get("until", 0) <= now]:
                st["subnet_blocks"].pop(cidr, None)
                _dirty["v"] = True
            for d in (_pair_fails, _auth_fails, _slowloris, _device_denials):
                for k in [k for k, q in list(d.items()) if not q or q[-1] < now - 3600]:
                    d.pop(k, None)
            if st.get("enabled", True):
                if _urgent_event.is_set() and now - _last["triage"] >= URGENT_TRIAGE_MIN_GAP_SEC:
                    _urgent_event.clear()
                    urgent = True
                    await triage(urgent=True)
                elif now - _last["triage"] >= TRIAGE_EVERY_SEC:
                    _urgent_event.clear()
                    await triage(urgent=False)
                if not _last.get("intel_backfill"):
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
        try:
            await asyncio.wait_for(_urgent_event.wait(), timeout=15.0)
        except asyncio.TimeoutError:
            pass
        if urgent:
            await asyncio.sleep(2)


def start_background() -> None:
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(loop())


# ------------------------------------------------------------------ for the Host's panel
def status() -> Dict[str, Any]:
    st = _load()
    now = time.time()
    blocks = sorted(
        ({"ip": ip, **b, "left_min": max(0, round((b.get("until", 0) - now) / 60)), "intel": intel.summary(ip)}
         for ip, b in st["blocks"].items() if b.get("until", 0) > now),
        key=lambda b: -b.get("at", 0),
    )
    subnet_blocks = sorted(
        ({"cidr": cidr, **b, "left_min": max(0, round((b.get("until", 0) - now) / 60))}
         for cidr, b in st["subnet_blocks"].items() if b.get("until", 0) > now),
        key=lambda b: -b.get("at", 0),
    )
    watching = []
    for ip, q in _events.items():
        ev = [e for e in q if e[0] >= now - WINDOW_SEC and not e[7]]
        if ev and ip not in st["blocks"] and _subnet_of(ip) not in st["subnet_blocks"]:
            feats = _behavior_features(ip, ev, now)
            watching.append({
                "ip": ip, "events": len(ev), "last": round(ev[-1][0]), "sample": ev[-1][4][:80],
                "risk_score": feats["risk_score"], "signals": feats["signals"][:4],
            })
    watching.sort(key=lambda w: (-w["risk_score"], -w["events"]))
    _refresh_household()
    return {
        "enabled": st.get("enabled", True),
        "threat_level": st.get("threat_level") or "quiet",
        "blocks": blocks,
        "subnet_blocks": subnet_blocks,
        "watching": watching[:20],
        "recent": list(reversed(st["recent"][-40:])),
        "report": st.get("report") or {},
        "allow": st.get("allow") or [],
        "stats": st.get("stats") or {},
        "household_addresses": len(_household["ips"]) + len(_household["nets"]),
        "last_check": _last["triage"],
        "os": os_status(),
    }


def update(body: Dict[str, Any]) -> Dict[str, Any]:
    """The Host's changes: on/off, unblock IP/subnet, block IP/subnet by hand, allow list."""
    st = _load()
    if "enabled" in body and body["enabled"] is not None:
        st["enabled"] = bool(body["enabled"])
    if body.get("unblock"):
        unblock(str(body["unblock"]).strip())
    if body.get("block_ip"):
        target = str(body["block_ip"]).strip()
        minutes = max(5, min(int(body.get("minutes") or 1440), 7 * 1440))
        reason = _clean(body.get("reason") or "blocked by the Host", 120)
        if "/" in target:
            try:
                net = ipaddress.ip_network(target, strict=False)
            except ValueError:
                raise ValueError("That isn't an IP address or CIDR range.")
            if _subnet_contains_protected(str(net)):
                raise ValueError("That range includes a protected address (household, private, Tailscale or allow-listed).")
            if not block_subnet(str(net), minutes, reason, by="host", rule="host", severity="low"):
                raise ValueError("Use a /24 (IPv4) or /64 (IPv6) range or smaller.")
        else:
            try:
                ipaddress.ip_address(target)
            except ValueError:
                raise ValueError("That isn't an IP address.")
            if protected(target):
                raise ValueError("That address is protected (household, private, Tailscale or allow-listed).")
            block(target, minutes, reason, by="host", rule="host", severity="low")
    for key, add in (("allow_add", True), ("allow_remove", False)):
        val = str(body.get(key) or "").strip()
        if not val:
            continue
        try:
            net_obj = ipaddress.ip_network(val, strict=False)
            net = str(net_obj)
        except ValueError:
            raise ValueError("Use an IP address or a range like 203.0.113.0/24.")
        allow = [a for a in st["allow"] if a != net]
        if add:
            allow.append(net)
            for ip in [ip for ip in list(st["blocks"]) if ipaddress.ip_address(ip) in net_obj]:
                st["blocks"].pop(ip, None)
            for cidr in [c for c in list(st["subnet_blocks"]) if ipaddress.ip_network(c, strict=False).overlaps(net_obj)]:
                st["subnet_blocks"].pop(cidr, None)
        st["allow"] = allow[-100:]
    _dirty["v"] = True
    _save(force=True)
    return status()
