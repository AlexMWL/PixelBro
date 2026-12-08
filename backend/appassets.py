"""
Each PixelOS app's own container (2026-11-30, the user's spec): the assets and database files an app uses, kept on the
server next to the app and removed with it.

  library/pixelos/assets/<app_id>/
      <name>.png|.jpg|.webp   pictures the coding model asked the image model for (backgrounds, icons, characters...)
      <name>.json|.txt|.csv   data files the coding model wrote (levels, word lists, item tables...)
      app-icon.png            the app's own icon (2026-12-03): drawn when PixelBro builds it, or on request from
                              App details; shown on the desktop, the dock and the Start menu (APP_ICON)
      _meta.json              what each file is (kind, prompt, size, when)
  table pixelos_app_data      the app's own database while it runs: PixelOS.db.get/set/remove/keys, per person by
                              default or shared by the household ({shared: true}); JSON values, with quotas.

Apps reach their container only through their page's network token (backend/pixelnet.py): pictures with the relative
path assets/<name> (the page's bridge points it at /api/v1/pixelos/net/<token>/asset/<name>), data files with
fetch('assets/<name>'), the database through the PixelOS window's relay. Offline copies carry their assets inline.

Asset generation: the builder (backend/appbuilder.py) and the editor (backend/appeditor.py) plan the assets an app
needs; each picture is drawn by PixelBro's image model (the Legion when it's free, else the Mac), sized for its use, and
characters/icons/items get their plain background cut away so they can sit on top of anything.
"""
import asyncio
import io
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .database import get_conn

MAX_FILES = 40
MAX_APP_BYTES = 20_000_000
MAX_DATA_BYTES = 1_000_000
MAX_IMAGE_SIDE = 1024
MAX_GENERATE = 6                       # pictures one build or change may ask for
DB_VALUE_MAX = 64_000
DB_SCOPE_MAX = 1_000_000               # per app per person (or the shared store)
DB_KEYS_MAX = 2000
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}\.(png|jpg|jpeg|webp|json|txt|csv|js|css)$")
IMAGE_EXT = {"png", "jpg", "jpeg", "webp"}
CODE_EXT = {"js", "css"}               # the app's own code files: application files like its main file (scanned, edited, versioned)
MAX_CODE_BYTES = 1_000_000             # one code file
MAX_CODE_FILES = 20
MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp", "json": "application/json",
        "txt": "text/plain; charset=utf-8", "csv": "text/csv; charset=utf-8", "js": "text/javascript; charset=utf-8",
        "css": "text/css; charset=utf-8"}
KINDS = ("background", "character", "icon", "item", "texture", "tile", "picture", "appicon")
APP_ICON = "app-icon.png"              # the app's own icon in its container (planned files may not use this name)
APP_ICON_SIZE = 256
CUTOUT_KINDS = {"character", "icon", "item"}

_ready = False


class AssetError(Exception):
    pass


def _root() -> Path:
    from . import pixelos

    return pixelos.APPS_DIR / "assets"


