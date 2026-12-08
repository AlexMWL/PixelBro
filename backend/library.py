"""
The file library: everything people upload (pictures, documents, scripts, videos) and every document or script
PixelBro writes, plus the search index the chat uses to answer from them (retrieval-augmented generation).

Files live in library/files/<file_id> (outside static/, served only through the API to people allowed to see
them). Text is pulled out of each file, split into overlapping chunks and indexed with SQLite FTS5, whose BM25
ranking and word stemming find the passages a question is about without an embedding model. Pictures and videos
are described by the main model's vision, and that description is what gets indexed.

Who sees a file: the person who uploaded it (or whose chat PixelBro wrote it in) and the Host.
"""

import asyncio
import base64
import json
import math
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .database import get_conn

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LIBRARY_DIR = PROJECT_ROOT / "library"
FILES_DIR = LIBRARY_DIR / "files"
TOOLS_DIR = LIBRARY_DIR / ".bin"
PDF_TOOL_SRC = Path(__file__).resolve().parent / "tools" / "pdftext.swift"

UPLOAD_MAX_BYTES = 500 * 1024 * 1024  # videos; other kinds have smaller limits below
KIND_MAX_BYTES = {"image": 25 * 1024**2, "document": 60 * 1024**2, "script": 5 * 1024**2, "video": UPLOAD_MAX_BYTES}
TEXT_MAX_CHARS = 2_000_000
CHUNK_CHARS = 900
CHUNK_OVERLAP = 150

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
SCRIPT_EXT = {
    ".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".sh", ".zsh", ".bash", ".swift", ".rb", ".go", ".rs", ".java", ".kt",
    ".c", ".h", ".cpp", ".hpp", ".cs", ".php", ".pl", ".lua", ".r", ".sql", ".css", ".scss", ".ps1", ".bat",
}
TEXT_DOC_EXT = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".yaml", ".yml", ".toml", ".ini", ".xml", ".log", ".html", ".htm"}
RICH_DOC_EXT = {".docx", ".doc", ".rtf", ".rtfd", ".odt", ".pages", ".wordml", ".webarchive"}  # via macOS textutil
PDF_EXT = {".pdf"}
DOCUMENT_EXT = TEXT_DOC_EXT | RICH_DOC_EXT | PDF_EXT
# What PixelBro may write: plain-text formats only
CREATABLE_EXT = TEXT_DOC_EXT | SCRIPT_EXT

_FILE_ID_RE = re.compile(r"^f_[0-9a-f]{16}\.[a-z0-9]{1,10}$")
_STOPWORDS = set(
    "a an and are as at be been but by can could did do does for from had has have he her his how i if in into is it its "
    "just me my no not of on or our please she so than that the their them then there these they this those to too us was "
    "we were what when where which who why will with would you your about tell give show explain describe file files "
    "document documents doc upload uploaded".split()
)

_ready = False


def media_for(filename: str) -> Optional[str]:
    ext = Path(filename).suffix.lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext in VIDEO_EXT:
        return "video"
    if ext in SCRIPT_EXT:
        return "script"
    if ext in DOCUMENT_EXT:
        return "document"
    return None


def safe_filename(name: str, default: str = "document.md") -> str:
    base = Path((name or "").replace("\\", "/")).name.strip()
    base = re.sub(r"[^A-Za-z0-9._ \-()]+", "_", base).strip(" .")[:100]
    return base or default


