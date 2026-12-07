"""
Links in PixelOS apps (2026-11-30, the user's spec: with "Allow internet access" on, "even basic href has protected
internet access").

An app's frame can't navigate anywhere itself. When someone taps a web link in an app (or the app calls
PixelOS.net.open / window.open), its PixelOS window opens a web window on /api/v1/pixelos/net/<token>/page?u=<address>.
The server fetches the page through the same protected connection as everything else the app does (address rules,
the server brain's verdict on the site, the app's firewall and internet switch, size limits, no cookies), and sends back
a rebuilt copy:
  * only an allow-list of tags and attributes survives (text, headings, lists, tables, pictures, sound, video, links);
    scripts, frames, forms, embeds, event handlers and javascript: addresses are dropped;
  * links point back at the reader (so following them stays protected), pictures and styles at the app's filtered
    path, sound and video at its stream path;
  * a policy in the page itself (and the response header) forbids every script and any other connection, so even
    markup the cleaner missed can't run or reach anything.
"""
import html
import re
import urllib.parse
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple

_DROP_WITH_CONTENT = {"script", "iframe", "object", "embed", "template", "applet", "frameset", "frame", "svg", "math",
                      "canvas", "select", "textarea", "button", "title", "dialog"}
_ALLOWED = {
    "a", "abbr", "address", "article", "aside", "b", "bdi", "bdo", "blockquote", "br", "caption", "cite", "code", "col",
    "colgroup", "dd", "del", "details", "dfn", "div", "dl", "dt", "em", "figcaption", "figure", "footer", "h1", "h2",
    "h3", "h4", "h5", "h6", "header", "hr", "i", "img", "ins", "kbd", "li", "main", "mark", "nav", "ol", "p", "picture",
    "pre", "q", "s", "samp", "section", "small", "source", "span", "strong", "sub", "summary", "sup", "table", "tbody",
    "td", "tfoot", "th", "thead", "time", "tr", "u", "ul", "var", "wbr", "audio", "video", "track", "center", "font",
    "label", "style", "noscript", "body", "html", "big", "tt", "head", "link",
}
_VOID = {"br", "hr", "img", "source", "track", "col", "wbr", "link"}
_ATTRS = {"href", "src", "srcset", "alt", "title", "class", "style", "width", "height", "colspan", "rowspan", "controls",
          "poster", "type", "lang", "dir", "datetime", "cite", "open", "loop", "muted", "align", "valign", "start",
          "reversed", "kind", "label", "srclang", "color", "size", "face", "id", "name"}
_CSS_URL_RE = re.compile(r"url\(\s*(['\"]?)([^'\")]+)\1\s*\)", re.I)
_CSS_IMPORT_RE = re.compile(r"@import\s+(['\"])([^'\"]+)\1", re.I)
_CSS_BAD_RE = re.compile(r"expression\s*\(|behavior\s*:|-moz-binding|javascript:", re.I)


