"""
What the security sentinel knows about each address it blocked (2026-11-28).

For every blocked address it keeps a short file:
  - the evidence: the requests that got it blocked (method, path, answer, listener, user agent),
  - how it talks: the host name it asked for (this server's name, or the bare IP like a mass scanner), language,
    Accept header, the order of its headers (a rough fingerprint: tools send few, browsers many), client type,
  - totals: first and last seen, requests, distinct pages, ports,
  - what it kept trying while blocked (count and the last few requests),
  - who it is, looked up in the background (at most a few per minute, cached): reverse DNS (checked forwards), the
    network (ASN, its name, prefix, country) from Team Cymru's public DNS service, and the registry record (RDAP:
    owner, network range, abuse contact) from rdap.org,
  - what that adds up to: a known research scanner (Shodan, Censys…), a hosting/cloud machine, or an ISP line, and
    how many other blocked addresses share its network.

Only blocked addresses are looked up, and household, private and Tailscale addresses are never blocked, so nothing
about the household leaves the server. Everything the requester wrote (paths, user agents, headers) is stored cut
short, shown as text and never given to the server model.

State: settings key "sentinel_intel" {ip: {...}}, newest 600 kept.
"""
import asyncio
import ipaddress
import json
import re
import socket
import time
from typing import Any, Dict, List, Optional

import httpx

from .database import get_conn

STATE_KEY = "sentinel_intel"
MAX_FILES = 600
LOOKUPS_PER_RUN = 3
RELOOKUP_DAYS = 7

_files: Dict[str, Dict[str, Any]] = {}
_loaded = {"v": False}
_dirty = {"v": False}
_profiles: Dict[str, Dict[str, Any]] = {}   # ip -> what it has sent so far (suspicious requests only), in memory
_rdap_cache: Dict[str, Dict[str, Any]] = {}  # network -> registry record

_SCANNER_RE = re.compile(
    r"shodan|censys|shadowserver|binaryedge|internet-?measurement|stretchoid|onyphe|criminalip|leakix|netcraft|"
    r"xpanse|paloalto|rapid7|sonar|recyber|bitsight|security\s?trails|ipip\.net|alphastrike|natlas|projectdiscovery|"
    r"scan(?:ner|ning)?[.-]|research|probe|zoomeye|fofa|quadmetrics|hadrian|cortex|driftnet|modat|"
    r"ahrefs|semrush|mj12|majestic|dotbot|petalbot|bytedance|commoncrawl|archive\.org|openai|anthropic|perplexity|"
    r"googlebot|bingbot|yandex|baidu|sogou|seznam|dataforseo", re.I)
_HOSTING_RE = re.compile(
    r"amazon|aws|google|microsoft|azure|digitalocean|digital ocean|\bovh|hetzner|linode|akamai|vultr|choopa|contabo|"
    r"alibaba|aliyun|tencent|huawei|oracle|scaleway|online s\.a\.s|m247|leaseweb|hostinger|ionos|1&1|colocrossing|"
    r"frantech|buyvm|cloudflare|datacamp|g-?core|hostwinds|kamatera|upcloud|ucloud|baidu|psychz|quadranet|"
    r"servers\.com|hosting|datacenter|data center|cloud|vps|dedicated|colo", re.I)
_TOOL_HINT_RE = re.compile(
    r"curl|wget|python|go-http|java/|okhttp|libwww|zgrab|masscan|nmap|nuclei|httpx|scrapy|"
    r"headlesschrome|playwright|puppeteer|selenium|phantomjs|node-fetch|undici|axios|aiohttp|powershell", re.I)


def _clean(text: Any, limit: int) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or ""))[:limit]


# ---------------------------------------------------------------- state
def _load() -> Dict[str, Dict[str, Any]]:
    if not _loaded["v"]:
        _loaded["v"] = True
        try:
            conn = get_conn()
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (STATE_KEY,)).fetchone()
            conn.close()
            _files.update(json.loads(row["value"]) if row else {})
        except Exception:
            pass
    return _files


def save(force: bool = False) -> None:
    if not (_dirty["v"] or force):
        return
    files = _load()
    if len(files) > MAX_FILES:
        for ip in sorted(files, key=lambda k: files[k].get("last_blocked", 0))[:len(files) - MAX_FILES]:
            files.pop(ip, None)
    conn = get_conn()
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (STATE_KEY, json.dumps(files)))
    conn.commit()
    conn.close()
    _dirty["v"] = False


