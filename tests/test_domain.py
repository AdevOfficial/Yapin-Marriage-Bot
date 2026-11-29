from __future__ import annotations

from datetime import datetime, timezone

from marriagebot.domain import (
    compatibility_label,
    compatibility_score,
    days_together,
    days_until_anniversary,
    extract_user_id,
    format_date,
    next_anniversary,
    progress_bar,
    resolve_gift,
)

UTC = timezone.utc


def test_extract_user_id_supports_mentions_and_raw_ids():
    assert extract_user_id("<@123456789012345678>") == "123456789012345678"
    assert extract_user_id("<@!123456789012345678>") == "123456789012345678"
    assert extract_user_id("123456789012345678") == "123456789012345678"
    assert extract_user_id("hello 123456789012345678") is None
    assert extract_user_id("@someone") is None
    assert extract_user_id("") is None


def test_compatibility_is_stable_and_order_independent():
    first = compatibility_score("server", "alice", "bob")
    second = compatibility_score("server", "bob", "alice")
    assert first == second
    assert 1 <= first <= 100
    assert compatibility_label(first)
    assert len(progress_bar(first)) == 10


def test_anniversary_handles_normal_dates():
    married = "2020-11-29T12:00:00+00:00"
    now = datetime(2026, 11, 29, 12, tzinfo=UTC)
    assert next_anniversary(married, now).isoformat() == "2026-11-29"
    assert days_until_anniversary(married, now) == 0

    next_day = datetime(2026, 11, 30, 12, tzinfo=UTC)
    assert next_anniversary(married, next_day).isoformat() == "2027-11-29"


def test_anniversary_handles_leap_day():
    married = "2020-02-29T12:00:00+00:00"
    leap_anniversary = datetime(2026, 2, 28, 12, tzinfo=UTC)
    assert next_anniversary(married, leap_anniversary).isoformat() == "2026-02-28"

    after = datetime(2026, 3, 1, 12, tzinfo=UTC)
    assert next_anniversary(married, after).isoformat() == "2027-02-28"


def test_days_together_and_date_formatting():
    now = datetime(2026, 11, 29, 12, tzinfo=UTC)
    assert days_together("2026-11-27T12:00:00+00:00", now) == 2
    assert format_date(datetime(2026, 11, 29, 12, tzinfo=UTC)) == "29 Nov 2026"


def test_gift_aliases_and_unknown_gifts():
    assert resolve_gift("roses").key == "rose"
    assert resolve_gift("a teddy bear").key == "teddy"
    assert resolve_gift("choc").key == "chocolate"
    assert resolve_gift("promise ring").key == "ring"
    assert resolve_gift("not a real gift") is None
    assert resolve_gift("") is None
