"""
PixelBro's web reader, used by the Elevation Protocol when PixelBro studies on its own.

It behaves as an honest, identifiable bot:
- It sends its own user agent (USER_AGENT), never a browser's, so site owners can see who is visiting and allow or
  block it in robots.txt.
- It reads every site's robots.txt (RFC 9309: groups, Allow/Disallow, `*` and `$` wildcards, longest match wins) and
  skips whatever is closed to PixelBro. A path a site closes to AI crawlers (GPTBot, ClaudeBot, CCBot,
  Google-Extended, ...) counts as closed to PixelBro too, as does a page marked `noai`.
- It never tries to get past a bot check: a challenge page, 401/403 or 429 just means "skip this site".
- It waits between requests to the same site (MIN_HOST_GAP_SEC, or the site's Crawl-delay), caps the size of what it
  downloads and follows at most five redirects.
- It only connects to public internet addresses. This Mac, the home network, the router and every other private or
  reserved range are refused, and every redirect is checked again, so a web page can't point it at the LAN.
- It sends no stored credentials (`trust_env=False`: no .netrc, no proxy settings from the environment).

Official APIs (Wikipedia, Hacker News search, Marginalia search) are called under their own API terms; robots.txt
governs crawling web pages, which is what `fetch_page` does.
"""

import asyncio
import hashlib
import ipaddress
import json
import re
import socket
import subprocess
import tempfile
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

import httpx

PRODUCT_TOKEN = "PixelBro"  # the name robots.txt rules address
USER_AGENT = "PixelBro/1.0 (personal AI research assistant; reads public pages for its owner; honors robots.txt)"
# Crawlers that collect pages for AI. A site that shuts these out has said it doesn't want AI reading it.
AI_CRAWLER_TOKENS = (
    "GPTBot", "ClaudeBot", "anthropic-ai", "CCBot", "Google-Extended", "Applebot-Extended", "PerplexityBot",
    "cohere-ai", "meta-externalagent",
)
MIN_HOST_GAP_SEC = 3.0
API_HOST_GAP_SEC = 1.0
MAX_CRAWL_DELAY_SEC = 20.0
MAX_PAGE_BYTES = 3_000_000
MAX_PDF_BYTES = 15_000_000
ROBOTS_MAX_BYTES = 512_000
ROBOTS_TTL_SEC = 24 * 3600
TEXT_MAX_CHARS = 120_000

_BLOCKED_HOST_SUFFIXES = (
    ".local", ".localhost", ".lan", ".home", ".internal", ".intranet", ".corp", ".home.arpa", ".duckdns.org",
)


class FetchError(Exception):
    """A page PixelBro didn't (or couldn't) read. `status` is one of: blocked (private address, bot check, 401/403),
    closed (robots.txt turns all bots away), robots (robots.txt closes this page), optout (closed to AI crawlers),
    gone (the site no longer exists), http, too_large, unsupported, network."""

    def __init__(self, status: str, detail: str, transient: bool = False):
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.transient = transient  # worth trying again in a later session (timeouts, server errors)


@dataclass
class Page:
    url: str
    final_url: str
    title: str = ""
    text: str = ""
    description: str = ""
    published: str = ""
    canonical: str = ""
    lang: str = ""
    kind: str = "html"  # html | pdf | text


# ---------------------------------------------------------------- identity & addresses

_CONTACT_RE = re.compile(r"^[A-Za-z0-9@.+:/_~\-]{3,100}$")


def user_agent(contact: str = "") -> str:
    """The user agent, with the owner's optional contact (an email or URL some sites ask bots to include)."""
    c = (contact or "").strip()
    if c and _CONTACT_RE.fullmatch(c):
        return USER_AGENT[:-1] + f"; +{c})"
    return USER_AGENT


def new_client(contact: str = "") -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={
            "User-Agent": user_agent(contact),
            "Accept-Language": "en;q=1.0, *;q=0.3",
        },
        timeout=httpx.Timeout(25.0, connect=10.0),
        follow_redirects=False,  # every hop is checked by hand (public address, robots.txt)
        trust_env=False,
    )


