"""Pure domain helpers for the marriage bot.

Nothing in this module talks to the network or the database. That makes the
rules easy to test and keeps the SQL layer focused on persistence.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

UTC = timezone.utc

PROPOSAL_TTL_MINUTES = 10
GIFTS_PER_DAY = 3
DAILY_BASE_POINTS = 10
DAILY_STREAK_BONUS = 2
DAILY_MAX_STREAK_BONUS_DAYS = 5

MENTION_RE = re.compile(r"<@!?([A-Za-z0-9_-]{1,64})>")
USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@dataclass(frozen=True)
class Gift:
    key: str
    label: str
    emoji: str
    points: int


GIFTS: tuple[Gift, ...] = (
    Gift("rose", "Rose", "🌹", 5),
    Gift("chocolate", "Chocolate", "🍫", 8),
    Gift("coffee", "Coffee", "☕", 6),
    Gift("poem", "Love poem", "📜", 7),
    Gift("teddy", "Teddy bear", "🧸", 9),
    Gift("picnic", "Picnic", "🧺", 10),
    Gift("star", "Shooting star", "🌠", 12),
    Gift("fireworks", "Fireworks", "🎆", 15),
    Gift("ring", "Promise ring", "💍", 20),
)

_GIFTS_BY_KEY = {gift.key: gift for gift in GIFTS}
_GIFTS_BY_LABEL = {gift.label.lower(): gift for gift in GIFTS}

_GIFT_ALIASES = {
    "choc": "chocolate",
    "chocolates": "chocolate",
    "hot chocolate": "chocolate",
    "latte": "coffee",
    "espresso": "coffee",
    "poetry": "poem",
    "teddybear": "teddy",
    "teddy bear": "teddy",
    "stuffed animal": "teddy",
    "stuffie": "teddy",
    "picnic basket": "picnic",
    "stars": "star",
    "shooting star": "star",
    "firework": "fireworks",
    "promise ring": "ring",
    "roses": "rose",
}


def utcnow() -> datetime:
    """Current time as an aware UTC datetime with whole seconds."""
    return datetime.now(UTC).replace(microsecond=0)


def to_iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).replace(microsecond=0).isoformat()


def parse_iso(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def utc_day(now: datetime | None = None) -> str:
    return (now or utcnow()).astimezone(UTC).date().isoformat()


def next_utc_midnight(now: datetime | None = None) -> datetime:
    current = (now or utcnow()).astimezone(UTC)
    return datetime.combine(current.date() + timedelta(days=1), time.min, tzinfo=UTC)


def format_date(value: date | datetime) -> str:
    if isinstance(value, datetime):
        value = value.astimezone(UTC).date()
    return f"{value.day} {value.strftime('%b %Y')}"


def format_timestamp(value: str | datetime) -> str:
    dt = parse_iso(value)
    return f"{format_date(dt)} at {dt:%H:%M} UTC"


def relative_days(days: int) -> str:
    if days <= 0:
        return "today"
    if days == 1:
        return "tomorrow"
    return f"in {days} days"


def days_together(married_at: str | datetime, now: datetime | None = None) -> int:
    start = parse_iso(married_at).date()
    today = (now or utcnow()).astimezone(UTC).date()
    return max(0, (today - start).days)


def _anniversary_in_year(year: int, month: int, day: int) -> date:
    try:
        return date(year, month, day)
    except ValueError:
        # 29 February anniversaries are observed on 28 February in non-leap years.
        return date(year, 2, 28)


def next_anniversary(married_at: str | datetime, now: datetime | None = None) -> date:
    start = parse_iso(married_at).date()
    today = (now or utcnow()).astimezone(UTC).date()
    candidate = _anniversary_in_year(today.year, start.month, start.day)
    if candidate < today:
        candidate = _anniversary_in_year(today.year + 1, start.month, start.day)
    return candidate


def days_until_anniversary(married_at: str | datetime, now: datetime | None = None) -> int:
    current = (now or utcnow()).astimezone(UTC).date()
    return max(0, (next_anniversary(married_at, now) - current).days)


def compatibility_score(server_id: str, user_a: str, user_b: str) -> int:
    """Return a stable, order-independent score from 1 to 100."""
    pair = "|".join(sorted((str(user_a), str(user_b))))
    payload = f"{server_id}|{pair}".encode()
    digest = hashlib.sha256(payload).digest()
    return 1 + (int.from_bytes(digest[:4], "big") % 100)


def compatibility_label(score: int) -> str:
    if score >= 90:
        return "Soulmates"
    if score >= 75:
        return "Head over heels"
    if score >= 60:
        return "Strong spark"
    if score >= 40:
        return "Worth a shot"
    if score >= 20:
        return "Awkward but cute"
    return "Chaos couple"


def progress_bar(score: int, width: int = 10) -> str:
    filled = max(0, min(width, round((score / 100) * width)))
    return "█" * filled + "░" * (width - filled)


def extract_user_id(text: str | None) -> str | None:
    """Read a user ID from a mention or a raw ID token."""
    if not text:
        return None
    mention = MENTION_RE.search(str(text))
    if mention:
        return mention.group(1)
    token = str(text).strip().split(maxsplit=1)[0].strip("<>,;")
    if USER_ID_RE.fullmatch(token) and (any(ch.isdigit() for ch in token) or "-" in token):
        return token
    return None


def clean_name(value: object, fallback: str = "Someone") -> str:
    if value is None:
        return fallback
    text = " ".join(str(value).split())
    text = re.sub(r"[`*_~|>]", "", text).strip()
    return text[:64] or fallback


def resolve_gift(query: str | None) -> Gift | None:
    if not query:
        return None
    normalized = " ".join(str(query).lower().strip().split())
    normalized = re.sub(r"^(a|an|the|some)\s+", "", normalized).strip("!.,")
    if not normalized:
        return None

    if normalized in _GIFTS_BY_KEY:
        return _GIFTS_BY_KEY[normalized]
    if normalized in _GIFTS_BY_LABEL:
        return _GIFTS_BY_LABEL[normalized]

    alias = _GIFT_ALIASES.get(normalized)
    if alias:
        return _GIFTS_BY_KEY.get(alias)

    if normalized.endswith("s") and normalized[:-1] in _GIFTS_BY_KEY:
        return _GIFTS_BY_KEY[normalized[:-1]]
    return None