# ---------------------------------------------------------------- watching (cheap: called only for suspicious requests)
def note_request(ip: str, method: str, path: str, ua: str, status: int, listener: str, headers: Any = None) -> None:
    now = time.time()
    p = _profiles.get(ip)
    if p is None:
        if len(_profiles) > 4000:
            for k in sorted(_profiles, key=lambda k: _profiles[k]["last"])[:1500]:
                _profiles.pop(k, None)
        p = _profiles[ip] = {"first": now, "last": now, "count": 0, "paths": {}, "uas": [], "methods": {}, "codes": {},
                             "listeners": {}, "hosts": [], "langs": [], "accepts": [], "header_order": "", "referers": [],
                             "sec_fetch": False}
    p["last"] = now
    p["count"] += 1
    path = _clean(path, 120)
    if path in p["paths"] or len(p["paths"]) < 40:
        p["paths"][path] = p["paths"].get(path, 0) + 1
    for key, val in (("methods", _clean(method, 12)), ("codes", str(status)), ("listeners", listener)):
        p[key][val] = p[key].get(val, 0) + 1
    _keep(p["uas"], _clean(ua, 200), 5)
    if headers is not None:
        try:
            names = [str(k).lower() for k in headers.keys()]
            get = lambda k: headers.get(k) or ""  # noqa: E731
            _keep(p["hosts"], _clean(get("host"), 80), 5)
            _keep(p["langs"], _clean(get("accept-language"), 60), 3)
            _keep(p["accepts"], _clean(get("accept"), 80), 3)
            _keep(p["referers"], _clean(get("referer"), 120), 3)
            if any(n.startswith("sec-fetch-") for n in names):
                p["sec_fetch"] = True
            if names and not p["header_order"]:
                p["header_order"] = _clean(", ".join(names[:16]), 300)
        except Exception:
            pass


def _keep(lst: List[str], val: str, limit: int) -> None:
    if val and val not in lst and len(lst) < limit:
        lst.append(val)


def on_block(ip: str, events: List[tuple], reason: str, by: str, rule: str, minutes: float) -> None:
    """A new block: file the evidence and what the address has sent so far; the lookups follow in the background."""
    files = _load()
    now = time.time()
    f = files.get(ip) or {"ip": ip, "first_seen": now, "blocks": [], "after": {"count": 0, "last": []}, "lookup": {}}
    prof = _profiles.get(ip) or {}
    f["first_seen"] = min(f.get("first_seen") or now, prof.get("first") or now)
    f["last_blocked"] = now
    f["blocks"] = (f.get("blocks") or [])[-9:] + [{"at": now, "reason": _clean(reason, 200), "by": by, "rule": rule,
                                                   "minutes": round(minutes)}]
    evidence = [{"at": round(e[0]), "kind": e[1], "status": e[2], "method": _clean(e[3], 12), "path": _clean(e[4], 160),
                 "ua": _clean(e[5], 160), "listener": e[6]} for e in list(events or [])[-12:]]
    if evidence:
        f["evidence"] = evidence
    if prof:
        f["seen"] = {"requests": prof.get("count", 0), "first": round(prof.get("first", now)), "last": round(prof.get("last", now)),
                     "pages": len(prof.get("paths") or {}),
                     "top_pages": sorted((prof.get("paths") or {}).items(), key=lambda kv: -kv[1])[:10],
                     "methods": prof.get("methods"), "answers": prof.get("codes"), "listeners": prof.get("listeners"),
                     "user_agents": prof.get("uas"), "hosts": prof.get("hosts"), "languages": prof.get("langs"),
                     "accept": prof.get("accepts"), "referers": prof.get("referers"),
                     "header_order": prof.get("header_order")}
    f["client"] = _client_summary(f)
    files[ip] = f
    _dirty["v"] = True


def note_blocked_hit(ip: str, method: str, path: str, ua: str) -> None:
    """A request from an address that is already blocked (it got a bare 403)."""
    f = _load().get(ip)
    if not f:
        return
    a = f.setdefault("after", {"count": 0, "last": []})
    a["count"] = int(a.get("count") or 0) + 1
    a["last_at"] = round(time.time())
    if a["count"] <= 3 or a["count"] % 10 == 0 or len(a["last"]) < 8:
        a["last"] = (a.get("last") or [])[-7:] + [{"at": round(time.time()), "method": _clean(method, 12),
                                                    "path": _clean(path, 120), "ua": _clean(ua, 100)}]
    if a["count"] % 25 == 1:
        _dirty["v"] = True


