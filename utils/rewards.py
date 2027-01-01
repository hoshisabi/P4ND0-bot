"""Read values out of rewards text. Anything that can't be read is None; the text itself is always stored."""
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")

_NUMBER = r"~?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_GOLD_UNIT = r"(?:gp|g|gold)"
_GOLD = re.compile(
    rf"^(?:gold:?\s+)?{_NUMBER}\s*(?P<unit>{_GOLD_UNIT})?\s*(?:each)?\s*(?:\([^)]*\))?\s*(?:\+\s*(?P<rest>.+))?\.?$",
    re.I,
)
_STREAMING = re.compile(rf"{_NUMBER}\s*(?:hours?(?:\s+of)?\s+streaming|streaming\s+hours?)", re.I)
_DOWNTIME = re.compile(rf"(?:{_NUMBER}\s*(?:days?\s+|hours?\s+)?(?:of\s+)?downtime(?:\s+days?)?)", re.I)
_LEVEL = re.compile(r"level if you want(?:\s+it)?", re.I)
_CODE = re.compile(r"(?<![\w-])[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+(?![\w-])")


def _decimal(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def parse_streaming(text: str | None) -> Decimal | None:
    """Hours from "2 hours streaming"; the /rewards option may also be a bare number."""
    text = (text or "").strip()
    match = _STREAMING.search(text) or re.fullmatch(rf"{_NUMBER}(?:\s*hours?)?", text, re.I)
    return _decimal(match.group(1)) if match else None


def parse_downtime(text: str | None) -> Decimal | None:
    match = _DOWNTIME.search(text or "")
    return _decimal(match.group(1)) if match else None


def _split(text: str) -> list[str]:
    """Split on commas and bullets, but not inside brackets or a number like 1,000."""
    parts, depth, current = [], 0, ""
    for i, char in enumerate(text):
        if char in "([":
            depth += 1
        elif char in ")]":
            depth = max(0, depth - 1)
        thousands = char == "," and re.search(r"\d$", current) and re.match(r",\d{3}(?!\d)", text[i:])
        if depth == 0 and not thousands and char in ",❖●":
            parts.append(current)
            current = ""
        else:
            current += char
    parts.append(current)
    return [part for part in (re.sub(r"\s+", " ", p.replace("\u200b", "")).strip(" .") for p in parts) if part]


def parse_gold_and_items(text: str) -> tuple[Decimal | None, list[str]]:
    """Gold per player and the remaining entries. Downtime, streaming and the level offer are left out of both."""
    for pattern in (_STREAMING, _DOWNTIME, _LEVEL):
        text = pattern.sub(",", text)
    parts = _split(text)

    matches = [(i, m) for i, part in enumerate(parts) if (m := _GOLD.match(part))]
    # An amount with a unit beats a bare number ("2, Flame tongue whip, 375g").
    chosen = next((pair for pair in matches if pair[1]["unit"]), matches[0] if matches else None)
    gold = None
    if chosen:
        index, match = chosen
        gold = _decimal(match.group(1))
        parts[index : index + 1] = [match["rest"]] if match["rest"] else []

    items: list[str] = []
    for part in parts:
        if re.fullmatch(rf"{_NUMBER}(?:\s*hours?)?|and|each|days?", part, re.I):
            continue
        start = next((i for i in range(len(items) - 1, -1, -1) if re.search(r"\bscrolls\b", items[i], re.I)), None)
        if part.lower().startswith("and ") and start is not None:
            # "Scrolls of Sleep, Magic Missile, and Mage Armor" is one entry.
            items[start:] = [", ".join([*items[start:], part])]
        else:
            items.append(part)
    return gold, items


def adventure_code(name: str | None) -> str | None:
    """The code in an adventure name ("PS-DC-PUB-02 Endless Glory"), in capitals, or None."""
    for match in _CODE.finditer(name or ""):
        code = match.group()
        if any(c.isdigit() for c in code) or code.isupper():
            return code.upper()
    return None


def same_adventure(a: str, b: str) -> bool:
    code_a, code_b = adventure_code(a), adventure_code(b)
    if code_a and code_b:
        return code_a == code_b
    a, b = (re.sub(r"[^a-z0-9]+", " ", value.lower()).strip() for value in (a, b))
    return bool(a and b) and (a in b or b in a)


def game_night(now: datetime | None = None) -> date:
    """The Eastern date a session belongs to: before 6 AM still counts as the night before."""
    now = (now or datetime.now(EASTERN)).astimezone(EASTERN)
    return (now - timedelta(days=1)).date() if now.hour < 6 else now.date()