def container(key: str) -> Path:
    """The folder for an app (or, during a build, its build id)."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,60}", key or ""):
        raise AssetError("bad container")
    base = os.path.abspath(str(_root()))
    full = os.path.normpath(os.path.join(base, key))
    if not full.startswith(base + os.sep):
        raise AssetError("bad container")
    d = Path(full)
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def clean_name(name: str) -> str:
    n = re.sub(r"[^a-z0-9_.-]+", "-", (name or "").strip().lower()).strip("-.")
    n = n.replace("jpeg", "jpg") if n.endswith(".jpeg") else n
    if not NAME_RE.match(n):
        raise AssetError(f"bad asset name {name!r} (use letters, digits, - and _, ending .png .jpg .webp .json .txt or .csv)")
    return n


def _meta(d: Path) -> Dict[str, Any]:
    try:
        return json.loads((d / "_meta.json").read_text())
    except (OSError, ValueError):
        return {}


def _save_meta(d: Path, meta: Dict[str, Any]) -> None:
    (d / "_meta.json").write_text(json.dumps(meta))


def list_assets(key: str) -> List[Dict[str, Any]]:
    d = _root() / key
    if not d.is_dir():
        return []
    meta = _meta(d)
    out = []
    for f in sorted(d.iterdir()):
        if f.name.startswith("_") or not f.is_file() or not NAME_RE.match(f.name):
            continue
        m = meta.get(f.name, {})
        ext = f.suffix[1:].lower()
        out.append({"name": f.name, "size": f.stat().st_size,
                    "kind": "code" if ext in CODE_EXT else m.get("kind", "data" if ext not in IMAGE_EXT else "picture"),
                    "prompt": m.get("prompt", ""), "width": m.get("width", 0), "height": m.get("height", 0), "at": m.get("at", f.stat().st_mtime)})
    return out


def describe(key: str) -> str:
    """The container's files for a model prompt."""
    items = list_assets(key)
    if not items:
        return "(no files yet)"
    return "\n".join(f"- assets/{a['name']} ({a['kind']}" + (f", {a['width']}x{a['height']}" if a["width"] else "")
                     + f", {a['size'] // 1024 + 1} KB)" + (f": {a['prompt'][:100]}" if a["prompt"] else "") for a in items)


def read(key: str, name: str) -> Optional[bytes]:
    try:
        n = clean_name(name)
    except AssetError:
        return None
    f = _root() / key / n
    return f.read_bytes() if f.is_file() else None


def mime(name: str) -> str:
    return MIME.get(name.rsplit(".", 1)[-1].lower(), "application/octet-stream")


def _room(d: Path, name: str, size: int) -> None:
    files = [f for f in d.iterdir() if f.is_file() and not f.name.startswith("_")]
    used = sum(f.stat().st_size for f in files if f.name != name)
    if len([f for f in files if f.name != name]) >= MAX_FILES:
        raise AssetError(f"the app already has {MAX_FILES} files")
    if used + size > MAX_APP_BYTES:
        raise AssetError("the app's files would be over 20 MB")


def save_data(key: str, name: str, text: str, about: str = "") -> Dict[str, Any]:
    """A data file the coding model wrote (JSON is checked and stored compactly)."""
    n = clean_name(name)
    if n.rsplit(".", 1)[-1] in IMAGE_EXT | CODE_EXT:
        raise AssetError("data files are .json, .txt or .csv")
    if n.endswith(".json"):
        try:
            text = json.dumps(json.loads(text), separators=(",", ":"), ensure_ascii=False)
        except ValueError as exc:
            raise AssetError(f"{n} isn't valid JSON ({exc})")
    raw = text.encode("utf-8")
    if len(raw) > MAX_DATA_BYTES:
        raise AssetError(f"{n} is over 1 MB")
    d = container(key)
    _room(d, n, len(raw))
    (d / n).write_bytes(raw)
    meta = _meta(d)
    meta[n] = {"kind": "data", "prompt": about[:200], "at": time.time()}
    _save_meta(d, meta)
    return {"name": n, "size": len(raw)}


def code_files(key: str) -> Dict[str, str]:
    """The app's own .js / .css code files: name -> text (in name order)."""
    d = _root() / key
    if not d.is_dir():
        return {}
    return {f.name: f.read_text(encoding="utf-8", errors="replace") for f in sorted(d.iterdir())
            if f.is_file() and NAME_RE.match(f.name) and f.suffix[1:].lower() in CODE_EXT}


def write_code(key: str, files: Dict[str, Optional[str]]) -> None:
    """Writes (or, for None, removes) code files; the caller has checked them (they're application code)."""
    d = container(key)
    meta = _meta(d)
    for name, text in files.items():
        n = clean_name(name)
        if n.rsplit(".", 1)[-1] not in CODE_EXT:
            raise AssetError(f"{n} isn't a code file (.js or .css)")
        if text is None:
            (d / n).unlink(missing_ok=True)
            meta.pop(n, None)
            continue
        raw = text.replace("\x00", "").encode("utf-8")
        if len(raw) > MAX_CODE_BYTES:
            raise AssetError(f"{n} is over 1 MB")
        (d / n).write_bytes(raw)
        meta[n] = {"kind": "code", "at": time.time()}
    if len([f for f in d.iterdir() if f.suffix[1:].lower() in CODE_EXT]) > MAX_CODE_FILES:
        raise AssetError(f"an app can have at most {MAX_CODE_FILES} code files")
    _save_meta(d, meta)