_TRACKING_RE = re.compile(
    r"^(utm_[a-z0-9_]+|fbclid|gclid|dclid|gbraid|wbraid|msclkid|yclid|mc_cid|mc_eid|_hsenc|_hsmi|mkt_tok|igshid|"
    r"ref_src|ref_url|spm|cmpid|sr_share|s_cid|ncid|ocid|guccounter|guce_referrer|guce_referrer_sig)$",
    re.IGNORECASE,
)


def normalize_url(url: str) -> str:
    """One spelling per page, for "has PixelBro read this before?": https, no www., no #fragment, no tracking
    parameters, sorted query, no trailing slash, mobile Wikipedia folded into desktop. '' if it isn't web."""
    try:
        parts = urlsplit((url or "").strip())
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return ""
    host = parts.hostname.lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    host = re.sub(r"^([a-z\-]+)\.m\.(wikipedia|wiktionary|wikibooks|wikivoyage|wikinews)\.org$", r"\1.\2.org", host)
    netloc = host if port in (None, 80, 443) else f"{host}:{port}"
    path = quote(unquote(parts.path or "/"), safe="/-._~!$&'()*+,;=:@")
    if host in ("doi.org", "dx.doi.org"):  # DOIs are case-insensitive
        netloc, path = "doi.org", path.lower()
    path = re.sub(r"/{2,}", "/", path)
    if len(path) > 1:
        path = path.rstrip("/")
    query = urlencode(sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING_RE.match(k)))
    return urlunsplit(("https", netloc, path, query, ""))


def domain_of(url: str) -> str:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _ip_ok(ip: Any) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return bool(ip.is_global) and not ip.is_multicast


_NOT_PUBLIC = "That address isn't on the public internet, so PixelBro won't connect to it."


async def host_problem(host: str) -> Optional[FetchError]:
    """None if every address the name resolves to is on the public internet; otherwise why not."""
    h = (host or "").lower().strip("[]").rstrip(".")
    if not h:
        return FetchError("blocked", "That isn't a valid web address.")
    try:
        return None if _ip_ok(ipaddress.ip_address(h)) else FetchError("blocked", _NOT_PUBLIC)
    except ValueError:
        pass
    if h == "localhost" or "." not in h or h.endswith(_BLOCKED_HOST_SUFFIXES):
        return FetchError("blocked", _NOT_PUBLIC)
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(h, None, type=socket.SOCK_STREAM)
    except OSError:
        return FetchError("gone", "The site's name doesn't resolve (it may no longer exist).")
    addrs = {info[4][0].split("%")[0] for info in infos}
    try:
        ok = bool(addrs) and all(_ip_ok(ipaddress.ip_address(a)) for a in addrs)
    except ValueError:
        ok = False
    return None if ok else FetchError("blocked", _NOT_PUBLIC)


# ---------------------------------------------------------------- robots.txt (RFC 9309)

def parse_robots(text: str) -> List[Tuple[List[str], List[Tuple[bool, str]], Optional[float]]]:
    """[(user agents, [(allow?, pattern)], crawl delay)] for each group in a robots.txt file."""
    groups: List[Tuple[List[str], List[Tuple[bool, str]], Optional[float]]] = []
    agents: List[str] = []
    rules: List[Tuple[bool, str]] = []
    delay: Optional[float] = None
    last_was_agent = False
    for raw in (text or "").splitlines()[:5000]:
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        key, val = key.strip().lower(), val.strip()
        if key == "user-agent":
            if not last_was_agent and agents:
                groups.append((agents, rules, delay))
                agents, rules, delay = [], [], None
            agents.append(val.lower())
            last_was_agent = True
        elif key in ("allow", "disallow"):
            last_was_agent = False
            if agents and val:  # an empty Disallow allows everything, so it adds no rule
                rules.append((key == "allow", val))
        elif key == "crawl-delay":
            last_was_agent = False
            try:
                delay = float(val)
            except ValueError:
                pass
    if agents:
        groups.append((agents, rules, delay))
    return groups


def _rules_for(groups: List[Any], token: str) -> Tuple[List[Tuple[bool, str]], Optional[float], bool]:
    """(rules, crawl delay, whether a group names this crawler) for one product token; falls back to `*`."""
    t = token.lower()
    specific = [g for g in groups if any(a == t or a.split("/")[0] == t for a in g[0])]
    chosen = specific or [g for g in groups if "*" in g[0]]
    rules = [r for g in chosen for r in g[1]]
    delays = [g[2] for g in chosen if g[2] is not None]
    return rules, (max(delays) if delays else None), bool(specific)