def _client_summary(f: Dict[str, Any]) -> Dict[str, Any]:
    seen = f.get("seen") or {}
    uas = seen.get("user_agents") or [e.get("ua") for e in f.get("evidence") or [] if e.get("ua")]
    hosts = seen.get("hosts") or []
    order = seen.get("header_order") or ""
    n_headers = len([x for x in order.split(",") if x.strip()]) if order else 0
    kinds = []
    for ua in uas[:5]:
        u = ua or ""
        if not u.strip():
            kinds.append("no user agent")
        elif _TOOL_HINT_RE.search(u):
            kinds.append("script or scanning tool")
        elif u.startswith("Mozilla/5.0") and re.search(r"Safari|Chrome|Firefox|Edg/", u):
            kinds.append("claims to be a web browser")
        elif re.search(r"bot|crawl|spider", u, re.I):
            kinds.append("crawler or bot")
        else:
            kinds.append("other client")
    os_hint = ""
    for ua in uas:
        m = re.search(r"Windows NT [\d.]+|Mac OS X [\d_]+|Android [\d.]+|iPhone OS [\d_]+|Linux x86_64|Linux", ua or "")
        if m:
            os_hint = m.group(0).replace("_", ".")
            break
    by_ip = any(re.fullmatch(r"[\d.]+(?::\d+)?|\[[0-9a-f:]+\](?::\d+)?", h or "", re.I) for h in hosts)
    looks_fake_browser = (
        "claims to be a web browser" in kinds
        and ((0 < n_headers <= 5) or (not seen.get("languages") and not seen.get("sec_fetch")))
    )
    return {"kinds": sorted(set(kinds)), "os": os_hint, "asked_by_ip": by_ip, "headers": n_headers,
            "fake_browser": looks_fake_browser}


def known_category(ip: str) -> str:
    """Fast read-only lookup of a previously enriched IP's network category (used by sentinel's behavioral risk model)."""
    f = _load().get(ip)
    return str((f or {}).get("category") or "")


# ---------------------------------------------------------------- who is it (background)
async def _ptr(ip: str) -> Dict[str, Any]:
    loop = asyncio.get_running_loop()
    try:
        name, _ = await asyncio.wait_for(loop.getnameinfo((ip, 0), socket.NI_NAMEREQD), 4)
    except Exception:
        return {}
    confirmed = False
    try:
        infos = await asyncio.wait_for(loop.getaddrinfo(name, None), 4)
        confirmed = any(i[4][0] == ip for i in infos)
    except Exception:
        pass
    return {"ptr": _clean(name, 120), "ptr_confirmed": confirmed}


async def _dig_txt(name: str) -> str:
    try:
        proc = await asyncio.create_subprocess_exec("dig", "+short", "+time=3", "+tries=1", "TXT", name,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), 8)
        return out.decode("utf-8", "replace").strip().splitlines()[0].strip('"') if out.strip() else ""
    except Exception:
        return ""


async def _asn(ip: str) -> Dict[str, Any]:
    a = ipaddress.ip_address(ip)
    if a.version == 4:
        q = ".".join(reversed(ip.split("."))) + ".origin.asn.cymru.com"
    else:
        q = ".".join(reversed(a.exploded.replace(":", ""))) + ".origin6.asn.cymru.com"
    line = await _dig_txt(q)
    parts = [p.strip() for p in line.split("|")]
    if len(parts) < 3 or not parts[0]:
        return {}
    asn = parts[0].split()[0]
    out = {"asn": asn, "prefix": parts[1], "country": parts[2], "registry": parts[3] if len(parts) > 3 else ""}
    name = await _dig_txt(f"AS{asn}.asn.cymru.com")
    np = [p.strip() for p in name.split("|")]
    if len(np) >= 5:
        out["as_name"] = _clean(np[4], 120)
    return out


def _vcard(entity: Dict[str, Any], field: str) -> str:
    for item in (entity.get("vcardArray") or [None, []])[1] or []:
        if isinstance(item, list) and len(item) >= 4 and item[0] == field:
            return str(item[3])
    return ""