def _ensure() -> None:
    global _ready
    if _ready:
        return
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(LIBRARY_DIR, 0o700)
    except OSError:
        pass
    conn = get_conn()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS library_files (
            file_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,              -- 'upload' (someone added it) or 'pixelbro' (PixelBro wrote it)
            media TEXT NOT NULL,               -- image | video | document | script
            filename TEXT NOT NULL,
            mime TEXT DEFAULT '',
            size_bytes INTEGER DEFAULT 0,
            chat_id TEXT DEFAULT '',
            profile_id TEXT DEFAULT '',
            status TEXT DEFAULT 'processing',  -- processing | ready | error
            error TEXT DEFAULT '',
            description TEXT DEFAULT '',       -- vision description (pictures, videos) or a short summary
            text_chars INTEGER DEFAULT 0,
            duration_sec REAL DEFAULT 0,
            created_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_library_profile ON library_files (profile_id, created_at);
        CREATE VIRTUAL TABLE IF NOT EXISTS library_fts USING fts5(
            text, file_id UNINDEXED, idx UNINDEXED, tokenize = 'porter unicode61'
        );
        """
    )
    conn.commit()
    conn.close()
    _ready = True


# ---------------------------------------------------------------- records & access

def _row(r: Any) -> Dict[str, Any]:
    d = dict(r)
    d["url"] = f"/api/v1/library/{d['file_id']}/content"
    d["poster_url"] = f"/api/v1/library/{d['file_id']}/poster" if d["media"] == "video" else ""
    return d


def get_file(file_id: str) -> Optional[Dict[str, Any]]:
    _ensure()
    if not _FILE_ID_RE.fullmatch(file_id or ""):
        return None
    conn = get_conn()
    r = conn.execute("SELECT * FROM library_files WHERE file_id = ?", (file_id,)).fetchone()
    conn.close()
    return _row(r) if r else None


def can_view(f: Optional[Dict[str, Any]], profile_id: str, is_host: bool) -> bool:
    return bool(f) and (is_host or (f.get("profile_id") or "") == (profile_id or ""))


def list_files(profile_id: str, is_host: bool, source: Optional[str] = None) -> List[Dict[str, Any]]:
    _ensure()
    conn = get_conn()
    q, args = "SELECT * FROM library_files", []
    clauses = []
    if not is_host:
        clauses.append("profile_id = ?")
        args.append(profile_id or "")
    if source:
        clauses.append("source = ?")
        args.append(source)
    if clauses:
        q += " WHERE " + " AND ".join(clauses)
    rows = conn.execute(q + " ORDER BY created_at DESC LIMIT 500", args).fetchall()
    conn.close()
    return [_row(r) for r in rows]


def file_path(f: Dict[str, Any]) -> Path:
    return FILES_DIR / f["file_id"]


def poster_path(f: Dict[str, Any]) -> Path:
    return FILES_DIR / (f["file_id"] + ".jpg")


_ALLOWED_EXT_MAP = {e.lstrip("."): e.lstrip(".") for e in (IMAGE_EXT | VIDEO_EXT | SCRIPT_EXT | DOCUMENT_EXT)}


def _new_id(filename: str) -> str:
    raw_ext = (Path(filename).suffix.lower().lstrip(".") or "bin")[:10]
    ext = _ALLOWED_EXT_MAP.get(raw_ext, "bin")
    return f"f_{secrets.token_hex(8)}.{ext}"


def _insert(file_id: str, source: str, media: str, filename: str, size: int, chat_id: str, profile_id: str, status: str) -> None:
    conn = get_conn()
    conn.execute(
        "INSERT INTO library_files (file_id, source, media, filename, mime, size_bytes, chat_id, profile_id, status, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (file_id, source, media, filename, mimetypes.guess_type(filename)[0] or "", size, chat_id or "", profile_id or "", status, time.time()),
    )
    conn.commit()
    conn.close()


def _update(file_id: str, **fields: Any) -> None:
    if not fields:
        return
    conn = get_conn()
    conn.execute(
        f"UPDATE library_files SET {', '.join(f'{k} = ?' for k in fields)} WHERE file_id = ?",
        (*fields.values(), file_id),
    )
    conn.commit()
    conn.close()


def device_text_path(f: Dict[str, Any]) -> Path:
    return FILES_DIR / (f["file_id"] + ".text.txt")


def save_device_text(file_id: str, text: str) -> None:
    """Text read off a picture on a phone (the iPhone app's OCR), kept beside the file and indexed with it."""
    f = get_file(file_id)
    text = (text or "").strip()
    if not f or not text:
        return
    path = device_text_path(f)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(text[:20000])


def device_text(f: Dict[str, Any]) -> str:
    try:
        return device_text_path(f).read_text(encoding="utf-8")
    except OSError:
        return ""


async def _phone_ocr(f: Dict[str, Any]) -> str:
    """Asks one of the owner's own phones (the PixelBro app, while open) to read the text in a picture."""
    from . import phone

    owner = f.get("profile_id") or ""
    if not owner or not phone.available("ocr", owner):
        return ""
    try:
        jpeg = base64.b64decode(await asyncio.to_thread(image_b64, file_path(f), 2048))
        res = await phone.run("ocr", owner, {"filename": f.get("filename", "")}, jpeg, "image/jpeg", timeout=60)
    except phone.PhoneError:
        return ""
    text = (res.get("text") or "").strip() if res.get("ok") else ""
    if text:
        save_device_text(f["file_id"], text)
    return text


def delete_file(file_id: str) -> bool:
    f = get_file(file_id)
    if not f:
        return False
    for p in (file_path(f), poster_path(f), device_text_path(f)):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
    conn = get_conn()
    conn.execute("DELETE FROM library_fts WHERE file_id = ?", (file_id,))
    conn.execute("DELETE FROM library_files WHERE file_id = ?", (file_id,))
    conn.commit()
    conn.close()
    return True


# ---------------------------------------------------------------- adding files

def store_upload(tmp_path: Path, filename: str, size: int, chat_id: str, profile_id: str) -> Dict[str, Any]:
    """Moves an uploaded temp file into the library. Raises ValueError for unsupported or oversized files."""
    _ensure()
    filename = safe_filename(filename, "upload")
    media = media_for(filename)
    if not media:
        raise ValueError("That file type isn't supported. Upload a picture, video, document (PDF, Word, text) or script.")
    if size > KIND_MAX_BYTES[media]:
        raise ValueError(f"That {media} is too big (limit {KIND_MAX_BYTES[media] // 1024**2} MB).")
    file_id = _new_id(filename)
    base = os.path.abspath(str(FILES_DIR))
    dest = os.path.normpath(os.path.join(base, file_id))
    if not dest.startswith(base + os.sep):
        raise ValueError("Invalid library file path.")
    shutil.move(str(tmp_path), dest)
    os.chmod(dest, 0o600)
    _insert(file_id, "upload", media, filename, size, chat_id, profile_id, "processing")
    return get_file(file_id)  # type: ignore[return-value]


def create_document(filename: str, content: str, chat_id: str, profile_id: str) -> Optional[Dict[str, Any]]:
    """Saves a document or script PixelBro wrote and indexes it. None if the name or content isn't allowed."""
    _ensure()
    filename = safe_filename(filename, "document.md")
    ext = Path(filename).suffix.lower()
    if ext not in CREATABLE_EXT:
        filename = (Path(filename).stem or "document") + ".md"
    content = (content or "").strip("\n")
    if not content.strip() or len(content) > 400_000:
        return None
    file_id = _new_id(filename)
    base = os.path.abspath(str(FILES_DIR))
    dest = os.path.normpath(os.path.join(base, file_id))
    if not dest.startswith(base + os.sep):
        return None
    data = (content + "\n").encode("utf-8")
    Path(dest).write_bytes(data)
    os.chmod(dest, 0o600)
    _insert(file_id, "pixelbro", media_for(filename) or "document", filename, len(data), chat_id, profile_id, "ready")
    _index_text(file_id, filename, content)
    return get_file(file_id)


# ---------------------------------------------------------------- text extraction

def _pdf_tool() -> Optional[Path]:
    """A tiny PDFKit command-line tool, compiled once with the system Swift compiler (no extra Python package)."""
    exe = TOOLS_DIR / "pdftext"
    if exe.exists() and exe.stat().st_mtime >= PDF_TOOL_SRC.stat().st_mtime:
        return exe
    if not shutil.which("swiftc"):
        return None
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["swiftc", "-O", str(PDF_TOOL_SRC), "-o", str(exe)], capture_output=True, timeout=240)
    return exe if r.returncode == 0 and exe.exists() else None


def extract_text(path: Path, filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext in PDF_EXT:
        tool = _pdf_tool()
        if not tool:
            raise RuntimeError("Reading PDFs needs the Swift compiler (Xcode command-line tools).")
        r = subprocess.run([str(tool), str(path)], capture_output=True, timeout=180)
        if r.returncode != 0:
            raise RuntimeError((r.stderr.decode("utf-8", "replace").strip() or "Couldn't read that PDF.")[:300])
        text = r.stdout.decode("utf-8", "replace")
        if not text.strip():
            raise RuntimeError("This PDF has no text layer (it may be a scan).")
        return text[:TEXT_MAX_CHARS]
    if ext in RICH_DOC_EXT:
        if not Path("/usr/bin/textutil").exists():
            raise RuntimeError("Reading this kind of document needs macOS, and this server isn't a Mac.")
        r = subprocess.run(["/usr/bin/textutil", "-convert", "txt", "-stdout", str(path)], capture_output=True, timeout=120)
        if r.returncode != 0:
            raise RuntimeError("Couldn't read that document.")
        return r.stdout.decode("utf-8", "replace")[:TEXT_MAX_CHARS]
    raw = path.read_bytes()[: TEXT_MAX_CHARS * 2]
    text = raw.decode("utf-8", "replace")
    if ext in {".html", ".htm"}:
        text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
    return text[:TEXT_MAX_CHARS]


def chunk_text(text: str) -> List[str]:
    """~900-character chunks that break at paragraph or sentence ends where possible, overlapping by ~150."""
    text = re.sub(r"\r\n?", "\n", text or "").strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    chunks, start, n = [], 0, len(text)
    while start < n:
        end = min(n, start + CHUNK_CHARS)
        if end < n:
            window = text[start:end]
            cut = max(window.rfind("\n\n"), window.rfind("\n"), window.rfind(". "))
            if cut > CHUNK_CHARS * 0.5:
                end = start + cut + 1
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= n:
            break
        start = max(end - CHUNK_OVERLAP, start + 1)
    return chunks


def _index_text(file_id: str, filename: str, text: str) -> None:
    chunks = chunk_text(text)
    conn = get_conn()
    conn.execute("DELETE FROM library_fts WHERE file_id = ?", (file_id,))
    # The file name goes into the first chunk so "the budget spreadsheet" finds budget.csv
    conn.executemany(
        "INSERT INTO library_fts (text, file_id, idx) VALUES (?, ?, ?)",
        [((f"{Path(filename).stem.replace('_', ' ')}\n{c}" if i == 0 else c), file_id, i) for i, c in enumerate(chunks)],
    )
    conn.execute("UPDATE library_files SET text_chars = ? WHERE file_id = ?", (len(text), file_id))
    conn.commit()
    conn.close()


def file_text(f: Dict[str, Any], limit: int = TEXT_MAX_CHARS) -> str:
    """The searchable text of a file: its contents for documents and scripts, the description for media."""
    if f["media"] in ("image", "video"):
        return f.get("description") or ""
    try:
        return extract_text(file_path(f), f["filename"])[:limit]
    except Exception:
        conn = get_conn()
        rows = conn.execute("SELECT text FROM library_fts WHERE file_id = ? ORDER BY CAST(idx AS INTEGER)", (f["file_id"],)).fetchall()
        conn.close()
        return "\n".join(r[0] for r in rows)[:limit]


# ---------------------------------------------------------------- media (vision)

def image_b64(path: Path, max_side: int = 1280) -> str:
    """JPEG base64 for the vision model, downscaled (HEIC and other formats converted with macOS sips)."""
    out = path.with_suffix(".vision.jpg")
    if not Path("/usr/bin/sips").exists():  # not a Mac (the brain on a server): Pillow does the same job
        try:
            import io

            from PIL import Image

            with Image.open(path) as im:
                im = im.convert("RGB")
                im.thumbnail((max_side, max_side))
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=88)
            return base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            return base64.b64encode(path.read_bytes()).decode("ascii")
    try:
        r = subprocess.run(
            ["/usr/bin/sips", "-s", "format", "jpeg", "-Z", str(max_side), str(path), "--out", str(out)],
            capture_output=True, timeout=60,
        )
        if r.returncode == 0 and out.exists():
            return base64.b64encode(out.read_bytes()).decode("ascii")
        return base64.b64encode(path.read_bytes()).decode("ascii")
    finally:
        out.unlink(missing_ok=True)


def video_frames(f: Dict[str, Any], count: int = 4) -> Tuple[float, List[str]]:
    """(duration, base64 JPEG frames spread across the clip). Also writes the first frame as the poster."""
    src = file_path(f)
    duration = 0.0
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(src)],
            capture_output=True, timeout=60,
        )
        duration = float(r.stdout.decode().strip() or 0)
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    frames: List[str] = []
    stamps = [duration * (i + 0.5) / count for i in range(count)] if duration > 0 else [0.0]
    for i, t in enumerate(stamps):
        out = FILES_DIR / f"{f['file_id']}.frame{i}.jpg"
        try:
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(src), "-frames:v", "1", "-vf", "scale=768:-2", str(out)],
                capture_output=True, timeout=120,
            )
            if out.exists():
                if i == 0:
                    shutil.copyfile(out, poster_path(f))
                frames.append(base64.b64encode(out.read_bytes()).decode("ascii"))
        finally:
            out.unlink(missing_ok=True)
    return duration, frames


