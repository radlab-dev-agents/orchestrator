"""Trigger tests: the cron parser, webhook secrets and the fire plumbing."""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.triggers import (
    CronError,
    new_secret,
    next_matches,
    parse_cron,
    verify_secret,
)


def ts(*args) -> datetime:
    return datetime(*args)


# --- cron parsing ------------------------------------------------------------
def test_parse_rejects_wrong_field_count():
    with pytest.raises(CronError, match="5 fields"):
        parse_cron("* * * *")
    with pytest.raises(CronError):
        parse_cron("")


def test_parse_rejects_out_of_range():
    with pytest.raises(CronError, match="0-59"):
        parse_cron("60 * * * *")
    with pytest.raises(CronError):
        parse_cron("* 24 * * *")
    with pytest.raises(CronError):
        parse_cron("* * 0 * *")     # day starts at 1
    with pytest.raises(CronError):
        parse_cron("* * * 13 *")


def test_parse_rejects_garbage():
    with pytest.raises(CronError):
        parse_cron("every hour * * *")
    with pytest.raises(CronError, match="step"):
        parse_cron("*/0 * * * *")
    with pytest.raises(CronError):
        parse_cron("5-1 * * * *")   # inverted range


def test_every_minute_matches():
    schedule = parse_cron("* * * * *")
    assert schedule.matches(ts(2026, 12, 17, 14, 30))
    assert schedule.matches(ts(2026, 1, 1, 0, 0))


def test_exact_minute_and_hour():
    schedule = parse_cron("30 9 * * *")
    assert schedule.matches(ts(2026, 12, 17, 9, 30))
    assert not schedule.matches(ts(2026, 12, 17, 9, 31))
    assert not schedule.matches(ts(2026, 12, 17, 10, 30))


def test_steps_and_ranges():
    schedule = parse_cron("*/15 9-17 * * *")
    assert schedule.matches(ts(2026, 12, 17, 9, 0))
    assert schedule.matches(ts(2026, 12, 17, 9, 45))
    assert schedule.matches(ts(2026, 12, 17, 17, 30))
    assert not schedule.matches(ts(2026, 12, 17, 18, 0))
    assert not schedule.matches(ts(2026, 12, 17, 9, 20))


def test_lists():
    schedule = parse_cron("0,30 8,12,20 * * *")
    assert schedule.matches(ts(2026, 12, 17, 12, 30))
    assert not schedule.matches(ts(2026, 12, 17, 12, 45))


def test_month_and_weekday():
    schedule = parse_cron("0 12 * 12 5")   # Friday the 12th-ish in December
    # 2026-12-18 is a Friday
    assert schedule.matches(ts(2026, 12, 18, 12, 0))
    assert not schedule.matches(ts(2026, 12, 17, 12, 0))   # Thursday
    assert not schedule.matches(ts(2026, 11, 18, 12, 0))   # November


def test_weekday_sunday_seven_accepted():
    schedule = parse_cron("0 0 * * 7")     # classic cron: 7 = Sunday
    # 2026-12-20 is a Sunday
    assert schedule.matches(ts(2026, 12, 20, 0, 0))


def test_dom_dow_or_semantics_when_both_restricted():
    # Classic cron: both restricted -> fires when EITHER matches.
    schedule = parse_cron("0 0 1 * 1")     # 1st of the month OR Monday
    assert schedule.matches(ts(2026, 12, 1, 0, 0))     # Tuesday the 1st (day matches)
    assert schedule.matches(ts(2026, 12, 7, 0, 0))     # Monday the 7th (weekday matches)
    assert not schedule.matches(ts(2026, 12, 8, 0, 0))  # Tuesday the 8th


def test_next_matches_finds_future():
    schedule = parse_cron("0 9 * * *")
    nxt = next_matches(schedule, ts(2026, 12, 17, 10, 0))
    assert nxt == ts(2026, 12, 18, 9, 0)


# --- webhook secrets ---------------------------------------------------------
def test_secret_roundtrip():
    secret, hash_, hint = new_secret()
    assert secret.startswith("orchwh_")
    assert len(hash_) == 64
    assert secret.startswith(hint)
    assert verify_secret(secret, hash_)
    assert not verify_secret("wrong", hash_)
    assert not verify_secret("", hash_)
    assert not verify_secret(secret, "")


def test_secret_is_unique():
    assert new_secret()[0] != new_secret()[0]