def _pct_norm(s: str) -> str:
    return quote(unquote(s), safe="/?=&:@!,;+~-._*$'()%")


def _rule_regex(pattern: str) -> "re.Pattern[str]":
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    return re.compile("".join(".*" if ch == "*" else re.escape(ch) for ch in body) + ("$" if anchored else ""))


def robots_allows(rules: List[Tuple[bool, str]], path: str) -> bool:
    """The longest matching rule wins; on a tie Allow wins; no match means allowed."""
    target = _pct_norm(path or "/")
    best_len, best_allow = -1, True
    for allow, pattern in rules:
        pat = _pct_norm(pattern)
        if _rule_regex(pat).match(target):
            if len(pat) > best_len or (len(pat) == best_len and allow):
                best_len, best_allow = len(pat), allow
    return best_allow


_robots_cache: Dict[str, Tuple[float, str, List[Any]]] = {}
_host_next: Dict[str, float] = {}


async def _pace(host: str, gap: float) -> None:
    wait = _host_next.get(host, 0.0) - time.monotonic()
    if wait > 0:
        await asyncio.sleep(wait)
    _host_next[host] = time.monotonic() + gap


async def _robots_for(client: httpx.AsyncClient, scheme: str, host: str, port: Optional[int]) -> Tuple[str, List[Any]]:
    origin = f"{scheme}://{host}" + (f":{port}" if port not in (None, 80, 443) else "")
    hit = _robots_cache.get(origin)
    if hit:
        ttl = ROBOTS_TTL_SEC if hit[1] in ("parsed", "allow_all") else 1800
        if time.time() - hit[0] < ttl:
            return hit[1], hit[2]
    mode, groups = "unreachable", []
    try:
        meta, body = await _get_limited(client, origin + "/robots.txt", ROBOTS_MAX_BYTES, accept="text/plain,*/*;q=0.5")
        status = meta["status"]
        if 200 <= status < 300:
            mode, groups = "parsed", parse_robots(body.decode("utf-8", "replace"))
        elif status in (401, 403):
            mode = "blocked"  # the site turns bots away altogether
        elif status == 429 or status >= 500:
            mode = "unreachable"
        else:
            mode = "allow_all"  # no robots.txt (404 and friends): nothing is closed
    except FetchError as e:
        mode = "allow_all" if e.status == "too_large" else "unreachable"
    except Exception:
        mode = "unreachable"
    _robots_cache[origin] = (time.time(), mode, groups)
    return mode, groups


async def check_robots(client: httpx.AsyncClient, url: str) -> Tuple[bool, str, str, Optional[float]]:
    """(allowed, status, reason, crawl delay) for PixelBro reading `url`."""
    parts = urlsplit(url)
    mode, groups = await _robots_for(client, parts.scheme, parts.hostname or "", parts.port)
    if mode == "blocked":
        return False, "closed", "The site turns bots away (its robots.txt answered 401/403).", None
    if mode == "unreachable":
        return False, "robots_unreachable", "Its robots.txt couldn't be read, so PixelBro treats the site as closed for now.", None
    if mode == "allow_all":
        return True, "", "", None
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    rules, delay, _ = _rules_for(groups, PRODUCT_TOKEN)
    if not robots_allows(rules, path):
        return False, "robots", "The site's robots.txt doesn't allow bots on this page.", delay
    for token in AI_CRAWLER_TOKENS:
        t_rules, _, named = _rules_for(groups, token)
        if named and not robots_allows(t_rules, path):
            return False, "optout", f"The site opts out of AI crawlers ({token}) in its robots.txt.", delay
    return True, "", "", delay


# ---------------------------------------------------------------- fetching