async def _rdap(ip: str, prefix: str) -> Dict[str, Any]:
    if prefix and prefix in _rdap_cache:
        return _rdap_cache[prefix]
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True, headers={"Accept": "application/rdap+json"}) as c:
            r = await c.get(f"https://rdap.org/ip/{ip}")
        if r.status_code != 200:
            return {}
        d = r.json()
    except Exception:
        return {}
    out: Dict[str, Any] = {"net_name": _clean(d.get("name"), 80), "net_handle": _clean(d.get("handle"), 60),
                           "net_country": _clean(d.get("country"), 4),
                           "net_range": _clean(f"{d.get('startAddress', '')} - {d.get('endAddress', '')}", 90)}
    owner, abuse = "", ""

    def walk(ents: List[Dict[str, Any]]) -> None:
        nonlocal owner, abuse
        for e in ents or []:
            roles = e.get("roles") or []
            if "abuse" in roles and not abuse:
                abuse = _vcard(e, "email")
            if ("registrant" in roles or "administrative" in roles) and not owner:
                owner = _vcard(e, "fn")
            walk(e.get("entities") or [])

    walk(d.get("entities") or [])
    out["owner"] = _clean(owner, 120)
    out["abuse"] = _clean(abuse, 120)
    if prefix:
        if len(_rdap_cache) > 500:
            _rdap_cache.clear()
        _rdap_cache[prefix] = out
    return out


def _category(f: Dict[str, Any]) -> str:
    lk = f.get("lookup") or {}
    text = " ".join(str(lk.get(k) or "") for k in ("ptr", "as_name", "owner", "net_name"))
    uas = " ".join((f.get("seen") or {}).get("user_agents") or [e.get("ua", "") for e in f.get("evidence") or []])
    if _SCANNER_RE.search(text) or re.search(r"censys|shodan|internet-measurement|expanse|leakix|binaryedge|zoomeye", uas, re.I):
        return "known internet scanner"
    if _HOSTING_RE.search(text):
        return "hosting or cloud server"
    if lk.get("asn"):
        return "ISP or other network"
    return ""


async def enrich(ip: str) -> None:
    f = _load().get(ip)
    if not f:
        return
    lk: Dict[str, Any] = {"at": round(time.time())}
    lk.update(await _ptr(ip))
    lk.update(await _asn(ip))
    lk.update(await _rdap(ip, lk.get("prefix", "")))
    f["lookup"] = lk
    f["category"] = _category(f)
    _dirty["v"] = True


async def enrich_pending() -> int:
    """Looks up a few blocked addresses that haven't been (or not for a week). Called from the sentinel's loop."""
    files = _load()
    now = time.time()
    todo = [ip for ip, f in files.items()
            if now - ((f.get("lookup") or {}).get("at") or 0) > RELOOKUP_DAYS * 86400 and now - (f.get("last_blocked") or 0) < 30 * 86400]
    todo.sort(key=lambda ip: -(files[ip].get("last_blocked") or 0))
    done = 0
    for ip in todo[:LOOKUPS_PER_RUN]:
        try:
            await asyncio.wait_for(enrich(ip), 30)
            done += 1
        except Exception as exc:
            files[ip]["lookup"] = {"at": round(now), "error": _clean(exc, 80)}
            _dirty["v"] = True
    return done


# ---------------------------------------------------------------- for the panel
def _group(ip: str, f: Dict[str, Any]) -> Dict[str, int]:
    files = _load()
    asn = (f.get("lookup") or {}).get("asn")
    try:
        net = ipaddress.ip_network(f"{ip}/24" if ":" not in ip else f"{ip}/64", strict=False)
    except ValueError:
        net = None
    same_asn = same_net = 0
    for other, g in files.items():
        if other == ip:
            continue
        if asn and (g.get("lookup") or {}).get("asn") == asn:
            same_asn += 1
        try:
            if net and ipaddress.ip_address(other) in net:
                same_net += 1
        except ValueError:
            pass
    return {"same_network": same_asn, "same_range": same_net}


def summary(ip: str) -> Dict[str, Any]:
    """The few facts shown on a block's row."""
    f = _load().get(ip)
    if not f:
        return {}
    lk = f.get("lookup") or {}
    return {"category": f.get("category") or "", "country": lk.get("country") or lk.get("net_country") or "",
            "network": lk.get("as_name") or lk.get("owner") or lk.get("net_name") or "", "asn": lk.get("asn") or "",
            "ptr": lk.get("ptr") or "", "times_blocked": len(f.get("blocks") or []),
            "tried_while_blocked": (f.get("after") or {}).get("count", 0), "looked_up": bool(lk.get("at") and not lk.get("error")),
            "client": (f.get("client") or {}).get("kinds") or []}


def detail(ip: str) -> Optional[Dict[str, Any]]:
    f = _load().get(ip)
    if not f:
        return None
    return {**f, "group": _group(ip, f), "summary": summary(ip)}


async def lookup_now(ip: str) -> Optional[Dict[str, Any]]:
    """The Host asked to look this address up again."""
    if ip not in _load():
        return None
    await asyncio.wait_for(enrich(ip), 40)
    save(force=True)
    return detail(ip)