def delete_container(key: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,60}", key or ""):
        return
    base = os.path.abspath(str(_root()))
    target = os.path.normpath(os.path.join(base, key))
    if not target.startswith(base + os.sep):
        return
    shutil.rmtree(target, ignore_errors=True)


def adopt(build_key: str, app_id: str) -> None:
    """A build's files become the new app's container."""
    src = _root() / build_key
    if not src.is_dir():
        return
    dst = _root() / app_id
    if dst.exists():
        for f in src.iterdir():
            shutil.move(str(f), str(dst / f.name))
        shutil.rmtree(src, ignore_errors=True)
    else:
        src.rename(dst)


def commit_staged(app_id: str, stage_key: str) -> List[str]:
    """Pictures made during a change (staged so a failed change leaves the app's files alone) join the container."""
    src = _root() / stage_key
    if not src.is_dir():
        return []
    dst = container(app_id)
    meta, smeta, moved = _meta(dst), _meta(src), []
    for f in src.iterdir():
        if f.name.startswith("_"):
            continue
        shutil.move(str(f), str(dst / f.name))
        meta[f.name] = smeta.get(f.name, {})
        moved.append(f.name)
    _save_meta(dst, meta)
    shutil.rmtree(src, ignore_errors=True)
    return moved


# ------------------------------------------------------------------ pictures
def _cutout(im):
    """Makes a plain background transparent: flood-fills from the edges over colours close to the corners'."""
    from PIL import Image, ImageFilter

    im = im.convert("RGBA")
    w, h = im.size
    px = im.load()
    corners = [px[0, 0], px[w - 1, 0], px[0, h - 1], px[w - 1, h - 1]]
    bg = tuple(sorted(c[i] for c in corners)[1] for i in range(3))  # a robust corner colour

    def near(c, tol=46):
        return abs(c[0] - bg[0]) + abs(c[1] - bg[1]) + abs(c[2] - bg[2]) <= tol

    mask = Image.new("L", (w, h), 0)
    mp = mask.load()
    stack = [(x, y) for x in range(w) for y in (0, h - 1)] + [(x, y) for y in range(h) for x in (0, w - 1)]
    seen = bytearray(w * h)
    while stack:
        x, y = stack.pop()
        i = y * w + x
        if seen[i]:
            continue
        seen[i] = 1
        if not near(px[x, y]):
            continue
        mp[x, y] = 255
        if x > 0: stack.append((x - 1, y))
        if x < w - 1: stack.append((x + 1, y))
        if y > 0: stack.append((x, y - 1))
        if y < h - 1: stack.append((x, y + 1))
    mask = mask.filter(ImageFilter.GaussianBlur(1.2))
    alpha = Image.eval(mask, lambda v: 255 - v)
    im.putalpha(alpha)
    return im