async def _get_limited(
    client: httpx.AsyncClient,
    url: str,
    max_bytes: int,
    accept: str = "*/*",
    robots: bool = False,
    gap: float = MIN_HOST_GAP_SEC,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, Any], bytes]:
    """GET with every redirect hop checked (public address; robots.txt when `robots`) and a size cap.
    Returns ({status, headers, url}, body)."""
    current = url
    for _hop in range(6):
        try:
            parts = urlsplit(current)
            port = parts.port
        except ValueError:
            raise FetchError("blocked", "That isn't a valid web address.")
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            raise FetchError("blocked", "Only public http(s) pages are read.")
        if port not in (None, 80, 443):
            raise FetchError("blocked", "Pages on unusual ports aren't read.")
        problem = await host_problem(parts.hostname)
        if problem:
            raise problem
        if robots:
            ok, status, reason, delay = await check_robots(client, current)
            if not ok:
                if status == "robots_unreachable":
                    raise FetchError("robots", reason, transient=True)
                raise FetchError(status, reason)
            if delay and delay > MAX_CRAWL_DELAY_SEC:
                raise FetchError("robots", f"The site asks bots to wait {delay:.0f} s between pages.")
            await _pace(parts.hostname, max(gap, delay or 0.0))
        else:
            await _pace(parts.hostname, gap)
        hdrs = {"Accept": accept, **(headers or {})}
        try:
            async with client.stream("GET", current, params=params, headers=hdrs) as r:
                # The address actually connected to must be public too (guards against DNS rebinding: a name that
                # resolved to a public address for the check above and to a private one for the connection). When it
                # can't be told, the page isn't read (fail closed).
                try:
                    stream = r.extensions.get("network_stream")
                    peer = stream.get_extra_info("server_addr") if stream else None
                    peer_ok = bool(peer) and _ip_ok(ipaddress.ip_address(str(peer[0]).split("%")[0]))
                except Exception:
                    peer_ok = False
                if not peer_ok:
                    raise FetchError("blocked", "The site resolved to a private address.")
                if r.status_code in (301, 302, 303, 307, 308):
                    loc = r.headers.get("location")
                    if not loc:
                        raise FetchError("http", f"HTTP {r.status_code} without a destination.")
                    current = urljoin(str(r.url), loc)
                    params = None
                    continue
                declared = r.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > max_bytes:
                    raise FetchError("too_large", f"Too big to read ({int(declared) // 1024:,} KB).")
                chunks: List[bytes] = []
                total = 0
                async for chunk in r.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise FetchError("too_large", f"Too big to read (over {max_bytes // 1024:,} KB).")
                    chunks.append(chunk)
                return {"status": r.status_code, "headers": dict(r.headers), "url": str(r.url)}, b"".join(chunks)
        except FetchError:
            raise
        except httpx.TimeoutException:
            raise FetchError("network", "The site took too long to answer.", transient=True)
        except httpx.HTTPError as e:
            raise FetchError("network", f"Couldn't connect ({type(e).__name__}).", transient=True)
    raise FetchError("http", "Too many redirects.")


async def get_json(
    client: httpx.AsyncClient,
    url: str,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    max_bytes: int = 4_000_000,
) -> Any:
    """An official search/content API (Wikipedia, Hacker News, Marginalia): JSON, politely paced."""
    meta, body = await _get_limited(
        client, url, max_bytes, accept="application/json", gap=API_HOST_GAP_SEC, params=params, headers=headers
    )
    if meta["status"] != 200:
        raise FetchError("http", f"HTTP {meta['status']}")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        raise FetchError("unsupported", "The API didn't answer with JSON.")


_CHALLENGE_RE = re.compile(
    r"just a moment|attention required|are you a robot|verify (?:that )?you are (?:a )?human|captcha|"
    r"pardon our interruption|ddos-guard|access denied|request unsuccessful|checking your browser|bot verification",
    re.IGNORECASE,
)


def _looks_like_challenge(meta: Dict[str, Any], html: str) -> bool:
    hdrs = {k.lower(): v for k, v in (meta.get("headers") or {}).items()}
    if "challenge" in (hdrs.get("cf-mitigated") or "").lower():
        return True
    m = re.search(r"<title[^>]*>([\s\S]{0,300}?)</title>", html[:20000], re.IGNORECASE)
    title = m.group(1) if m else ""
    # A real article about CAPTCHAs is long; a bot-check page is short
    return (len(html) < 60000 and bool(_CHALLENGE_RE.search(title))) or (len(html) < 6000 and bool(_CHALLENGE_RE.search(html)))


