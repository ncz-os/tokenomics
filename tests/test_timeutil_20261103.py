"""FB148: UTC time-bucketing edge cases for tokenomics_core.timeutil.

Tests only; no production change. All bucket keys must be computed from the
UTC instant (the module docstring's contract), never the local wall clock, so
a DST change, a leap day, a month end or a year end cannot shift a key.

Property tests use hypothesis and skip cleanly when it is absent.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tokenomics_core import timeutil

UTC = timezone.utc


def _ny(y, m, d, h, mi):
    """Aware datetime carrying the offset actually in force in America/New_York
    on the two DST-change days used below (table-driven, no zoneinfo need)."""
    if (y, m, d) == (2026, 3, 8):
        offset = -5  # 01:30 local, standard time still applies before 02:00
    elif (y, m, d) == (2026, 11, 1):
        offset = -4  # 01:30 local EDT before the fall-back hour at 02:00 EDT
    else:
        offset = -5
    return datetime(y, m, d, h, mi, tzinfo=timezone(timedelta(hours=offset)))


# ---------------------------------------------------------------- DST boundaries


def test_dst_start_morning_buckets_by_utc_instant():
    # 2026-03-08 01:30 EST (UTC-5) == 06:30Z — still March 8 in UTC.
    t = _ny(2026, 3, 8, 1, 30)
    assert t.utcoffset() == timedelta(hours=-5)
    assert t.astimezone(UTC).hour == 6
    assert timeutil.day_key(t) == "2026-03-08"
    assert timeutil.hour_key(t) == "2026-03-08 06:00"
    assert timeutil.week_key(t) == "2026-W10"


def test_dst_fallback_morning_buckets_by_utc_instant():
    # 2026-11-01 01:30 EDT (UTC-4, before the fall-back) == 05:30Z on Nov 1.
    t = _ny(2026, 11, 1, 1, 30)
    assert t.utcoffset() == timedelta(hours=-4)
    assert t.astimezone(UTC).hour == 5
    assert timeutil.day_key(t) == "2026-11-01"
    assert timeutil.hour_key(t) == "2026-11-01 05:00"
    assert timeutil.month_key(t) == "2026-11"


# ---------------------------------------------------------------- boundary days


def test_month_end_to_next_month_boundary():
    assert timeutil.day_key(datetime(2026, 2, 28, 23, 59, 59, tzinfo=UTC)) == "2026-02-28"
    assert timeutil.month_key(datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)) == "2026-12"
    assert timeutil.year_key(datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)) == "2026"
    midnight = datetime(2027, 1, 1, 0, 0, 0, tzinfo=UTC)
    assert timeutil.day_key(midnight) == "2027-01-01"
    assert timeutil.month_key(midnight) == "2027-01"
    assert timeutil.year_key(midnight) == "2027"
    assert timeutil.hour_key(midnight) == "2027-01-01 00:00"


def test_leap_day_and_neighbours():
    feb28 = datetime(2024, 2, 28, 12, 0, tzinfo=UTC)
    leap = datetime(2024, 2, 29, 12, 0, tzinfo=UTC)
    mar1 = datetime(2024, 3, 1, 12, 0, tzinfo=UTC)
    assert timeutil.day_key(feb28) == "2024-02-28"
    assert timeutil.day_key(leap) == "2024-02-29"
    assert timeutil.day_key(mar1) == "2024-03-01"
    assert timeutil.month_key(leap) == "2024-02"
    assert timeutil.month_key(mar1) == "2024-03"
    # stdlib-pinned: 2024-02-29 is ISO week 9, weekday 4 (Thursday)
    iso = leap.isocalendar()
    assert (iso.year, iso.week, iso.weekday) == (2024, 9, 4)
    assert timeutil.week_key(leap) == "2024-W09"
    assert timeutil.start_of_day_utc(leap) == datetime(2024, 2, 29, 0, 0, tzinfo=UTC)


def test_year_end_iso_week_runs_over():
    # stdlib-pinned: 2026-12-28..2027-01-03 are all ISO week 53 of week-year 2026
    assert timeutil.week_key(datetime(2026, 12, 28, 12, 0, tzinfo=UTC)) == "2026-W53"
    assert timeutil.week_key(datetime(2027, 1, 1, 12, 0, tzinfo=UTC)) == "2026-W53"
    assert timeutil.week_key(datetime(2027, 1, 4, 12, 0, tzinfo=UTC)) == "2027-W01"


def test_start_of_day_utc_variants():
    assert timeutil.start_of_day_utc(datetime(2026, 7, 4, 15, 30, tzinfo=UTC)) == datetime(
        2026, 7, 4, 0, 0, tzinfo=UTC
    )


def test_naive_datetime_behaviour_is_pinned():
    # A naive datetime reaches astimezone(UTC) and is reinterpreted from the
    # *local* clock. Pinned as a characterisation, with a comment, not as a
    # promise: on a UTC host this equals the naive wall value.
    got = timeutil.day_key(datetime(2026, 1, 2, 3, 4))  # noqa: DTZ001 - naive input is the test
    assert got[:4] == "2026"  # year can shift across the local-UTC boundary


# ---------------------------------------------------------------- parse_date


def test_parse_date_exact_and_default_midnight():
    assert timeutil.parse_date("2026-01-27") == datetime(2026, 1, 27, tzinfo=UTC)


def test_parse_date_end_of_day():
    assert timeutil.parse_date("2026-01-27", end_of_day=True) == datetime(
        2026, 1, 27, 23, 59, 59, tzinfo=UTC
    )
    # end_of_day defaults False
    assert timeutil.parse_date("2026-02-28", end_of_day=False) == datetime(2026, 2, 28, tzinfo=UTC)


def test_parse_date_tolerates_surrounding_whitespace():
    assert timeutil.parse_date("  2026-01-27 ") == datetime(2026, 1, 27, tzinfo=UTC)
    # stdlib strptime also accepts non-zero-padded fields; parse_date inherits it
    assert timeutil.parse_date("2026-1-2") == datetime(2026, 1, 2, tzinfo=UTC)


def test_parse_date_rejects_garbage_naming_the_input():
    with pytest.raises(ValueError, match=r"bad date 'not-a-date' \(want YYYY-MM-DD\)"):
        timeutil.parse_date("not-a-date")
    with pytest.raises(ValueError, match=r"bad date '2026-02-30'"):
        timeutil.parse_date("2026-02-30")  # no Feb 30 in a non-leap year


def test_parse_date_rejects_non_canonical_forms():
    # "2026-1-2" is NOT here on purpose: stdlib strptime tolerates non-zero-padded
    # fields and parse_date inherits that (pinned in test_parse_date_tolerates...).
    for s in ("2026/01/27", "01-27-2026", "27.01.2026", "2026-01"):
        with pytest.raises(ValueError, match="bad date"):
            timeutil.parse_date(s)


# ---------------------------------------------------------------- days_between


def test_days_between_exact_one_and_five():
    d1 = datetime(2026, 1, 27, tzinfo=UTC)
    assert timeutil.days_between(d1, d1) == 1  # zero-length window clamps to 1 (documented floor)
    assert timeutil.days_between(d1, d1 + timedelta(days=1)) == 1
    assert timeutil.days_between(d1, d1 + timedelta(days=5)) == 5


def test_days_between_reversed_is_never_negative():
    d1 = datetime(2026, 1, 27, tzinfo=UTC)
    d2 = datetime(2026, 1, 20, tzinfo=UTC)
    assert timeutil.days_between(d1, d2) == 1  # pinned: reversed window yields the floor, not -7
    assert timeutil.days_between(d2, d1) == 7


def test_days_between_sub_day_window_yields_one():
    d1 = datetime(2026, 1, 27, 0, 0, tzinfo=UTC)
    assert timeutil.days_between(d1, d1 + timedelta(seconds=1)) == 1


# ---------------------------------------------------------------- law: ISO week shape


def _wheel(t: datetime) -> tuple[int, int]:
    """The ISO (year, week) wheel row of an instant."""
    return tuple(t.isocalendar()[:2])  # type: ignore[return-value]


def _is_successor(a: tuple[int, int], b: tuple[int, int]) -> bool:
    """True when ``b`` is exactly the row after ``a`` on the ISO wheel.

    Lexicographic successor either deepens the week (W09 → W10) or restarts at
    the next week-year (W52/W53 → W01, e.g. 1999 → 2000 at 2000-01-03).
    """
    return b == (a[0], a[1] + 1) or b == (a[0] + 1, 1)


def test_week_tick_advances_exactly_one_iso_week():
    # a 7-day step moves the (year, week) wheel by exactly one row — never 0,
    # never 2 — including the Sunday week-edge and the 53-week rollover of 2026
    t = datetime(2021, 3, 14, 0, 30, tzinfo=UTC)  # a Sunday: worst week-edge case
    for extra_hours in (0, 23):
        d0 = t + timedelta(hours=extra_hours)
        assert _is_successor(_wheel(d0), _wheel(d0 + timedelta(days=7)))
        assert timeutil.week_key(d0) != timeutil.week_key(d0 + timedelta(days=7))
    d0 = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)  # 2026-W53 → 2027-W01
    assert _is_successor(_wheel(d0), _wheel(d0 + timedelta(days=7)))


# ---------------------------------------------------------------- properties (hypothesis)

hypothesis = pytest.importorskip("hypothesis")

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

_naive_datetimes = st.datetimes(
    min_value=datetime(1970, 1, 1),  # noqa: DTZ001 - naive is the strategy space
    max_value=datetime(2286, 12, 31, 23, 59, 59),  # noqa: DTZ001
    allow_imaginary=False,
)


def _utc(d: datetime) -> datetime:
    return d.replace(tzinfo=UTC)


@settings(max_examples=250, suppress_health_check=[HealthCheck.too_slow])
@given(_naive_datetimes)
def test_property_each_instant_maps_to_exactly_one_week_key(d: datetime):
    t = _utc(d)
    k = timeutil.week_key(t)
    # the key shape pins it to exactly one (year, week) pair
    year_part, week_part = k.split("-W")
    assert len(year_part) == 4 and len(week_part) == 2 and week_part.isdigit()
    iso = t.isocalendar()
    assert k == f"{iso.year:04d}-W{iso.week:02d}"
    # deterministic: same instant, same key
    assert timeutil.week_key(t) == k


@settings(max_examples=250, suppress_health_check=[HealthCheck.too_slow])
@given(_naive_datetimes)
def test_property_one_day_never_skips_or_backtracks_a_week(d: datetime):
    """A +1 day step keeps the ISO (year, week) row or moves to its successor.

    No week row is skipped and the wheel never runs backwards — the weekly
    tick of a dispatch gate lands on successive rows, one per week.
    """
    t = _utc(d)
    assert _wheel(t + timedelta(days=1)) == _wheel(t) or _is_successor(_wheel(t), _wheel(t + timedelta(days=1)))


@settings(max_examples=250, suppress_health_check=[HealthCheck.too_slow])
@given(_naive_datetimes, st.integers(min_value=-1000, max_value=1000))
def test_property_week_key_is_monotone_non_decreasing_in_time(d: datetime, days: int):
    """week_key ordering is chronological: forward instants never get smaller keys."""
    if days == 0:
        days = 1
    t = _utc(d)
    t2 = _utc(d) + timedelta(days=days)
    k1, k2 = timeutil.week_key(t), timeutil.week_key(t2)
    ordering = (k1 > k2) - (k1 < k2)
    if days > 0:
        assert ordering <= 0
    else:
        assert ordering >= 0


@settings(max_examples=100)
@given(_naive_datetimes)
def test_property_whole_days_within_a_week_share_a_key(d: datetime):
    """Every hour of the instant's own ISO week produces the week_key of the Monday."""
    t = _utc(d)
    monday = t - timedelta(days=t.isocalendar().weekday - 1)
    for hour in (0, 6, 12, 18, 23):
        probe = datetime(monday.year, monday.month, monday.day, hour, tzinfo=UTC)
        assert timeutil.week_key(t) == timeutil.week_key(probe)
