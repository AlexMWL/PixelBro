"""
Play-testing PixelOS apps (2026-12-02, the user's report: "oftentimes edits I ask for are not handled correctly or
thoroughly"). Until now an edit was judged only by reading the code, so changes that never ran were reported as done
(SpaceJet: the ship and enemies existed in the code, but startGame() was never called, so nothing ever appeared).

`run()` loads a self-contained copy of the app (its code files and pictures inline, no network at all) in a headless
Chrome/Chromium at phone size, waits for it to start, then carries out a short test the coding model wrote for the
change: taps, key presses, waits, and checks - JavaScript expressions about the app's own state that must be true
(e.g. `gameState === 'playing' && enemies.length > 0`). It reports uncaught errors, each check's result, and whether
the screen is blank or never changed after input, with screenshots. The editor and the builder feed that back to the
coding model until the change really works.

Errors are reported the way a developer reads them (2026-12-03, apps are JavaScript by default now): the message, the
app's own file and line (`page_map` keeps track of where each file landed in the test page), the function it happened
in, the code on that line and what called it (backend/jsdebug.py).

The page runs exactly like an offline copy on a phone: the app's policy forbids every connection, and the browser is
started with no working network or name resolution either. Without a browser on this machine the test is skipped
(and says so); `browser()` looks for Google Chrome on a Mac, Chromium or Chrome on Linux, and Playwright's headless
Chromium.
"""
import asyncio
import base64
import glob
import io
import json
import os
import re
import secrets
import shutil
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

MAX_STEPS = 14
WIDTH, HEIGHT = 390, 700
KEYS = {"Space": (" ", 32), "Enter": ("Enter", 13), "ArrowLeft": ("ArrowLeft", 37), "ArrowUp": ("ArrowUp", 38),
        "ArrowRight": ("ArrowRight", 39), "ArrowDown": ("ArrowDown", 40), "Escape": ("Escape", 27), "KeyW": ("w", 87),
        "KeyA": ("a", 65), "KeyS": ("s", 83), "KeyD": ("d", 68), "KeyP": ("p", 80), "KeyR": ("r", 82), "ShiftLeft": ("Shift", 16)}

# What the app finds instead of PixelOS's window around it: PixelOS.db in memory, no internet, its own pictures inline
_STUB = (
    "<script>(function(){var mem={},sh={};function st(o){return o&&o.shared?sh:mem}"
    "window.__ptErrors=[];window.addEventListener('error',function(e){window.__ptErrors.push((e.message||'error')+(e.lineno?' (line '+e.lineno+')':''))});"
    "window.addEventListener('unhandledrejection',function(e){window.__ptErrors.push('unhandled promise rejection: '+((e.reason&&e.reason.message)||e.reason))});"
    "function off(){return Promise.reject(new TypeError('Failed to fetch (offline play test)'))}"
    "var AM=%ASSETS%;window.PixelOS={db:{get:function(k,o){return Promise.resolve(k in st(o)?JSON.parse(st(o)[k]):null)},"
    "set:function(k,v,o){st(o)[k]=JSON.stringify(v===undefined?null:v);return Promise.resolve(true)},"
    "remove:function(k,o){delete st(o)[k];return Promise.resolve(true)},keys:function(o){return Promise.resolve(Object.keys(st(o)))}},"
    "asset:function(n){return AM[String(n).toLowerCase()]||('assets/'+n)},offline:true,"
    "net:{allowed:false,get:off,json:off,post:off,open:function(){return false},media:function(u){return u}},"
    "play:function(u){var a=new Audio(u);return a}};"
    "var OF=window.fetch;window.fetch=function(i,o){var u=typeof i==='string'?i:(i&&i.url)||'';var m=/(?:^|\\/)assets\\/([A-Za-z0-9_.-]+)$/.exec(u);"
    "if(m&&AM[m[1].toLowerCase()])return OF(AM[m[1].toLowerCase()]);return off()};"
    "window.open=function(){return null};})();</script>"
)