def _decode(body: bytes, content_type: str) -> str:
    m = re.search(r"charset=[\"']?([\w\-:.]+)", content_type or "", re.IGNORECASE)
    enc = m.group(1) if m else None
    if not enc:
        head = body[:4096].decode("ascii", "ignore")
        m2 = re.search(r"<meta[^>]+charset=[\"']?([\w\-:.]+)", head, re.IGNORECASE)
        enc = m2.group(1) if m2 else None
    if enc and enc.lower().replace("_", "-") in ("iso-8859-1", "latin-1", "latin1", "us-ascii", "ascii"):
        enc = "cp1252"  # what browsers actually use for these labels (curly quotes and dashes live in 0x80-0x9f)
    for e in ([enc] if enc else []) + ["utf-8"]:
        try:
            return body.decode(e)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("cp1252", "replace")


def _pdf_text(body: bytes) -> str:
    from . import library  # the PDFKit tool the file library already builds

    tool = library._pdf_tool()
    if not tool:
        raise FetchError("unsupported", "Reading PDFs needs the Swift compiler (Xcode command-line tools).")
    tmp_dir = library.LIBRARY_DIR / ".tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=tmp_dir, suffix=".pdf", delete=False) as fh:
        fh.write(body)
        tmp = Path(fh.name)
    try:
        r = subprocess.run([str(tool), str(tmp)], capture_output=True, timeout=90)
    finally:
        tmp.unlink(missing_ok=True)
    if r.returncode != 0:
        raise FetchError("unsupported", "Couldn't read that PDF.")
    return r.stdout.decode("utf-8", "replace")


def clean_text(text: str, limit: int = TEXT_MAX_CHARS) -> str:
    t = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", " ", text or "")
    t = re.sub(r"[ \t ]+", " ", t)
    t = re.sub(r"\n[ \t]+", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return sanitize_untrusted(t.strip())[:limit]


# Words on a web page must never act as PixelBro's own control tags (tasks, memories, files, image hand-offs).
_CONTROL_TAG_RE = re.compile(
    r"[<\[]\s*/?\s*(?:ADD_TASK|REMOVE_TASK|COMPLETE_TASK|ADD_MEMORY|CREATE_FILE|HANDOFF_[A-Z_]*)\b[^>\]\n]{0,200}[>\]]",
    re.IGNORECASE,
)
_SPEAKER_TAG_RE = re.compile(r"\[\s*Speaker\s*:[^\]\n]{0,80}\]:?", re.IGNORECASE)
_SPECIAL_TOKEN_RE = re.compile(r"<\|[^|>\n]{1,40}\|>|</?(?:start_of_turn|end_of_turn|im_start|im_end|s)>", re.IGNORECASE)


def sanitize_untrusted(text: str) -> str:
    t = _CONTROL_TAG_RE.sub(" ", text or "")
    t = _SPEAKER_TAG_RE.sub(" ", t)
    return _SPECIAL_TOKEN_RE.sub(" ", t)


def text_fingerprint(text: str) -> str:
    """Same article under another address (syndication, mirrors) gives the same fingerprint."""
    norm = re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()[:20000]
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:32]


