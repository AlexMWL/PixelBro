"""Keeps model names out of what people see: status lines, job steps and system notes in chat.

The Models settings still show them (that's where they're chosen); everywhere else a model is just "the Main Model",
"Specialist" and so on."""
import re
from typing import Iterable, Set

# Hugging Face style ids (org/name) and Ollama tags (name:tag), when they look like a model and not a path or a time
# (the name part needs a digit, dash, dot or underscore, so "tok/s" or "read/write" stay)
_REPO = r"(?<![\w/.])[A-Za-z0-9][\w.-]*/(?=[\w.:-]*[-_.\d])[\w.-]*[A-Za-z][\w.:-]*(?![\w/])"
_TAG = r"(?<![\w/.:])[A-Za-z][\w.-]*:(?=[\w.-]*\d)[\w.-]+(?![\w/:])"
_ID = rf"(?:{_REPO}|{_TAG})"
_WRAPPED = re.compile(rf"\s?[(\[]\s?`?{_ID}`?\s?[)\]]")
_TICKED = re.compile(rf"\s?`{_ID}`")
_BARE = re.compile(_ID)


def _known_ids() -> Set[str]:
    ids: Set[str] = set()
    try:
        from .database import get_settings

        for cfg in (get_settings().get("models") or {}).values():
            if isinstance(cfg, dict) and cfg.get("model_id"):
                ids.add(str(cfg["model_id"]))
    except Exception:
        pass
    return {i for i in ids if len(i) >= 4}


def hide_models(text: str, extra: Iterable[str] = ()) -> str:
    """Removes model names from a status line or system note ("Loading (org/model)..." -> "Loading...")."""
    if not text or not isinstance(text, str):
        return text
    text = re.sub(r"[ \t]{2,}", " ", text)
    for mid in sorted(_known_ids() | {str(e) for e in extra if e and len(str(e)) >= 4}, key=len, reverse=True):
        esc = re.escape(mid)
        text = re.sub(rf"\s?[(\[]\s?`?{esc}`?\s?[)\]]", "", text)
        text = re.sub(rf"\s?`{esc}`", "", text)
        text = re.sub(rf"(?:^|\s)(?:with|using|by|via|on)\s{esc}", "", text)
        text = text.replace(mid, "")
    text = re.sub(rf"(?:^|\s)(?:with|using|by|via)\s{_ID}", "", text)
    text = _WRAPPED.sub("", text)
    text = _TICKED.sub("", text)
    text = _BARE.sub("", text)
    text = re.sub(r"\(\s?\)|\[\s?\]", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    # Remove whitespace directly before punctuation in O(n) time without polynomial regex backtracking
    parts = re.split(r"(\s+)", text)
    out = []
    for i, part in enumerate(parts):
        if part and part[0].isspace() and i + 1 < len(parts) and parts[i + 1][:1] in ".,;:!?…":
            continue
        out.append(part)
    return "".join(out).strip()