def browser() -> str:
    """A Chrome/Chromium on this machine ('' when there's none)."""
    for p in (os.environ.get("PIXELBRO_CHROME", ""), "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              shutil.which("chromium") or "", shutil.which("chromium-browser") or "", shutil.which("google-chrome") or "",
              shutil.which("google-chrome-stable") or ""):
        if p and Path(p).exists():
            return p
    homes = {os.path.expanduser("~"), "/var/lib/pixelbro", "/root"}
    for home in homes:
        for pat in ("chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell",
                    "chromium_headless_shell-*/chrome-*/headless_shell", "chromium-*/chrome-linux*/chrome"):
            hits = sorted(glob.glob(os.path.join(home, ".cache", "ms-playwright", pat)))
            if hits:
                return hits[-1]
    return ""


class LineMap:
    """Lines of the play-test page -> (file, line) in the app's own files (the main file and the code files that were
    written into the page)."""

    def __init__(self) -> None:
        self.parts: List[Tuple[int, int, str, int]] = []   # (first page line, last page line, file, its first line)

    def add(self, first: int, n_lines: int, file: str, file_first: int = 1) -> None:
        self.parts.append((first, first + n_lines, file, file_first))

    def source(self, line: int) -> Tuple[str, int]:
        for a, b, f, ff in reversed(self.parts):   # a code file starts on its tag's line: it wins that line
            if a <= line <= b:
                return f, ff + (line - a)
        return "", 0


def _inline_tracked(text: str, code: Dict[str, str]) -> Tuple[str, List[Tuple[str, str, int]]]:
    """pixelos.inline_code, keeping track of what went where: (new text, [("main", "", n newlines) | ("file", name,
    n newlines), ...] in page order)."""
    from . import pixelos

    found = []
    for m in pixelos._CODE_SCRIPT_RE.finditer(text):
        t = code.get(m.group(2).lower())
        if t is not None:
            found.append((m.start(), m.end(), m.group(2).lower(), "<script>" + re.sub(r"</(script)", r"<\\/\1", t, flags=re.I) + "</script>", t))
    for m in pixelos._CODE_LINK_RE.finditer(text):
        t = code.get(m.group(2).lower())
        if t is not None and "stylesheet" in m.group(0).lower():
            found.append((m.start(), m.end(), m.group(2).lower(), "<style>" + re.sub(r"</(style)", r"<\\/\1", t, flags=re.I) + "</style>", t))
    out, events, pos = [], [], 0
    for a, b, name, rep_text, t in sorted(found):
        if a < pos:
            continue
        out.append(text[pos:a])
        events.append(("main", "", text.count("\n", pos, a) + text.count("\n", a, b)))
        out.append(rep_text)
        events.append(("file", name, t.count("\n")))
        pos = b
    out.append(text[pos:])
    events.append(("main", "", text.count("\n", pos)))
    return "".join(out), events


def page_map(app: Dict[str, Any], text: str, code: Dict[str, str]) -> Tuple[str, LineMap]:
    """The app as one offline page (code files and pictures inline, the play-test stand-in for PixelOS in front) and
    where each of its files landed in it."""
    from . import appassets, pixelos

    inline = appassets.inline_map(app["app_id"])
    names = {a["name"] for a in appassets.list_assets(app["app_id"])}
    events: List[Tuple[str, str, int]] = []
    body = text
    if code and app["kind"] != "js":
        body, events = _inline_tracked(text, code)
    body = pixelos.rewrite_assets(body, "", inline, names)
    page = pixelos.wrap(body, app["kind"], app.get("name") or "app")
    stub = _STUB.replace("%ASSETS%", json.dumps(inline or {}))
    marker = '<meta name="referrer" content="no-referrer">'
    page = page.replace(marker, marker + stub, 1) if marker in page else stub + page
    main = app.get("filename") or ("app.js" if app["kind"] == "js" else "index.html")
    lm = LineMap()
    line = 1 + max(0, page.count("\n") - body.count("\n"))   # what the policy and bridges added (none of it has new lines)
    if not events:
        lm.add(line, body.count("\n"), main)
        return page, lm
    main_line = 1
    for kind, name, n in events:
        if kind == "main":
            lm.add(line, n, main, main_line)
            main_line += n
        else:
            lm.add(line, n, name)
        line += n
    return page, lm


def page_for(app: Dict[str, Any], text: str, code: Dict[str, str]) -> str:
    """The app as one offline page: code files and pictures inline, the play-test stand-in for PixelOS in front."""
    return page_map(app, text, code)[0]


