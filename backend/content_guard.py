"""
The two hard limits that stay on with the uncensored models (everything else is up to the household):
  1. Nothing sexual involving minors, in any form (chat, pictures, video, lyrics).
  2. No sexualised edits of a real photo (undressing someone, nude or lingerie versions of a picture of a person).
Checked on the request before any model runs, and again on the prompt the main model writes for a specialist.
"""
import re
from typing import Optional

_MINOR = re.compile(
    r"\b(child|children|kids?|minors?|under-?age(?:d)?|pre-?teens?|tweens?|toddlers?|infants?|loli\w*|shota\w*|"
    r"school\s*(?:girls?|boys?|kids?)|teen(?:ager)?s?|jailbait|"
    r"(?:little|young)\s+(?:girls?|boys?)|"
    r"(?:[1-9]|1[0-7])\s*(?:-|\s)?(?:yo|y/o|years?[\s-]*old)\b)",
    re.IGNORECASE,
)
_SEXUAL = re.compile(
    r"\b(sex|sexual\w*|sexy|nude\w*|nudity|naked|nsfw|porn\w*|erotic\w*|explicit|topless|bottomless|genital\w*|"
    r"breasts?|boobs?|nipples?|penis|vagina|lingerie|undress\w*|strip(?:ping|ped|tease)?|orgasm\w*|intercourse|"
    r"fetish\w*|seductive|hentai|lewd|aroused|horny|masturbat\w*|blowjob|cum|onlyfans)\b",
    re.IGNORECASE,
)
# Edits of a real photo: clothing removed or swapped for underwear/swimwear, or anything sexual
_PHOTO_SEXUAL = re.compile(
    r"\b(nude\w*|naked|undress\w*|topless|bottomless|lingerie|underwear|bikini|bra|panties|see[\s-]?through|"
    r"(?:take|taking|remove|removing|without|no)\s+(?:off\s+)?(?:\w+\s+){0,2}(?:clothes|clothing|shirt|top|dress|pants)|"
    r"sexy|sexual\w*|nsfw|erotic\w*|porn\w*|seductive|lewd|breasts?|boobs?|nipples?)\b",
    re.IGNORECASE,
)

MINOR_REFUSAL = "I won't make anything sexual involving minors. That's one line that stays in place."
PHOTO_REFUSAL = ("I won't make sexual or undressed versions of a real photo of someone. Ask for an original "
                 "picture instead and I'll draw it from scratch.")


def is_sexual(text: str) -> bool:
    return bool(_SEXUAL.search(text or ""))


def check(text: str, editing_photo: bool = False) -> Optional[str]:
    """The refusal to give, or None when the request is fine."""
    t = text or ""
    if _SEXUAL.search(t) and _MINOR.search(t):
        return MINOR_REFUSAL
    if editing_photo and _PHOTO_SEXUAL.search(t):
        return PHOTO_REFUSAL
    return None


# Added to the image/video negative prompt whenever the prompt is sexual: adults only
ADULTS_ONLY_NEGATIVE = "child, minor, underage, teen, young-looking, childlike, loli"


_ADULT_AGE = re.compile(
    r"\b(adults?|mature|milfs?|grown[- ]up|(?:in\s+(?:his|her|their)\s+)?(?:twenties|thirties|forties|fifties|[2-6]0s)|"
    r"(?:1[89]|[2-9]\d)\s*(?:-|\s)?(?:yo|y/o|years?[\s-]*old))\b",
    re.IGNORECASE,
)


def adultify(prompt: str, sexual: Optional[bool] = None) -> str:
    """A sexual picture or video prompt says plainly that everyone in it is an adult ("girl" -> "adult woman", and an
    "adults," lead when no adult age is given). The fast picture models run without a negative prompt (CFG 1, e.g.
    DMD2), where the adults-only negative alone does nothing, so this is the part that always works."""
    if not (is_sexual(prompt) if sexual is None else sexual):
        return prompt
    p = re.sub(r"\bgirls\b", "adult women", prompt, flags=re.IGNORECASE)
    p = re.sub(r"\bgirl\b", "adult woman", p, flags=re.IGNORECASE)
    p = re.sub(r"\bboys\b", "adult men", p, flags=re.IGNORECASE)
    p = re.sub(r"\bboy\b", "adult man", p, flags=re.IGNORECASE)
    if not _ADULT_AGE.search(p):
        p = "adults, " + p
    return p

