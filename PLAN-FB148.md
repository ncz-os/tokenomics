# PLAN-FB148 — tokenomics: time-bucket and ledger edge cases

Task: branch `freebuff/FB148-20261103` cut from tokenomics `main` (20a6012).
Tests only: no production change, ledger schema untouched.

## Files
- NEW `tests/test_timeutil_20261103.py`
- NEW `tests/test_ledger_edges_20261103.py`
- PLAN (this file, untracked)

## Approach
- Pure-function tests on `tokenomics_core.timeutil` and a temp-dir ledger on
  `tokenomics_core.ledger`. All times considered in UTC; non-UTC aware inputs
  are used only to prove UTC conversion (DST change days in America/New_York).
- Property tests use `hypothesis` behind `pytest.importorskip` (skip cleanly
  when absent). No new dependency added to pyproject (repo has none).

## timeutil cases
- day/month/year/hour keys at: DST start 2026-03-08 and DST end 2026-11-01 in
  America/New_York (aware inputs, UTC instants decisive), leap day 2024-02-29
  and its Feb 28 / Mar 1 neighbours, month-end, year-end rollover.
- week_key: ISO week-year divergence pinned with literals
  (2026-01-01 -> "2026-W01" Thursday in W01; 2024-02-29 -> "2024-W09";
  2026-12-28-2027-01-03 -> "2026-W53"; use `datetime.isocalendar` literals
  computed from the stdlib, asserted as strings).
- Property (hypothesis): every instant maps to exactly one week key; keys are
  monotone non-decreasing in chronological order; moving forward a whole day
  never skips an ISO week (delta along the ISO (year,week) ladder is 0 or 1).
- parse_date: exact value + midnight default; end_of_day=True -> 23:59:59;
  surrounding whitespace tolerated; garbage raises ValueError whose message
  names the offending input (message text pinned).
- days_between: zero-length window -> 1 (documents the max(1, ...) floor);
  reversed (until < since) -> 1, no negative; exact 1 day and 5 day windows.

## ledger cases
- round trip incl. `calls` and `violation` fields; `to_line` omits calls==1.
- record creates missing directories (nested), append-only: a re-record of an
  identical entry produces two rows (documented: append-only, no dedup — the
  rollup counts duplicates; stated plainly in the assertion message).
- partial last line (crash mid-write, no trailing newline): skipped;
  on_malformed sees the truncated line with its 1-based line number.
- non-dict JSON line, JSON with wrong-typed ts_utc/model: skipped and
  reported via on_malformed.
- missing file -> entries() == []; duplicate detection via on_malformed count.
- concurrent writers: 8 threads x 25 records through one Ledger + several
  direct-fd writers; expect exactly N lines, no malformed line (one
  write-per-open-file under O_APPEND).
- unicode and huge values survive a write/read round trip.
- entries_in: inclusive since/until, `Z` and `+00:00` ts both parsed, garbage
  ts_utc excluded from windows (still in entries()).
- rollup across all four periods sorted; calls accumulate; by_model sorted.
- parse_period aliases (daily/weekly/monthly/yearly, case-insensitive,
  unknown -> None).

## Risks
- The concurrent-writer thread test could theoretically interleave on unusual
  filesystems; kept modest (8x25, tmp_path) and it mirrors the O_APPEND contract.
- week_key properties must use ISO (year,week) laddering, not calendar days.