def locator(app: Dict[str, Any], text: str, code: Dict[str, str], lm: LineMap) -> Callable[[Dict[str, Any]], str]:
    """Turns an exception from the browser into 'message - at file line N, in fn(): `code` (called from ...)'."""
    from . import jsdebug

    main = app.get("filename") or ("app.js" if app["kind"] == "js" else "index.html")
    files = {main: text, **(code or {})}

    def locate(info: Dict[str, Any]) -> str:
        frames = []
        for fr in info.get("frames") or []:
            f, ln = lm.source(int(fr.get("line") or 0))
            if ln:
                frames.append({"file": f, "line": ln, "fn": fr.get("fn") or ""})
        f, ln = (frames[0]["file"], frames[0]["line"]) if frames else lm.source(int(info.get("line") or 0))
        return jsdebug.describe(info.get("message") or "error", f, ln, files.get(f, ""), frames, files)

    return locate


def _image_stats(jpeg: bytes) -> Dict[str, float]:
    try:
        from PIL import Image, ImageStat

        full = Image.open(io.BytesIO(jpeg)).convert("L")
        lo, hi = full.getextrema()
        # blank = truly one flat colour at full size (a dark game with a few small sprites still has bright pixels)
        return {"std": ImageStat.Stat(full).stddev[0], "flat": (hi - lo) < 12, "img": full.resize((97, 175))}
    except Exception:
        return {"std": 99.0, "flat": False, "img": None}


def _diff(a: Any, b: Any) -> float:
    try:
        from PIL import ImageChops, ImageStat

        return ImageStat.Stat(ImageChops.difference(a, b)).mean[0]
    except Exception:
        return 99.0


async def play(app: Dict[str, Any], text: str, code: Dict[str, str], steps: List[Dict[str, Any]], timeout: float = 45.0) -> Dict[str, Any]:
    """Plays this version of the app (run() on its page), with errors placed in the app's own files and functions."""
    page, lm = page_map(app, text, code)
    return await run(page, steps, timeout, locate=locator(app, text, code, lm))


async def run(html: str, steps: List[Dict[str, Any]], timeout: float = 45.0,
              locate: Optional[Callable[[Dict[str, Any]], str]] = None) -> Dict[str, Any]:
    """Plays the page. {"ran", "skipped", "errors", "checks": [{"expect", "why", "ok", "value"}], "blank_start",
    "blank_end", "changed", "shots": [jpeg, ...]}. `locate` words each uncaught error (see locator())."""
    chrome = browser()
    out: Dict[str, Any] = {"ran": False, "skipped": "", "errors": [], "checks": [], "blank_start": False, "blank_end": False,
                           "changed": True, "shots": []}
    if not chrome:
        out["skipped"] = "no browser on this server to play-test with"
        return out
    out["_locate"] = locate
    try:
        return await asyncio.wait_for(_play(chrome, html, steps[:MAX_STEPS], out), timeout)
    except asyncio.TimeoutError:
        out["errors"].append("the play test timed out (the app may be stuck in a loop)")
        return out
    except Exception as exc:
        out["skipped"] = f"the play test couldn't run ({type(exc).__name__}: {str(exc)[:120]})"
        return out
    finally:
        out.pop("_locate", None)