async def fetch_page(client: httpx.AsyncClient, url: str) -> Page:
    """Reads one web page (HTML, plain text or PDF) as PixelBro, following robots.txt. Raises FetchError."""
    meta, body = await _get_limited(
        client, url, MAX_PDF_BYTES, robots=True,
        accept="text/html,application/xhtml+xml,text/plain;q=0.9,application/pdf;q=0.8,*/*;q=0.1",
    )
    status = meta["status"]
    hdrs = {k.lower(): v for k, v in meta["headers"].items()}
    final = meta["url"]
    if status == 429:
        raise FetchError("blocked", "The site asked PixelBro to slow down (HTTP 429).", transient=True)
    if status in (401, 403) or (status == 503 and _looks_like_challenge(meta, body[:20000].decode("utf-8", "ignore"))):
        raise FetchError("blocked", f"The site turned PixelBro away (HTTP {status}).")
    if status >= 400:
        raise FetchError("http", f"The page answered HTTP {status}.", transient=status >= 500)
    if "noai" in (hdrs.get("x-robots-tag") or "").lower():
        raise FetchError("optout", "The page is marked noai (no AI use).")
    ctype = (hdrs.get("content-type") or "").lower()
    if "application/pdf" in ctype or (urlsplit(final).path.lower().endswith(".pdf") and "html" not in ctype):
        text = clean_text(await asyncio.to_thread(_pdf_text, body))
        first = next((ln.strip() for ln in text.splitlines() if 8 <= len(ln.strip()) <= 160), "")
        return Page(url=url, final_url=final, title=first or Path(urlsplit(final).path).name, text=text, kind="pdf")
    if len(body) > MAX_PAGE_BYTES:
        raise FetchError("too_large", "The page is too big to read.")
    if ctype and not any(t in ctype for t in ("text/html", "application/xhtml", "text/plain")):
        raise FetchError("unsupported", f"Not a readable page ({ctype.split(';')[0] or 'unknown type'}).")
    doc = _decode(body, ctype)
    if "text/plain" in ctype:
        text = clean_text(doc)
        first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        return Page(url=url, final_url=final, title=first[:160], text=text, kind="text")
    if _looks_like_challenge(meta, doc):
        raise FetchError("blocked", "The site showed a bot check, so PixelBro left it alone.")
    ex = extract_html(doc)
    robots_meta = " ".join(v for k, v in ex["meta"].items() if k in ("robots", PRODUCT_TOKEN.lower())).lower()
    if "noai" in robots_meta:
        raise FetchError("optout", "The page is marked noai (no AI use).")
    canonical = urljoin(final, ex["canonical"]) if ex["canonical"] else ""
    return Page(
        url=url,
        final_url=final,
        title=ex["title"],
        text=clean_text(ex["text"]),
        description=ex["description"],
        published=ex["published"],
        canonical=canonical,
        lang=ex["lang"],
    )


# ---------------------------------------------------------------- readable text from HTML (standard library only)

_SKIP_TAGS = {
    "script", "style", "noscript", "template", "svg", "canvas", "iframe", "object", "embed", "nav", "footer", "aside",
    "form", "button", "select", "textarea", "dialog", "menu", "video", "audio", "map", "math",
}
_BLOCK_TAGS = {
    "p", "div", "section", "article", "main", "header", "li", "ul", "ol", "dl", "dt", "dd", "table", "tr", "td", "th",
    "tbody", "thead", "blockquote", "pre", "figure", "figcaption", "h1", "h2", "h3", "h4", "h5", "h6", "details",
    "summary", "caption", "address",
}
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_BOILER_RE = re.compile(
    r"(?:^|[\s_-])(?:nav|navbar|navigation|menu|menubar|footer|sidebar|breadcrumbs?|cookies?|consent|banner|advert|"
    r"advertisement|ads?|adslot|promo|sponsored|share|sharing|social|related|recommended|newsletter|subscribe|signup|"
    r"popup|modal|comments?|disqus|paywall|toolbar|masthead|skip-link|sr-only|visually-hidden|screen-reader-text)"
    r"(?:$|[\s_-])",
    re.IGNORECASE,
)
_BOILER_ROLES = {
    "navigation", "banner", "contentinfo", "complementary", "search", "dialog", "menu", "menubar", "toolbar", "alert",
    "alertdialog",
}


