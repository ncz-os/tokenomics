"""FB148: ledger edge cases for tokenomics_core.ledger.

Tests only; no production change. Every ledger lives in a pytest tmp_path;
quotes/unicode/huge values are invented fixtures (never a real export).
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone

import pytest

from tokenomics_core.ledger import Ledger, LedgerEntry, parse_period
from tokenomics_core.timeutil import day_key, month_key, week_key, year_key

UTC = timezone.utc


def entry(ts="2026-01-27T10:00:00Z", model="mini-max-m2", cost=0.12, tin=100, tout=50, **kw):
    kw.setdefault("provider", "minimax")
    return LedgerEntry(ts_utc=ts, model=model, tokens_in=tin, tokens_out=tout, cost_usd=cost, **kw)


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path / "ledger.jsonl")


# ---------------------------------------------------------------- record / read round trip


def test_record_creates_nested_directories(tmp_path):
    led = Ledger(tmp_path / "deep" / "dir" / "ledger.jsonl")
    led.record(entry())
    assert led.path.is_file()


def test_round_trip_keeps_calls_and_violation(ledger):
    e = entry(ts="2026-01-27T10:00:00Z", calls=7, violation="free_policy:suspect")
    ledger.record(e)
    got = ledger.entries()
    assert len(got) == 1
    g = got[0]
    assert g.calls == 7
    assert g.violation == "free_policy:suspect"
    assert g.model == "mini-max-m2"
    assert g.provider == "minimax"
    assert g.cost_usd == pytest.approx(0.12)


def test_to_line_omits_defaults_calls_and_violation():
    line = entry().to_line()
    d = json.loads(line)
    assert set(d) == {"ts_utc", "provider", "model", "tokens_in", "tokens_out", "cost_usd"}
    assert "calls" not in d and "violation" not in d
    line2 = entry(calls=3).to_line()
    assert json.loads(line2)["calls"] == 3


def test_append_only_re_ingest_is_not_idempotent(ledger):
    """The ledger is intentionally append-only: re-recording the same row
    produces a second, identical row and the rollup counts both. (Dedup/
    idempotence lives in ingestion adapters, not here — stated plainly.)"""
    e = entry()
    ledger.record(e)
    ledger.record(e)
    rows = ledger.entries()
    assert len(rows) == 2
    total = ledger.rollup("month", datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 31, tzinfo=UTC))[
        "2026-01"
    ]
    assert total.calls == 2
    assert total.cost_usd == pytest.approx(0.24)


def test_unicode_model_and_provider_round_trip(ledger):
    ledger.record(entry(model="模型-Free-Max-🦞", provider="провайдер"))
    got = ledger.entries()
    assert got[0].model == "模型-Free-Max-🦞"
    assert got[0].provider == "провайдер"


def test_huge_values_and_extreme_cost_round_trip(ledger):
    ledger.record(entry(cost=1.234e15, tin=12_345_678_901, tout=987_654_321, calls=999_999))
    (got,) = ledger.entries()
    assert got.cost_usd == pytest.approx(1.234e15, rel=1e-12)
    assert got.tokens_in == 12_345_678_901
    assert got.tokens_out == 987_654_321
    assert got.calls == 999_999


def test_zero_and_negative_cost_kept_verbatim(ledger):
    ledger.record(entry(cost=0.0))
    ledger.record(entry(cost=-0.5))  # characterised: sign is preserved, no clamping
    costs = sorted(r.cost_usd for r in ledger.entries())
    assert costs == [pytest.approx(-0.5), 0.0]


# ---------------------------------------------------------------- malformed lines


def test_partial_last_line_no_trailing_newline_is_dropped(ledger, tmp_path):
    ledger.record(entry())
    ledger.path.write_text(ledger.path.read_text() + '{"ts_utc": "2026', encoding="utf-8")
    dropped = []
    rows = ledger.entries(on_malformed=lambda n, raw: dropped.append((n, raw)))
    assert len(rows) == 1  # the good row survives
    assert dropped == [(2, '{"ts_utc": "2026')]


def test_non_dict_and_wrongly_typed_lines_are_skipped(ledger):
    good = entry(model="survives").to_line()
    ledger.path.write_text(
        "\n".join(
            [
                good,
                "null",
                "[1,2,3]",
                json.dumps({"model": "ok-but-ts-is-int", "ts_utc": 12345}),
                '"just a string"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    dropped = []
    rows = ledger.entries(on_malformed=lambda n, raw: dropped.append(n))
    assert len(rows) == 1
    assert dropped == [2, 3, 4, 5]


def test_missing_file_reads_empty(ledger):
    assert ledger.entries() == []
    assert ledger.entries_in() == []
    assert ledger.rollup("day") == {}


def test_blank_lines_are_ignored_without_malformed_calls(ledger, tmp_path):
    ledger.record(entry())
    ledger.record(entry(ts="2026-01-28T10:00:00Z"))
    text = ledger.path.read_text().replace("\n", "\n\n\n")
    ledger.path.write_text(text, encoding="utf-8")
    dropped = []
    rows = ledger.entries(on_malformed=lambda n, raw: dropped.append((n, raw)))
    assert len(rows) == 2
    assert dropped == []


# ---------------------------------------------------------------- concurrent writers


def test_concurrent_writers_produce_one_intact_line_each(ledger):
    threads: list[threading.Thread] = []
    n_threads, per_thread = 8, 25

    def write_batch(idx: int):
        led = Ledger(ledger.path)  # independent handle, one open-append per record
        for i in range(per_thread):
            led.record(entry(ts=f"2026-01-27T{10:02d}:{i:02d}:{idx:02d}Z", model=f"m{idx}-{i}"))

    for t in range(n_threads):
        th = threading.Thread(target=write_batch, args=(t,))
        threads.append(th)
    dropped: list[tuple[int, str]] = []
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    rows = ledger.entries(on_malformed=lambda n, raw: dropped.append((n, raw)))
    assert len(rows) == n_threads * per_thread, f"lost rows; dropped={dropped}"
    assert dropped == []
    assert len({r.model for r in rows}) == n_threads * per_thread


# ---------------------------------------------------------------- windows


def test_entries_in_inclusive_window_parses_z_and_offset_forms(ledger):
    ledger.record(entry(ts="2026-01-27T00:00:00Z", model="a"))  # since boundary
    ledger.record(entry(ts="2026-01-28T12:00:00+00:00", model="b"))  # explicit offset form
    ledger.record(entry(ts="2026-01-29T23:59:59Z", model="c"))  # until boundary
    ledger.record(entry(ts="2026-01-30T00:00:00Z", model="outside"))
    got = ledger.entries_in(
        since=datetime(2026, 1, 27, tzinfo=UTC), until=datetime(2026, 1, 29, 23, 59, 59, tzinfo=UTC)
    )
    assert [r.model for r in got] == ["a", "b", "c"]


def test_entries_in_excludes_garbage_ts_utc(ledger):
    ledger.record(entry(model="good"))
    ledger.path.write_text(
        ledger.path.read_text() + json.dumps({"ts_utc": "not-a-date", "model": "bad"}) + "\n",
        encoding="utf-8",
    )
    assert {r.model for r in ledger.entries()} == {"good", "bad"}
    assert [r.model for r in ledger.entries_in()] == ["good"]


def test_rollup_sorted_across_year_month_day(ledger):
    rows = [
        entry(ts="2025-12-31T12:00:00Z", cost=1.0),
        entry(ts="2026-01-01T00:00:00Z", cost=2.0),
        entry(ts="2026-01-01T23:00:00Z", cost=3.0),
        entry(ts="2026-01-02T00:00:00Z", cost=4.0),
    ]
    for r in rows:
        ledger.record(r)
    days = ledger.rollup("day")
    assert list(days) == sorted(days.keys())
    assert days["2025-12-31"].cost_usd == pytest.approx(1.0)
    assert days["2026-01-01"].cost_usd == pytest.approx(5.0)
    months = ledger.rollup("month")
    assert list(months) == ["2025-12", "2026-01"]
    years = ledger.rollup("year")
    assert list(years) == ["2025", "2026"]
    weeks = ledger.rollup("week")
    # stdlib pins: 2026-01-01 is a Thursday, so ISO 2026-W01 starts Mon
    # 2025-12-29 — the Dec 31 row and both Jan rows belong to the SAME week.
    assert list(weeks) == ["2026-W01"]
    assert weeks["2026-W01"].cost_usd == pytest.approx(10.0)
    assert weeks["2026-W01"].calls == 4


def test_rollup_accumulates_calls(ledger):
    ledger.record(entry(calls=3, cost=1.0))
    ledger.record(entry(calls=10, cost=2.0))
    r = ledger.rollup("month", datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 31, tzinfo=UTC))["2026-01"]
    assert r.calls == 13
    assert r.cost_usd == pytest.approx(3.0)
    assert r.tokens_in == 200
    assert r.tokens_out == 100


def test_by_model_sorted(ledger):
    ledger.record(entry(model="zzz", cost=1.0))
    ledger.record(entry(model="aaa", cost=2.0))
    by = ledger.by_model()
    assert list(by) == ["aaa", "zzz"]
    assert by["aaa"].cost_usd == pytest.approx(2.0)


# ---------------------------------------------------------------- parse_period


def test_parse_period_aliases():
    for alias, canon in [
        ("day", "day"), ("daily", "day"), ("DAY", "day"),
        ("week", "week"), ("weekly", "week"), ("WEEKLY", "week"),
        ("month", "month"), ("monthly", "month"),
        ("year", "year"), ("yearly", "year"),
    ]:
        assert parse_period(alias) == canon, alias
    assert parse_period("decade") is None
    assert parse_period("") is None


def test_rollup_period_buckets_match_timeutil_for_every_period(ledger):
    """Cross-check: the bucket keys used by rollup are exactly the timeutil keys."""
    t = datetime(2026, 3, 8, 7, 30, tzinfo=UTC)
    ledger.record(entry(ts=t.isoformat().replace("+00:00", "Z")))
    assert ledger.rollup("day").keys() == {day_key(t)}
    assert ledger.rollup("week").keys() == {week_key(t)}
    assert ledger.rollup("month").keys() == {month_key(t)}
    assert ledger.rollup("year").keys() == {year_key(t)}


def test_ts_utc_z_form_is_rfc3339_and_parsable():
    """The ledger contract is an RFC3339 ``ts_utc``; the reader accepts both
    ``Z`` and explicit ``+00:00`` forms and feeds every four-period rollup."""
    raw = json.loads(entry(ts="2026-02-28T23:59:59Z").to_line())
    assert raw["ts_utc"].endswith("Z")
    assert datetime.fromisoformat(raw["ts_utc"].replace("Z", "+00:00")) == datetime(
        2026, 2, 28, 23, 59, 59, tzinfo=UTC
    )
    assert datetime.fromisoformat("2026-02-28T23:59:59+00:00") == datetime(
        2026, 2, 28, 23, 59, 59, tzinfo=UTC
    )