async def _play(chrome: str, html: str, steps: List[Dict[str, Any]], out: Dict[str, Any]) -> Dict[str, Any]:
    import websockets

    port = 9800 + secrets.randbelow(150)
    profile = tempfile.mkdtemp(prefix="pixelbro-playtest-")
    proc = await asyncio.create_subprocess_exec(
        chrome, "--headless=new", f"--remote-debugging-port={port}", f"--user-data-dir={profile}", "--no-first-run",
        "--disable-extensions", "--disable-gpu", "--mute-audio", "--autoplay-policy=no-user-gesture-required",
        # no network at all: names don't resolve and every connection goes to a proxy that doesn't exist
        "--host-resolver-rules=MAP * ~NOTFOUND", "--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=<-loopback>",
        f"--window-size={WIDTH},{HEIGHT}", "about:blank",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        tabs = None
        for _ in range(60):
            try:
                tabs = json.loads(await asyncio.to_thread(lambda: urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2).read()))
                break
            except Exception:
                await asyncio.sleep(0.2)
        pg = next((t for t in tabs or [] if t.get("type") == "page"), None)
        if not pg:
            out["skipped"] = "the browser didn't start"
            return out
        async with websockets.connect(pg["webSocketDebuggerUrl"], max_size=60_000_000) as ws:
            n = {"i": 0}
            pending: Dict[int, asyncio.Future] = {}

            async def reader() -> None:
                async for raw in ws:
                    m = json.loads(raw)
                    if "id" in m and m["id"] in pending:
                        pending.pop(m["id"]).set_result(m.get("result", m.get("error", {})))
                    elif m.get("method") == "Runtime.exceptionThrown":
                        d = m["params"]["exceptionDetails"]
                        ex = d.get("exception") or {}
                        msg = (ex.get("description") or " ".join(str(x) for x in (d.get("text") or "error", ex.get("value")) if x not in (None, ""))
                               ).split("\n")[0][:240]
                        # the browser counts lines from 0; the page's own lines from 1
                        frames = [{"line": int(f.get("lineNumber", -1)) + 1, "fn": f.get("functionName") or ""}
                                  for f in ((d.get("stackTrace") or {}).get("callFrames") or [])[:5]]
                        info = {"message": msg, "line": int(d.get("lineNumber", -1)) + 1, "frames": frames}
                        loc = out.get("_locate")
                        try:
                            out["errors"].append(loc(info) if loc else msg + (f" (line {info['line']})" if info["line"] > 0 else ""))
                        except Exception:
                            out["errors"].append(msg + (f" (line {info['line']})" if info["line"] > 0 else ""))
                    elif m.get("method") == "Runtime.consoleAPICalled" and m["params"].get("type") == "error":
                        out["errors"].append("console.error: " + " ".join(str(a.get("value") or a.get("description") or "")
                                                                          for a in m["params"]["args"])[:240])

            async def send(method: str, **params: Any) -> Dict[str, Any]:
                n["i"] += 1
                fut = asyncio.get_running_loop().create_future()
                pending[n["i"]] = fut
                await ws.send(json.dumps({"id": n["i"], "method": method, "params": params}))
                return await asyncio.wait_for(fut, 15)

            async def shot() -> bytes:
                r = await send("Page.captureScreenshot", format="jpeg", quality=70)
                return base64.b64decode(r.get("data") or "")

            async def evaluate(expr: str) -> Any:
                r = await send("Runtime.evaluate", expression=f"(() => {{ try {{ return JSON.stringify(eval({json.dumps(expr)})); }} "
                                                         f"catch (e) {{ return JSON.stringify('error: ' + e.message); }} }})()",
                               returnByValue=True)
                v = (r.get("result") or {}).get("value")
                try:
                    return json.loads(v) if isinstance(v, str) else v
                except ValueError:
                    return v

            rt = asyncio.create_task(reader())
            await send("Runtime.enable")
            await send("Page.enable")
            await send("Emulation.setDeviceMetricsOverride", width=WIDTH, height=HEIGHT, deviceScaleFactor=1, mobile=True)
            await send("Emulation.setTouchEmulationEnabled", enabled=True, maxTouchPoints=1)
            frame = (await send("Page.getFrameTree"))["frameTree"]["frame"]["id"]
            await send("Page.setDocumentContent", frameId=frame, html=html)
            await asyncio.sleep(1.6)
            first = await shot()
            out["shots"].append(first)
            s0 = _image_stats(first)
            out["blank_start"] = s0["flat"]
            for st in steps:
                act = str(st.get("action") or "").lower()
                if act == "tap":
                    x = int(max(0.0, min(1.0, float(st.get("x", 0.5)))) * WIDTH)
                    y = int(max(0.0, min(1.0, float(st.get("y", 0.5)))) * HEIGHT)
                    await send("Input.dispatchTouchEvent", type="touchStart", touchPoints=[{"x": x, "y": y}])
                    await send("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
                    await send("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=1)
                    await send("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", clickCount=1)
                    await asyncio.sleep(0.25)
                elif act in ("key", "hold"):
                    code = str(st.get("key") or "Space")
                    key, vk = KEYS.get(code, (code if len(code) == 1 else code, 0))
                    await send("Input.dispatchKeyEvent", type="keyDown", key=key, code=code, windowsVirtualKeyCode=vk,
                               text=key if len(key) == 1 else "")
                    await asyncio.sleep(min(3.0, float(st.get("ms", 600)) / 1000) if act == "hold" else 0.06)
                    await send("Input.dispatchKeyEvent", type="keyUp", key=key, code=code, windowsVirtualKeyCode=vk)
                    await asyncio.sleep(0.2)
                elif act == "wait":
                    await asyncio.sleep(min(4.0, max(0.1, float(st.get("ms", 800)) / 1000)))
                elif act == "check" and str(st.get("expect") or "").strip():
                    v = await evaluate(str(st["expect"])[:600])
                    ok = v is True or (v not in (False, None, 0, "", [], {}) and not (isinstance(v, str) and v.startswith("error:")))
                    out["checks"].append({"expect": str(st["expect"])[:300], "why": str(st.get("why") or "")[:200], "ok": bool(ok),
                                          "value": (json.dumps(v)[:160] if not isinstance(v, str) else v[:160])})
            await asyncio.sleep(0.6)
            last = await shot()
            out["shots"].append(last)
            s1 = _image_stats(last)
            out["blank_end"] = s1["flat"]
            out["changed"] = bool(s0["img"] is None or s1["img"] is None or _diff(s0["img"], s1["img"]) > 0.4)
            extra = await evaluate("window.__ptErrors || []")
            seen = {_key(e) for e in out["errors"]}
            for e in extra if isinstance(extra, list) else []:   # the page's own record: anything the browser didn't report
                if _key(str(e)) not in seen and not any(_key(str(e))[:60] in k for k in seen):
                    out["errors"].append(str(e)[:400])
            out["ran"] = True
            rt.cancel()
    finally:
        if proc.returncode is None:
            proc.kill()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except Exception:
                pass
        shutil.rmtree(profile, ignore_errors=True)
    out["errors"] = list(dict.fromkeys(out["errors"]))[:8]
    return out


_LOC_RE = re.compile(r" - at [\s\S]*$")
_IN_FN_RE = re.compile(r", in ([\w$.]+)\(\)")


def _key(e: str) -> str:
    """What makes two reports the same error: the message and the function, not the line (a change moves lines)."""
    msg = re.sub(r"\s*\(line \d+\)\s*$", "", _LOC_RE.sub("", e or "")).replace("Uncaught ", "").strip().lower()
    m = _IN_FN_RE.search(e or "")
    return msg + ("|" + m.group(1) if m else "")


def report(res: Dict[str, Any], baseline_errors: Optional[List[str]] = None) -> Dict[str, Any]:
    """{"ok": bool, "text": evidence for the coding model, "problems": [...]} (ok when the test couldn't run)."""
    if not res.get("ran"):
        return {"ok": True, "text": f"(Play test skipped: {res.get('skipped') or 'it did not run'}.)", "problems": []}
    base = {_key(e) for e in baseline_errors or []}
    problems = [f"uncaught error while playing: {e}" for e in res["errors"] if _key(e) not in base]
    problems += [f"check failed: `{c['expect']}` was {c['value']}" + (f" (it should show: {c['why']})" if c["why"] else "")
                 for c in res["checks"] if not c["ok"]]
    if res["blank_end"]:
        problems.append("the screen is blank (one flat colour) after playing: nothing is drawn")
    lines = ["Play test (the app loaded in a real headless browser at phone size, offline, with the steps below):"]
    lines += [f"- check {'passed' if c['ok'] else 'FAILED'}: `{c['expect']}` -> {c['value']}" for c in res["checks"]]
    lines += [f"- error: {e}" for e in res["errors"]] or ["- no uncaught errors"]
    # (an unchanged screen is only evidence: a menu rightly ignores a tap on empty space)
    lines.append(f"- screen at start: {'blank' if res['blank_start'] else 'drawn'}; after playing: "
                 f"{'blank' if res['blank_end'] else 'drawn'}{'' if res['changed'] else ', looking exactly the same as before the input'}")
    return {"ok": not problems, "text": "\n".join(lines), "problems": problems}