class _Rebuild(HTMLParser):
    def __init__(self, page_url: str, page_base: str, raw_base: str, stream_base: str) -> None:
        super().__init__(convert_charrefs=True)
        self.url, self.page, self.raw, self.stream = page_url, page_base, raw_base, stream_base
        self.out: List[str] = []
        self.skip = 0              # inside a tag dropped with its content
        self.skip_tag: List[str] = []
        self.in_style = False
        self.title = ""
        self._in_title = False

    def _abs(self, u: str) -> Optional[str]:
        u = (u or "").strip()
        if not u or u.startswith("#"):
            return None
        try:
            a = urllib.parse.urljoin(self.url, u)
        except ValueError:
            return None
        return a if re.match(r"^https?://", a, re.I) else None

    def _q(self, base: str, a: str) -> str:
        return base + urllib.parse.quote(a, safe="")

    def css(self, text: str) -> str:
        if _CSS_BAD_RE.search(text):
            text = _CSS_BAD_RE.sub("", text)

        def u(m: "re.Match[str]") -> str:
            a = self._abs(m.group(2))
            return f"url({m.group(1)}{self._q(self.raw, a)}{m.group(1)})" if a else "url()"

        def imp(m: "re.Match[str]") -> str:
            a = self._abs(m.group(2))
            return f"@import {m.group(1)}{self._q(self.raw, a)}{m.group(1)}" if a else ""

        return _CSS_IMPORT_RE.sub(imp, _CSS_URL_RE.sub(u, text))

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag == "title":
            self._in_title = True
        if self.skip or tag in _DROP_WITH_CONTENT:
            if tag not in _VOID:
                self.skip += 1
                self.skip_tag.append(tag)
            return
        if tag not in _ALLOWED:
            return
        if tag in ("html", "body", "noscript", "head"):
            return   # the reader writes its own document; noscript's content shows (scripts never run here)
        if tag == "link":   # only the page's stylesheets, through the filtered path
            d = {k.lower(): (v or "") for k, v in attrs}
            a = self._abs(d.get("href", ""))
            if "stylesheet" in d.get("rel", "").lower() and a:
                self.out.append(f'<link rel="stylesheet" href="{html.escape(self._q(self.raw, a))}">')
            return
        if tag == "style":
            self.in_style = True
            self.out.append("<style>")
            return
        keep = []
        for k, v in attrs:
            k = k.lower()
            if k not in _ATTRS or v is None and k not in ("controls", "open", "loop", "muted", "reversed"):
                continue
            v = v or ""
            if k == "href":
                a = self._abs(v)
                if tag != "a" or not a:
                    if v.startswith("#") and tag == "a":
                        keep.append(f'href="{html.escape(v)}"')
                    continue
                keep.append(f'href="{html.escape(self._q(self.page, a))}"')
                continue
            if k in ("src", "poster"):
                a = self._abs(v)
                if not a:
                    continue
                base = self.stream if tag in ("audio", "video", "source", "track") and k == "src" else self.raw
                keep.append(f'{k}="{html.escape(self._q(base, a))}"')
                continue
            if k == "srcset":   # the first picture of a srcset is enough here
                first = v.split(",")[0].strip().split(" ")[0]
                a = self._abs(first)
                if a and not any(x.startswith("src=") for x in keep):
                    keep.append(f'src="{html.escape(self._q(self.raw, a))}"')
                continue
            if k == "style":
                keep.append(f'style="{html.escape(self.css(v))}"')
                continue
            if k in ("id", "name"):
                v = re.sub(r"[^A-Za-z0-9_-]", "", v)[:60]
            keep.append(f'{k}="{html.escape(v)}"' if v or k not in ("controls", "open", "loop", "muted", "reversed") else k)
        if tag == "a":
            keep.append('rel="noreferrer"')
        self.out.append(f"<{tag}{(' ' + ' '.join(keep)) if keep else ''}>")

    def handle_startendtag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID and tag in _ALLOWED and not self.skip and tag not in ("html", "body", "noscript", "style", "head"):
            self.out.append(f"</{tag}>")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if self.skip:
            if self.skip_tag and self.skip_tag[-1] == tag:
                self.skip_tag.pop()
                self.skip -= 1
            elif tag in self.skip_tag:   # badly nested: unwind to it
                while self.skip_tag:
                    t = self.skip_tag.pop()
                    self.skip -= 1
                    if t == tag:
                        break
            return
        if tag == "style":
            self.in_style = False
            self.out.append("</style>")
            return
        if tag in _ALLOWED and tag not in _VOID and tag not in ("html", "body", "noscript", "head"):
            self.out.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if self.skip:
            return
        if self.in_style:
            self.out.append(self.css(data).replace("</", "<\\/"))
            return
        self.out.append(html.escape(data, quote=False))


def page_csp(sources: str) -> str:
    """No scripts, nothing but PixelBro's filtered paths for pictures, styles, fonts and media."""
    return (f"default-src 'none'; script-src 'none'; img-src data: {sources}; style-src 'unsafe-inline' {sources}; "
            f"font-src data: {sources}; media-src {sources}; form-action 'none'; base-uri 'none'; frame-src 'none'")


def rebuild(doc: str, page_url: str, page_base: str, raw_base: str, stream_base: str, sources: str, app_name: str) -> str:
    """The protected copy of a web page for an app's web window."""
    p = _Rebuild(page_url, page_base, raw_base, stream_base)
    try:
        p.feed(doc[:3_000_000])
        p.close()
    except Exception:
        pass
    body = "".join(p.out)
    host = urllib.parse.urlsplit(page_url).hostname or page_url
    title = re.sub(r"\s+", " ", p.title).strip()[:120] or host
    return ("<!doctype html><html><head>"
            f'<meta http-equiv="Content-Security-Policy" content="{html.escape(page_csp(sources))}">'
            '<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="referrer" content="no-referrer">'
            f"<title>{html.escape(title)}</title>"
            "<style>body{font:16px/1.5 -apple-system,system-ui,sans-serif;margin:0;padding:0 14px 40px;word-wrap:break-word}"
            "img,video{max-width:100%;height:auto}pre{white-space:pre-wrap}table{max-width:100%;overflow:auto;display:block}"
            ".pxr-bar{position:sticky;top:0;margin:0 -14px 10px;padding:6px 14px;font:12px system-ui,sans-serif;"
            "background:#1d2433;color:#cfe;border-bottom:1px solid #2c3a55;z-index:9}</style></head><body>"
            f'<div class="pxr-bar">🛡 {html.escape(host)} · opened by {html.escape(app_name[:40])} through PixelBro\'s '
            "protected connection (no scripts, no cookies)</div>"
            f"{body}</body></html>")
