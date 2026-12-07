"""
JavaScript troubleshooting for PixelBro's coding model (2026-12-03, the user's request: apps are written in JavaScript
by default now, so the coding model has to debug JavaScript as well as HTML).

GUIDE              how a developer reads JavaScript (and HTML) errors, and the bugs that break an app without any error;
                   added to every prompt that reviews, checks or fixes app code (the builder's final check, the editor's
                   plan and check, Fix with PixelBro's review).
enclosing_function the function (or method) a line is in.
describe()         an error as a developer looks at it: the message, the file and line, the function it's in and the code
                   on that line (and what called it), so the model fixes the cause instead of guessing.
"""
import re
from typing import Any, Dict, List, Optional

GUIDE = (
    "Troubleshooting JavaScript (read errors and code like a developer):\n"
    "- An uncaught error stops the rest of that function, and an error while the script starts stops everything after "
    "it: one early error can leave a blank or frozen app. Fix the FIRST error first; later ones often follow from it.\n"
    "- What the messages mean: 'X is not defined' = a name used but never declared where it's used (typo, wrong case, "
    "declared inside another function or block); 'Cannot access X before initialization' = a let/const/class read above "
    "its declaration while the script starts (declare it earlier or run that code later); 'X is not a function' = the "
    "name holds something else (overwritten, a property not a method, misspelled like getElementByID); 'Cannot read "
    "properties of null' = getElementById/querySelector found nothing (wrong id, or the element is created after the "
    "code that looks for it); 'Cannot read properties of undefined' = a missing array item or object key (off by one, "
    "an emptied array, the wrong key); 'Maximum call stack size exceeded' = a function that calls itself without end; "
    "'Unexpected token' / 'missing )' / 'Unexpected end of input' = a syntax error: the WHOLE script never runs.\n"
    "- The line in an error is where it crashed, not always where the mistake is: follow the value back to where it "
    "was set (the call stack shows the way there).\n"
    "- Bugs with no error at all: a listener on the wrong element or never added; the animation loop never started, or "
    "stopped by an early return or a second loop started on restart (everything doubles in speed); state not reset when "
    "a game restarts; timers never cleared; NaN from maths on undefined (positions become NaN and nothing is drawn); a "
    "canvas sized 0x0, never resized, or not scaled for devicePixelRatio; things drawn in the wrong order (the "
    "background painted over the sprites) or off-screen; a promise that rejects with no catch; strings compared with "
    "numbers ('10' < '9'); `this` lost in a callback (use an arrow function); a let/var captured wrongly by closures; "
    "two functions with the same name (only the LAST one runs); touch events that never reach the canvas because an "
    "overlay element covers it.\n"
    "- A JavaScript app (one .js file) starts with a page holding only <div id=\"app\"> and <canvas id=\"canvas\">: "
    "every other element must be created by the code before anything uses it, and its CSS goes in a <style> element "
    "the code adds. In an HTML app the ids a script uses must exist in the markup, a script placed above the elements "
    "it uses must wait for DOMContentLoaded, and one unclosed tag or quote can swallow the rest of the page.\n"
    "- When fixing: change the code that causes the problem, keep everything else working, and make sure the fixed "
    "code is really reached when the app runs."
)

_FN_HEADS = (
    re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\("),
    re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)"),
    re.compile(r"^\s*([A-Za-z_$][\w$.]*)\s*=\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>)"),
    re.compile(r"^\s*([A-Za-z_$][\w$]*)\s*:\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>)"),
    re.compile(r"^\s*(?:static\s+)?(?:async\s+)?(?:get\s+|set\s+)?([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{"),
)
_NOT_FN = {"if", "for", "while", "switch", "catch", "function", "return", "with", "else", "do", "try"}


def _skeleton(code: str) -> str:
    """The code with strings, templates, comments and regexes blanked (newlines kept), so braces inside them don't count."""
    try:
        from .appbuilder import _js_scan

        sk = _js_scan(code)[1]
        return sk if len(sk) == len(code) else code
    except Exception:
        return code


def enclosing_function(code: str, line: int, _sk: Optional[str] = None) -> str:
    """The name of the function or method that 1-based `line` is inside ('' at the top level or when unsure)."""
    lines = code.split("\n")
    if not 1 <= line <= len(lines):
        return ""
    sk_lines = (_sk if _sk is not None else _skeleton(code)).split("\n")
    if len(sk_lines) != len(lines):
        sk_lines = lines
    depth = 0
    for j in range(line - 1, max(-1, line - 600), -1):
        s = sk_lines[j]
        if j == line - 1:
            depth += s.count("{") - s.count("}")
            if depth < 0:
                depth = 0
        else:
            depth += s.count("{") - s.count("}")
        for rx in _FN_HEADS:
            m = rx.match(lines[j])
            if m and m.group(1).split(".")[-1] not in _NOT_FN:
                # the header's own line opens the body: a positive depth means `line` is still inside it
                if depth > 0 or j == line - 1:
                    return m.group(1)
                break
    return ""


def source_line(code: str, line: int) -> str:
    lines = (code or "").split("\n")
    return lines[line - 1].strip()[:160] if 1 <= line <= len(lines) else ""


def describe(message: str, file: str, line: int, text: str, stack: Optional[List[Dict[str, Any]]] = None,
             files: Optional[Dict[str, str]] = None) -> str:
    """'message - at app.js line 42, in update(): `player.x += vx * dt;` (called from loop line 80)'. `text` is the
    code of `file`; `stack` frames are {"file", "line", "fn"} (innermost first); `files` maps names to code so the
    callers' functions can be named too."""
    where = message.strip()
    if line:
        fn = enclosing_function(text, line) if text else ""
        code = source_line(text, line) if text else ""
        where += f" - at {file or 'the app'} line {line}" + (f", in {fn}()" if fn else "") + (f": `{code}`" if code else "")
    callers = []
    for fr in (stack or [])[1:4]:
        ln = int(fr.get("line") or 0)
        if not ln:
            continue
        src = (files or {}).get(fr.get("file") or "", "") if files else ""
        name = fr.get("fn") or (enclosing_function(src, ln) if src else "") or "top level"
        callers.append(f"{name} line {ln}" + (f" of {fr['file']}" if fr.get("file") and fr.get("file") != file else ""))
    if callers:
        where += " (called from " + " <- ".join(callers) + ")"
    return where[:600]