async def process_upload(file_id: str, runtime_manager: Any, main_cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Pulls text out of a new upload (or describes it, for pictures and videos) and indexes it."""
    f = get_file(file_id)
    if not f:
        return {}
    try:
        if f["media"] in ("document", "script"):
            text = await asyncio.to_thread(extract_text, file_path(f), f["filename"])
            await asyncio.to_thread(_index_text, file_id, f["filename"], text)
            _update(file_id, status="ready", error="")
        elif f["media"] == "image":
            b64 = await asyncio.to_thread(image_b64, file_path(f))
            desc = await _describe(runtime_manager, main_cfg, [b64], f"a picture someone uploaded, named {f['filename']}")
            ocr = device_text(f) or await _phone_ocr(f)
            _update(file_id, status="ready", description=desc,
                    error="" if (desc or ocr) else "Couldn't describe the picture right now.")
            text = "\n\n".join(p for p in (desc, f"Text in the picture:\n{ocr}" if ocr else "") if p)
            if text:
                await asyncio.to_thread(_index_text, file_id, f["filename"], text)
        elif f["media"] == "video":
            duration, frames = await asyncio.to_thread(video_frames, f)
            desc = await _describe(
                runtime_manager, main_cfg, frames,
                f"{len(frames)} frames taken in order from a {duration:.0f}-second video named {f['filename']}; describe what "
                "happens across them",
            ) if frames else ""
            _update(
                file_id, status="ready" if frames else "error", duration_sec=duration, description=desc,
                error="" if frames else "Couldn't read frames from that video.",
            )
            if desc:
                await asyncio.to_thread(_index_text, file_id, f["filename"], desc)
    except Exception as exc:
        _update(file_id, status="error", error=str(exc)[:300])
    return get_file(file_id) or {}


async def _describe(runtime_manager: Any, main_cfg: Dict[str, Any], images: List[str], what: str) -> str:
    if runtime_manager.heavy_task_running() or not images:
        return ""
    vision = await runtime_manager.vision_slot(main_cfg)  # the main model, or the vision model when it can't see
    if not vision:
        return ""
    res = await runtime_manager.generate_chat(
        "main",
        {**vision, "max_tokens": 400},
        [{"role": "user", "content": f"These are {what}. Describe what they show in 3-5 factual sentences: subjects, "
                                      "setting, any visible text, and anything notable. Reply with the description only.",
          "images": images}],
        keep_alive=f"{int(vision.get('keep_alive_min', 30))}m",
        temperature=0.2,
        silent_bus=True,
    )
    return (res.get("content") or "").strip() if res.get("ok") else ""


# ---------------------------------------------------------------- retrieval

def _terms(query: str, stopwords: Optional[set] = None) -> List[str]:
    """Distinct key words of a question (at most 16), without stopwords."""
    stop = _STOPWORDS if stopwords is None else stopwords
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'_-]{2,}", (query or "").lower())
    out: List[str] = []
    for w in words:
        w = w.strip("'_-")
        if len(w) >= 3 and w not in stop and w not in out:
            out.append(w)
    return out[:16]


def _fts_match(terms: List[str]) -> str:
    """FTS5 query matching any term; longer terms as prefixes, so "garden" also finds "gardening"."""
    return " OR ".join('"' + t.replace('"', "") + ('"*' if len(t) > 4 else '"') for t in terms)


def _min_hits(terms: List[str], min_match: Optional[int]) -> int:
    """Key words a passage must contain: `min_match`, or half of them (two at least when there are several)."""
    return min_match if min_match is not None else max(2 if len(terms) > 1 else 1, math.ceil(len(terms) * 0.5))


def _term_hits(text: str, terms: List[str]) -> int:
    low = text.lower()
    return sum(1 for t in terms if (t[:5] if len(t) > 4 else t) in low)


def search(
    query: str,
    profile_id: str,
    is_host: bool,
    file_ids: Optional[List[str]] = None,
    limit: int = 4,
    min_match: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Best-matching chunks for a question, from files the person may see (or only `file_ids`).

    A chunk has to contain at least `min_match` of the question's distinct key words (default: half of them, at
    least two), so chat about something unrelated never drags random passages into the prompt."""
    _ensure()
    terms = _terms(query)
    if not terms:
        return []
    need = _min_hits(terms, min_match)
    match = _fts_match(terms)
    sql = (
        "SELECT library_fts.text, library_fts.file_id, library_fts.idx, bm25(library_fts) AS score,"
        " f.filename, f.media, f.profile_id FROM library_fts JOIN library_files f ON f.file_id = library_fts.file_id"
        " WHERE library_fts MATCH ?"
    )
    args: List[Any] = [match]
    if file_ids:
        sql += f" AND library_fts.file_id IN ({','.join('?' * len(file_ids))})"
        args += list(file_ids)
    if not is_host:
        sql += " AND f.profile_id = ?"
        args.append(profile_id or "")
    sql += " ORDER BY score LIMIT 40"
    conn = get_conn()
    try:
        rows = conn.execute(sql, args).fetchall()
    except Exception:
        rows = []
    conn.close()
    out = []
    for r in rows:
        hits = _term_hits(r["text"], terms)
        if hits >= need:
            out.append({"text": r["text"], "file_id": r["file_id"], "idx": int(r["idx"]), "filename": r["filename"],
                        "media": r["media"], "score": r["score"], "hits": hits})
    out.sort(key=lambda c: (-c["hits"], c["score"]))
    seen_files: Dict[str, int] = {}
    picked = []
    for c in out:  # at most two passages per file, so one long file doesn't crowd out the rest
        if seen_files.get(c["file_id"], 0) >= 2:
            continue
        seen_files[c["file_id"]] = seen_files.get(c["file_id"], 0) + 1
        picked.append(c)
        if len(picked) >= limit:
            break
    return picked


# ---------------------------------------------------------------- PixelBro writing files

# <CREATE_FILE name="x">…</CREATE_FILE>; models sometimes write it with [square brackets], so both are accepted
CREATE_FILE_RE = re.compile(
    r"[<\[]CREATE_FILE\s+name\s*=\s*[\"']([^\"'<>\[\]]{1,120})[\"']\s*[>\]]([\s\S]*?)[<\[]/CREATE_FILE[>\]]", re.IGNORECASE
)
_OPEN_TAG_RE = re.compile(r"[<\[]CREATE_FILE\s+name\s*=\s*[\"']([^\"'<>\[\]]{1,120})[\"']\s*[>\]]([\s\S]+)$", re.IGNORECASE)


def _unfence(body: str) -> str:
    """File contents without a code fence the model wrapped around them."""
    b = (body or "").strip("\n")
    m = re.match(r"^\s*```[^\n]*\n", b)
    if m:
        b = b[m.end():]
        b = re.sub(r"\n?```\s*$", "", b)
    return b
_FILE_REQUEST_RE = re.compile(
    r"\b(create|make|write|generate|save|export|draft|produce|give\s+me|build)\b.{0,60}\b(file|script|document|doc|"
    r"\.(?:py|js|ts|sh|md|txt|csv|json|html|css|swift|sql|yaml|yml))\b",
    re.IGNORECASE,
)
_FENCE_RE = re.compile(r"```([A-Za-z0-9_+#.-]*)[^\n]*\n([\s\S]*?)```")
_LANG_EXT = {
    "python": ".py", "py": ".py", "javascript": ".js", "js": ".js", "typescript": ".ts", "ts": ".ts", "bash": ".sh",
    "sh": ".sh", "shell": ".sh", "zsh": ".sh", "swift": ".swift", "html": ".html", "css": ".css", "sql": ".sql",
    "json": ".json", "yaml": ".yaml", "yml": ".yaml", "markdown": ".md", "md": ".md", "csv": ".csv", "ruby": ".rb",
    "go": ".go", "rust": ".rs", "java": ".java", "c": ".c", "cpp": ".cpp", "c++": ".cpp", "php": ".php", "text": ".txt",
}


def save_files_from_reply(reply: str, user_prompt: str, chat_id: str, profile_id: str) -> Tuple[str, List[Dict[str, Any]]]:
    """Saves the documents/scripts a reply contains and returns (reply without the file bodies, saved files).

    Files come from <CREATE_FILE name="…">…</CREATE_FILE> tags. If the person asked for a file and the model wrote
    a code block instead of the tag, the largest code block is saved (the reply keeps showing it)."""
    saved: List[Dict[str, Any]] = []

    def _take(m: "re.Match[str]") -> str:
        f = create_document(m.group(1), _unfence(m.group(2)), chat_id, profile_id)
        if f:
            saved.append(f)
        return ""

    cleaned = CREATE_FILE_RE.sub(_take, reply or "")
    # An unclosed tag (the reply hit its length limit): save what was written
    open_tag = _OPEN_TAG_RE.search(cleaned)
    if open_tag:
        f = create_document(open_tag.group(1), _unfence(re.sub(r"\n?```\s*$", "", open_tag.group(2))), chat_id, profile_id)
        if f:
            saved.append(f)
        cleaned = cleaned[: open_tag.start()]
    if not saved and _FILE_REQUEST_RE.search(user_prompt or ""):
        blocks = [m for m in _FENCE_RE.finditer(cleaned) if m.group(2).count("\n") >= 4]
        if blocks:
            best = max(blocks, key=lambda m: len(m.group(2)))
            lang = best.group(1).lower()
            ext = _LANG_EXT.get(lang, ".txt")
            named = re.search(
                r"\b[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){0,3}\.(?:py|js|ts|sh|md|txt|csv|json|html|css|swift|sql|yaml|yml|rb|go|rs)\b",
                user_prompt or "",
            )
            name = named.group(0) if named else ("script" if ext not in (".md", ".txt", ".csv", ".json") else "document") + ext
            f = create_document(name, best.group(2), chat_id, profile_id)
            if f:
                saved.append(f)
    cleaned = re.sub(r"```[A-Za-z0-9_+#.-]*\s*```", "", cleaned)  # a fence the tag sat in, now empty
    if saved and cleaned.count("```") % 2:
        # The tag sat inside a fence whose other half went with it: drop the lone fence line left behind
        lone = list(re.finditer(r"^[ \t]*```[A-Za-z0-9_+#.-]*[ \t]*$\n?", cleaned, re.MULTILINE))
        if lone:
            pick = lone[0] if cleaned[: lone[0].start()].strip() == "" else lone[-1]
            cleaned = cleaned[: pick.start()] + cleaned[pick.end():]
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if saved and not cleaned:
        cleaned = "Here you go: " + ", ".join(f"**{f['filename']}**" for f in saved) + "."
    return cleaned, saved


def summary_for(f: Dict[str, Any]) -> Dict[str, Any]:
    """What a chat message stores about an attached or created file."""
    return {k: f.get(k) for k in ("file_id", "filename", "media", "size_bytes", "source", "url", "poster_url")}