class _Extractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: List[Tuple[str, bool, bool]] = []  # (tag, skipping, inside the main content)
        self.blocks: List[Tuple[str, str, bool, int]] = []  # (text, kind, in main, characters inside links)
        self.buf: List[str] = []
        self.buf_link = 0
        self.kind = "p"
        self.links = 0
        self.title = ""
        self.in_title = False
        self.meta: Dict[str, str] = {}
        self.lang = ""
        self.canonical = ""

    def _skipping(self) -> bool:
        return bool(self.stack) and self.stack[-1][1]

    def _in_main(self) -> bool:
        return bool(self.stack) and self.stack[-1][2]

    def _flush(self) -> None:
        text = re.sub(r"\s+", " ", "".join(self.buf)).strip()
        if text:
            self.blocks.append((text, self.kind, self._in_main(), self.buf_link))
        self.buf, self.buf_link, self.kind = [], 0, "p"

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "html":
            self.lang = a.get("lang", "")[:16].lower()
        if tag == "meta":
            name = (a.get("name") or a.get("property") or a.get("http-equiv") or "").lower()
            if name and a.get("content") and name not in self.meta:
                self.meta[name] = a["content"][:600]
            return
        if tag == "link":
            if "canonical" in a.get("rel", "").lower().split() and not self.canonical:
                self.canonical = a.get("href", "")[:600]
            return
        if tag == "title":
            self.in_title = not self.title
            return
        if tag in _VOID_TAGS:
            if tag in ("br", "hr") and not self._skipping():
                self.buf.append("\n")
            return
        parent_skip, parent_main = self._skipping(), self._in_main()
        skip = parent_skip
        if not skip:
            role = a.get("role", "").lower()
            marker = f"{a.get('class', '')} {a.get('id', '')}"
            if (
                tag in _SKIP_TAGS
                or (tag == "header" and not parent_main)
                or "hidden" in a
                or a.get("aria-hidden", "").lower() == "true"
                or role in _BOILER_ROLES
                or "display:none" in a.get("style", "").replace(" ", "").lower()
                or (tag not in ("html", "body", "article", "main") and _BOILER_RE.search(marker))
            ):
                skip = True
        main = parent_main or tag in ("article", "main") or a.get("role", "").lower() == "main" or a.get("itemprop", "").lower() == "articlebody"
        if tag in _BLOCK_TAGS and not parent_skip:
            self._flush()
            self.kind = "h" if tag in _HEADINGS else "li" if tag == "li" else "pre" if tag == "pre" else "p"
        if tag == "a" and not skip:
            self.links += 1
        self.stack.append((tag, skip, main))
        if len(self.stack) > 600:
            del self.stack[:100]

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
            return
        if tag in _VOID_TAGS:
            return
        idx = None
        for i in range(len(self.stack) - 1, max(-1, len(self.stack) - 40), -1):
            if self.stack[i][0] == tag:
                idx = i
                break
        if idx is None:
            return
        was_skip = self.stack[idx][1]
        if tag in _BLOCK_TAGS and not was_skip:
            self._flush()
        if tag == "a" and not was_skip and self.links > 0:
            self.links -= 1
        del self.stack[idx:]

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title += data
            return
        if not data or self._skipping():
            return
        self.buf.append(data)
        if self.links > 0:
            self.buf_link += len(data.strip())


def _assemble(blocks: List[Tuple[str, str, bool, int]]) -> str:
    main_chars = sum(len(t) for t, _k, m, _l in blocks if m)
    use = [b for b in blocks if b[2]] if main_chars >= 500 else blocks
    out: List[str] = []
    seen: set = set()
    for text, kind, _m, link_chars in use:
        n = len(text)
        if n < 2 or text in seen:
            continue
        if kind != "h" and link_chars / n > 0.5:
            continue  # menus, link lists, tag clouds
        if kind == "h":
            if n <= 200:
                out.append("## " + text)
                seen.add(text)
                continue
            kind = "p"
        if kind == "li":
            if n < 15:
                continue
            out.append("- " + text)
        elif kind == "pre":
            out.append(text)
        else:
            if n < 20 or (n < 50 and not re.search(r"[.!?:;)\"”’]$", text)):
                continue  # buttons, bylines, captions, UI bits
            out.append(text)
        seen.add(text)
    cleaned = [ln for i, ln in enumerate(out) if not (ln.startswith("## ") and (i + 1 >= len(out) or out[i + 1].startswith("## ")))]
    return "\n\n".join(cleaned)


def extract_html(doc: str) -> Dict[str, Any]:
    """Title, description, readable article text and metadata from an HTML page."""
    p = _Extractor()
    try:
        p.feed(doc[:MAX_PAGE_BYTES])
        p.close()
    except Exception:
        pass
    p._flush()
    meta = p.meta
    title = (meta.get("og:title") or re.sub(r"\s+", " ", p.title).strip())[:200]
    if not title:
        title = next((t for t, k, _m, _l in p.blocks if k == "h"), "")[:200]
    published = next(
        (meta[k] for k in ("article:published_time", "datepublished", "date", "pubdate", "dc.date", "dcterms.date",
                           "article:modified_time", "og:updated_time") if meta.get(k)),
        "",
    )[:40]
    return {
        "title": title,
        "description": (meta.get("description") or meta.get("og:description") or "")[:400],
        "text": _assemble(p.blocks),
        "meta": meta,
        "lang": p.lang,
        "canonical": p.canonical,
        "published": published,
    }