def _gen_size(w: int, h: int) -> tuple:
    """What the image model draws for a wanted size: about 768 px on the short side, multiples of 64."""
    ratio = max(0.4, min(2.5, w / max(1, h)))
    if ratio >= 1:
        gh, gw = 768, int(768 * ratio)
    else:
        gw, gh = 768, int(768 / ratio)
    return min(1344, gw // 64 * 64), min(1344, gh // 64 * 64)


_STYLE = {
    "background": ("{p}, game background art, wide scene, no characters, no text, no letters, rich detail", False),
    "texture": ("{p}, seamless tileable texture, flat even lighting, top-down, no text", False),
    "tile": ("{p}, single game tile, top-down, flat even lighting, no text", False),
    "picture": ("{p}, highly detailed, no text", False),
    "character": ("{p}, single character, full body, centered, plain solid white background, no shadow, no text, game sprite art", True),
    "icon": ("{p}, single simple icon, centered, bold shapes, plain solid white background, no text, no letters", True),
    "item": ("{p}, single game item, centered, plain solid white background, no shadow, no text, game asset art", True),
    # an app's own icon fills its square (the phone rounds the corners), so nothing is cut away
    "appicon": ("app icon artwork of {p}, one bold simple symbol in the middle, smooth vivid gradient background filling "
                "the whole square, soft glossy lighting, clean modern vector style, no text, no letters, no border", False),
}


async def generate_picture(key: str, name: str, prompt: str, kind: str = "picture", width: int = 512, height: int = 512,
                           style: str = "", on_stage: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]:
    """Draws one picture for an app's container with PixelBro's image model and stores it at the asked size."""
    from PIL import Image

    from . import studio
    from .database import GENERATED_DIR

    n = clean_name(name)
    ext = n.rsplit(".", 1)[-1]
    if ext not in IMAGE_EXT:
        raise AssetError(f"{n}: pictures are .png, .jpg or .webp")
    kind = kind if kind in KINDS else "picture"
    w = max(16, min(MAX_IMAGE_SIDE, int(width or 512)))
    h = max(16, min(MAX_IMAGE_SIDE, int(height or 512)))
    template, cutout = _STYLE[kind]
    if cutout and ext != "png":
        n, ext = n.rsplit(".", 1)[0] + ".png", "png"   # transparency needs PNG
    full = template.format(p=re.sub(r"\s+", " ", prompt).strip()[:500]) + (f", {style[:200]}" if style else "")
    negative = "text, letters, words, watermark, signature, blurry, low quality, deformed, frame, border"
    if kind == "appicon":   # shown on everyone's desktop
        negative += ", nsfw, nudity, photo, cluttered, tiny details, rounded corners, white edges"
    gw, gh = _gen_size(w, h)
    slot = {**studio._image_slot(), "refine_size": 0, "seed": -1, "width": gw, "height": gh}
    if on_stage:
        r = on_stage(f"Drawing assets/{n}")
        if asyncio.iscoroutine(r):
            await r
    res, where = await studio._legion_first(
        "diffusion", str(slot.get("model_id") or ""),
        lambda: studio._rt.generate_image(slot, full, negative, remote=True),
        "Drawing art for a PixelOS app", lambda: studio._rt.generate_image(slot, full, negative))
    if not res.get("ok"):
        raise AssetError(f"the image model couldn't draw {n}: {str(res.get('error') or 'it failed')[:160]}")
    png = studio._take_file(res.get("output_path", ""), GENERATED_DIR)

    def finish() -> bytes:
        with Image.open(io.BytesIO(png)) as im:
            im = _cutout(im) if cutout else im.convert("RGB")
            if cutout:   # trim to the subject, then fit inside the asked box
                box = im.getbbox()
                if box:
                    im = im.crop(box)
                im.thumbnail((w, h), Image.LANCZOS)
                canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                canvas.paste(im, ((w - im.width) // 2, (h - im.height) // 2), im)
                im = canvas
            else:        # cover the asked size
                scale = max(w / im.width, h / im.height)
                im = im.resize((max(w, int(im.width * scale + 0.5)), max(h, int(im.height * scale + 0.5))), Image.LANCZOS)
                left, top = (im.width - w) // 2, (im.height - h) // 2
                im = im.crop((left, top, left + w, top + h))
            buf = io.BytesIO()
            if ext == "png":
                im.save(buf, format="PNG", optimize=True)
            elif ext == "webp":
                im.save(buf, format="WEBP", quality=86)
            else:
                im.convert("RGB").save(buf, format="JPEG", quality=88)
            return buf.getvalue()

    data = await asyncio.to_thread(finish)
    d = container(key)
    _room(d, n, len(data))
    (d / n).write_bytes(data)
    meta = _meta(d)
    meta[n] = {"kind": kind, "prompt": prompt[:300], "width": w, "height": h, "at": time.time(), "where": where}
    _save_meta(d, meta)
    print(f"[appassets] {key}: drew {n} ({kind} {w}x{h}, {len(data) // 1024} KB) on the {where}", flush=True)
    return {"name": n, "size": len(data), "kind": kind, "width": w, "height": h}


def icon_url(key: str) -> str:
    """Where the phone gets the app's icon ('' when it has none); the ?v= part changes whenever it's redrawn."""
    try:
        st = (_root() / key / APP_ICON).stat()
    except (OSError, ValueError):
        return ""
    return f"/api/v1/pixelos/apps/{key}/icon?v={int(st.st_mtime)}"


async def make_app_icon(key: str, about: str, on_stage: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]:
    """Draws the app's own icon (APP_ICON, a 256 px square) from a short description of what it should show."""
    about = re.sub(r"\s+", " ", about or "").strip()[:300] or "a playful app"
    return await generate_picture(key, APP_ICON, about, "appicon", APP_ICON_SIZE, APP_ICON_SIZE, on_stage=on_stage)


def plan_items(plan: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """The pictures and data files a builder/editor plan asks for, checked and capped."""
    pics, data, seen = [], [], set()
    for a in (plan.get("assets") or [])[:MAX_GENERATE * 2] if isinstance(plan, dict) else []:
        if not isinstance(a, dict) or not str(a.get("prompt") or "").strip():
            continue
        try:
            n = clean_name(str(a.get("name") or ""))
        except AssetError:
            continue
        if n.rsplit(".", 1)[-1] not in IMAGE_EXT or n in seen or n == APP_ICON:
            continue
        seen.add(n)
        try:
            w, h = int(a.get("width") or 512), int(a.get("height") or 512)
        except (TypeError, ValueError):
            w, h = 512, 512
        pics.append({"name": n, "prompt": str(a["prompt"])[:500], "kind": str(a.get("kind") or "picture").lower(), "width": w, "height": h})
    for a in (plan.get("data") or [])[:8] if isinstance(plan, dict) else []:
        if not isinstance(a, dict) or not str(a.get("about") or a.get("what") or "").strip():
            continue
        try:
            n = clean_name(str(a.get("name") or ""))
        except AssetError:
            continue
        if n.rsplit(".", 1)[-1] in IMAGE_EXT | CODE_EXT or n in seen:   # code files are the app itself, not data
            continue
        seen.add(n)
        data.append({"name": n, "about": str(a.get("about") or a.get("what"))[:600]})
    return {"pictures": pics[:MAX_GENERATE], "data": data}


async def make_planned(key: str, items: Dict[str, List[Dict[str, Any]]], coder: Any, context: str,
                       on_stage: Optional[Callable[[str], Any]] = None) -> Dict[str, List[str]]:
    """Draws the planned pictures (the coder steps aside first: the image model needs the memory) and has the coding
    model write the planned data files. Returns {"made": [...], "failed": ["name: why"]}."""
    made, failed = [], []
    if items["pictures"] and coder is not None:
        await coder.close()
    for p in items["pictures"]:
        try:
            r = await generate_picture(key, p["name"], p["prompt"], p["kind"], p["width"], p["height"], on_stage=on_stage)
            made.append(r["name"])
        except Exception as exc:
            failed.append(f"{p['name']}: {str(exc)[:120]}")
    for dfile in items["data"]:
        if on_stage:
            r = on_stage(f"Writing assets/{dfile['name']}")
            if asyncio.iscoroutine(r):
                await r
        ext = dfile["name"].rsplit(".", 1)[-1]
        ask = (f"{context}\n\nWrite the data file assets/{dfile['name']} for this app: {dfile['about']}\n"
               f"Answer with the complete file content ({'valid JSON' if ext == 'json' else ext.upper()} only) in one fenced code block.")
        err = ""
        for _ in range(2):
            try:
                from .appbuilder import _block_text

                raw = await coder.ask(DATA_SYSTEM, ask + (f"\n\n(Last time: {err}. Fix it.)" if err else ""), 3500)
                save_data(key, dfile["name"], _block_text(raw), dfile["about"])
                made.append(dfile["name"])
                err = ""
                break
            except AssetError as exc:
                err = str(exc)
            except Exception as exc:
                err = str(exc)[:120]
                break
        if err:
            failed.append(f"{dfile['name']}: {err[:120]}")
    return {"made": made, "failed": failed}


DATA_SYSTEM = ("You write data files for a small web app (levels, maps, word lists, item tables, dialogue, settings). "
               "Write exactly what is asked, complete, with no comments inside JSON. Answer with the file in one fenced code block.")


# ------------------------------------------------------------------ the app's database (PixelOS.db)
def _ensure() -> None:
    global _ready
    if _ready:
        return
    conn = get_conn()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS pixelos_app_data (
            app_id TEXT NOT NULL,
            owner TEXT NOT NULL,          -- a profile id, or '*' for the household-shared store
            key TEXT NOT NULL,
            value TEXT NOT NULL,
            at REAL NOT NULL,
            PRIMARY KEY (app_id, owner, key)
        );
        """
    )
    conn.commit()
    conn.close()
    _ready = True


def db_op(app_id: str, profile_id: str, op: str, key: str = "", value: Any = None, shared: bool = False) -> Dict[str, Any]:
    """One database operation for a running app: get / set / remove / keys. Values are JSON."""
    _ensure()
    owner = "*" if shared else (profile_id or "guest")
    key = str(key or "")[:120]
    conn = get_conn()
    try:
        if op == "keys":
            rows = conn.execute("SELECT key FROM pixelos_app_data WHERE app_id = ? AND owner = ? ORDER BY key LIMIT ?",
                                (app_id, owner, DB_KEYS_MAX)).fetchall()
            return {"ok": True, "keys": [r["key"] for r in rows]}
        if not key:
            raise AssetError("a key is needed")
        if op == "get":
            r = conn.execute("SELECT value FROM pixelos_app_data WHERE app_id = ? AND owner = ? AND key = ?", (app_id, owner, key)).fetchone()
            return {"ok": True, "value": json.loads(r["value"]) if r else None}
        if op == "remove":
            conn.execute("DELETE FROM pixelos_app_data WHERE app_id = ? AND owner = ? AND key = ?", (app_id, owner, key))
            conn.commit()
            return {"ok": True}
        if op == "set":
            text = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
            if len(text.encode("utf-8")) > DB_VALUE_MAX:
                raise AssetError("that value is over 64 KB")
            row = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(value)), 0) AS used FROM pixelos_app_data "
                               "WHERE app_id = ? AND owner = ? AND key != ?", (app_id, owner, key)).fetchone()
            if row["n"] >= DB_KEYS_MAX or row["used"] + len(text) > DB_SCOPE_MAX:
                raise AssetError("the app's database is full (1 MB)")
            conn.execute("INSERT INTO pixelos_app_data (app_id, owner, key, value, at) VALUES (?, ?, ?, ?, ?) "
                         "ON CONFLICT(app_id, owner, key) DO UPDATE SET value = excluded.value, at = excluded.at",
                         (app_id, owner, key, text, time.time()))
            conn.commit()
            return {"ok": True}
        raise AssetError("unknown operation")
    finally:
        conn.close()


def db_usage(app_id: str) -> Dict[str, Any]:
    _ensure()
    conn = get_conn()
    r = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(value)), 0) AS used, COUNT(DISTINCT owner) AS owners "
                     "FROM pixelos_app_data WHERE app_id = ?", (app_id,)).fetchone()
    conn.close()
    return {"keys": r["n"], "bytes": r["used"], "people": r["owners"]}


def drop_db(app_id: str) -> None:
    _ensure()
    conn = get_conn()
    conn.execute("DELETE FROM pixelos_app_data WHERE app_id = ?", (app_id,))
    conn.commit()
    conn.close()


def inline_map(app_id: str, limit: int = 8_000_000) -> Dict[str, str]:
    """name -> data: URI for an offline copy (as many as fit in `limit`)."""
    import base64

    out, used = {}, 0
    for a in list_assets(app_id):
        if a["kind"] == "code":   # code files are written into the page itself
            continue
        data = read(app_id, a["name"]) or b""
        if used + len(data) * 4 // 3 > limit:
            continue
        out[a["name"]] = f"data:{mime(a['name']).split(';')[0]};base64,{base64.b64encode(data).decode()}"
        used += len(out[a["name"]])
    return out
