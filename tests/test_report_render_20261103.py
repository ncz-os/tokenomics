"""FB150: golden report/render tests Tokenomics CLI error paths.

* ``render_report`` output text — no color, no timestamps, nothing
  non-deterministic except the pinned window passed to ``build_report``.
  The ledger comes from invented fixture rows (brief: fixtures invented).
* ``render_by_model``/``share_bar``/``_tok``/``_usd`` units, and the
  by-model/bucket JSON shapes of ``Report.to_json`` (sorted, snake_case).
* CLI: bad arguments and missing ingest sources exit non-zero with one
  clear stderr line and no traceback. A missing ``--pricing`` stays
  fail-soft (documented: never fatal, warns + empty catalog).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from tokenomics_core import render as render_mod
from tokenomics_core.ledger import Ledger, LedgerEntry
from tokenomics_core.pricing import ModelPrice, PricingCatalog
from tokenomics_core.render import (
    _count,
    _tok,
    _usd,
    render_by_model,
    render_report,
    share_bar,
)
from tokenomics_core.report import Report, build_report

REPO_ROOT = Path(__file__).resolve().parents[1]

S = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
U = datetime(2026, 11, 3, 23, 59, 59, tzinfo=timezone.utc)
PERIOD = "tokenomics ingest"


@pytest.fixture(autouse=True)
def _plain_render(monkeypatch: pytest.MonkeyPatch) -> None:
    """Goldens are plain text; never let a TTY-aware color decision leak in."""
    monkeypatch.setattr(render_mod, "_USE_COLOR", False)


def _seed(path: Path, entries: list[tuple]) -> Path:
    """Write the invented fixture rows; returns the LEDGER PATH (a stringable)."""
    led = Ledger(path)
    for e in entries:
        led.record(
            LedgerEntry(
                ts_utc=e[0],
                provider=e[1],
                model=e[2],
                tokens_in=e[3],
                tokens_out=e[4],
                cost_usd=e[5],
                calls=e[6] if len(e) > 6 else 1,
            )
        )
    return path


def _report(path: Path, pricing: PricingCatalog | None = None,
            since: datetime = S, until: datetime = U) -> Report:
    led = Ledger(path)
    return build_report(led, pricing or PricingCatalog(), since, until,
                        gran="day", period=PERIOD)


# --------------------------------------------------------------------- seeds
EMPTY: list[tuple] = []
ONE_FREE = [
    ("2026-11-01T10:30:00Z", "z-ai", "z-ai/glm-air", 1_000, 500, 0.0),
]
MANY = [
    ("2026-11-01T10:00:00Z", "openai", "openai/gpt-5.9", 100_000, 20_000, 0.36, 2),
    ("2026-11-01T15:30:00Z", "z-ai", "z-ai/glm-5", 500_000, 50_000, 0.035),
    ("2026-11-01T16:00:00Z", "z-ai", "z-ai/glm-5", 1_000_000, 100_000, 0.0),
    ("2026-11-02T08:00:00Z", "openai", "openai/gpt-5.9", 200_000, 40_000, 0.72),
    ("2026-11-02T09:00:00Z", "test", "z-ai/glm-6-air-x-pro-sunset-tuning",
     10_000, 1_000, 0.0),
    ("2026-11-02T12:00:00Z", "repl", "repl/mnt-m1", 1_000, 100, 0.001),
]


def _baseline_catalog(rate: float = 3.0, model: str = "repl/mnt") -> PricingCatalog:
    cat = PricingCatalog()
    cat.baseline_usd_per_mtok = rate
    cat.baseline_model = model
    return cat


# ------------------------------------------------------------- golden renders
def test_golden_empty_ledger(tmp_path: Path) -> None:
    led_path = tmp_path / "empty.jsonl"  # never written: truly empty
    rep = _report(led_path)
    assert render_report(rep) == (
        "Tokenomics\n"
        "tokenomics ingest (2026-11-01 → 2026-11-03, 3d)\n"
        "\n"
        "spent        $0.00  (0 calls, 0 tok)\n"
        "avoided      $0.00  free tokens valued at baseline\n"
        "counterfactual $0.00  all tokens @ baseline ($0.00/Mtok)\n"
        "\n"
        "free share   ························ 0% free\n"
        "\n"
        "model    calls     tokens        cost  tag"
    )


def test_golden_one_zero_cost_row(tmp_path: Path) -> None:
    led_path = _seed(tmp_path / "one.jsonl", ONE_FREE)
    rep = _report(led_path, _baseline_catalog())
    # Zero cost => free: every token counted as free, nothing billed.
    assert rep.total_cost_usd == 0.0
    assert rep.free_tokens == 1_500 and rep.billed_tokens == 0
    assert rep.by_model[0].billed is False
    assert render_report(rep) == (
        "Tokenomics\n"
        "tokenomics ingest (2026-11-01 → 2026-11-03, 3d)\n"
        "\n"
        "spent        $0.00  (1 calls, 1.5k tok)\n"
        "avoided      $0.00  free tokens valued at baseline\n"
        "counterfactual $0.00  all tokens @ repl/mnt ($3.00/Mtok)\n"
        "\n"
        "free share   ████████████████████████ 100% free\n"
        "\n"
        "model           calls     tokens        cost  tag\n"
        "z-ai/glm-air        1       1.5k       $0.00  free"
    )


def test_golden_many_rows_mixed_paid_free_wide_model(tmp_path: Path) -> None:
    led_path = _seed(tmp_path / "many.jsonl", MANY)
    rep = _report(led_path)
    # by-model is sorted by (-cost, -tokens); buckets sorted by key.
    assert [r.model for r in rep.by_model] == [
        "openai/gpt-5.9", "z-ai/glm-5", "repl/mnt-m1",
        "z-ai/glm-6-air-x-pro-sunset-tuning",
    ]
    assert [b.key for b in rep.buckets] == ["2026-11-01", "2026-11-02"]
    assert rep.total_cost_usd == pytest.approx(1.116)
    assert rep.total_tokens == 2_022_100  # billed 911_100 + free 1_111_000
    assert rep.billed_tokens == 911_100
    assert rep.free_tokens == 1_111_000
    assert rep.total_tokens == rep.billed_tokens + rep.free_tokens
    # Baseline derived from observed paid spend: gpt-5.9 at $3.00/Mtok.
    assert rep.baseline_model == "openai/gpt-5.9"
    assert render_report(rep) == (
        "Tokenomics\n"
        "tokenomics ingest (2026-11-01 → 2026-11-03, 3d)\n"
        "\n"
        "spent        $1.12  (7 calls, 2.02M tok)\n"
        "avoided      $3.33  free tokens valued at baseline\n"
        "counterfactual $6.07  all tokens @ openai/gpt-5.9 ($3.00/Mtok)\n"
        "\n"
        "free share   █████████████░░░░░░░░░░░ 55% free\n"
        "\n"
        "model                                 calls     tokens        cost  tag\n"
        "openai/gpt-5.9                            3     360.0k       $1.08  paid\n"
        "z-ai/glm-5                                2      1.65M       $0.04  paid\n"
        "repl/mnt-m1                               1       1.1k       $0.00  paid\n"
        "z-ai/glm-6-air-x-pro-sunset-tuning        1      11.0k       $0.00  free"
    )


# -------------------------------------------------------------------- JSON shape
def test_to_json_paid_rows_carry_catalog_rates(tmp_path: Path) -> None:
    led_path = _seed(tmp_path / "many.jsonl", MANY)
    cat = PricingCatalog()
    cat.models["openai/gpt-5.9"] = ModelPrice(
        input_usd_per_mtok=1.5, output_usd_per_mtok=6.0, source="test"
    )
    rep = _report(led_path, cat)
    rows = {r["model"]: r for r in rep.to_json()["by_model"]}
    assert rows["openai/gpt-5.9"]["input_usd_per_mtok"] == 1.5
    assert rows["openai/gpt-5.9"]["output_usd_per_mtok"] == 6.0
    assert rows["openai/gpt-5.9"]["billed"] is True
    # Unpriced paid model keeps zeros; free rows keep zeros.
    assert rows["z-ai/glm-5"]["input_usd_per_mtok"] == 0.0
    assert rows["z-ai/glm-6-air-x-pro-sunset-tuning"]["billed"] is False
    assert sorted(rep.to_json()) == [
        "avoided_usd", "baseline_model", "baseline_usd_per_mtok",
        "billed_tokens", "bucket_gran", "buckets", "by_model",
        "counterfactual_usd", "days", "free_tokens", "period", "since",
        "total_calls", "total_cost_usd", "total_tokens", "until",
    ]


def test_bucket_rollup_sums_match_entries(tmp_path: Path) -> None:
    led_path = _seed(tmp_path / "many.jsonl", MANY)
    rep = _report(led_path)
    day1, day2 = rep.buckets
    assert (day1.cost_usd, day1.calls) == (pytest.approx(0.395), 4)
    assert (day1.tokens_in, day1.tokens_out) == (1_600_000, 170_000)
    assert (day2.cost_usd, day2.calls) == (pytest.approx(0.721), 3)
    assert (day2.tokens_in, day2.tokens_out) == (211_000, 41_100)
    assert rep.total_calls == sum(b.calls for b in rep.buckets)
    assert rep.total_tokens == sum(b.tokens_in + b.tokens_out for b in rep.buckets)


# ------------------------------------------------------------------ render units
def test_share_bar_edges() -> None:
    assert share_bar(0, 0) == "························ 0% free"
    assert share_bar(0, 100) == "░" * 24 + " 0% free"
    assert share_bar(50, 100) == "█" * 12 + "░" * 12 + " 50% free"
    assert share_bar(100, 100) == "█" * 24 + " 100% free"
    # Clamped, never longer than the bar.
    assert share_bar(150, 100).startswith("█" * 24 + " 100% free")


def test_number_formatting_helpers() -> None:
    assert _usd(1234.5) == "$1,234.50"
    assert _tok(0) == "0"
    assert _tok(999) == "999"
    assert _tok(1_500) == "1.5k"
    assert _tok(2_500_000) == "2.50M"
    assert _count(999) == "999"
    assert _count(10_000) == "10K"
    assert _count(2_000_000) == "2.0M"


def test_by_model_table_column_alignment() -> None:
    # Rows only need by-model attribute access; SimpleNamespace is honest
    # about that (RowByModel itself is exercised through _report above).
    rows = [
        SimpleNamespace(  # wide model name sets the column width (min 5)
            model="x" * 40, cost_usd=0.0, tokens=1, tokens_in=1,
            tokens_out=0, calls=1, billed=False),
        SimpleNamespace(
            model="tiny", cost_usd=0.0, tokens=1, tokens_in=1,
            tokens_out=0, calls=2, billed=True),
    ]
    out = render_by_model(rows)
    head, wide, small = out.splitlines()
    # The name column is exactly 40 wide (then two spaces); the numeric
    # columns and tag trail after.
    assert head[:40] == "model".ljust(40)
    assert head[40:42] == "  "
    assert wide[:40] == "x" * 40
    assert small[:40] == "tiny".ljust(40)
    assert wide[42:].split() == ["1", "1", "$0.00", "free"]
    assert small[42:].split() == ["2", "1", "$0.00", "paid"]


def test_render_by_model_limit_is_12() -> None:
    many = [
        SimpleNamespace(model=f"m{i:02d}", cost_usd=float(100 - i), tokens=1,
                        tokens_in=1, tokens_out=0, calls=1, billed=True)
        for i in range(15)
    ]
    out = render_by_model(many)
    assert len(out.splitlines()) == 13  # header + 12 rows
    names = [ln.split("  ")[0].strip() for ln in out.splitlines()[1:]]
    assert names == sorted(f"m{i:02d}" for i in range(12))  # input order kept


# ------------------------------------------------------------------------ CLI
def _cli(*args: str, env_extra: dict[str, str] | None = None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("TOKENOMICS_")}
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "tokenomics_cli.py", *args],
        capture_output=True, text=True, cwd=REPO_ROOT, env=env, timeout=120,
        check=False,
    )


def _assert_clean_error(r, *, want_line: str | None = None) -> None:
    assert r.returncode != 0
    assert "Traceback" not in r.stderr
    lines = r.stderr.splitlines()
    if want_line is not None:
        assert len(lines) == 1, f"expected ONE stderr line, got {lines}"
        assert want_line in lines[0]


def test_cli_no_subcommand_is_a_clear_argparse_error() -> None:
    r = _cli()
    _assert_clean_error(r)
    lines = r.stderr.splitlines()
    assert lines[0].startswith("usage: tokenomics")
    assert any("error: the following arguments are required: cmd" in x for x in lines)


def test_cli_bad_host_choice_is_a_clear_argparse_error() -> None:
    r = _cli("ingest", "--host", "cereal", "--ledger", "whatever.jsonl")
    _assert_clean_error(r)
    assert any("invalid choice: 'cereal'" in x for x in r.stderr.splitlines())


def test_cli_bad_days_value_is_a_clear_argparse_error(tmp_path: Path) -> None:
    r = _cli("report", "--ledger", str(tmp_path / "l.jsonl"), "--days", "abc")
    _assert_clean_error(r)
    assert any("invalid int value" in x for x in r.stderr.splitlines())


def test_cli_ingest_osrun_without_source_is_one_clear_line(tmp_path: Path) -> None:
    r = _cli("ingest", "--host", "osrun", "--ledger", str(tmp_path / "l.jsonl"))
    _assert_clean_error(r, want_line=None)
    assert any("osrun source not set" in x for x in r.stderr.splitlines())
    assert r.stdout == ""
    assert not (tmp_path / "l.jsonl").exists()


def test_cli_ingest_freebuff_missing_inbox_is_one_clear_line(tmp_path: Path) -> None:
    missing = tmp_path / "not-an-inbox"
    r = _cli("ingest", "--host", "freebuff", "--ledger", str(tmp_path / "l.jsonl"),
             "--db", str(missing))
    _assert_clean_error(r)
    assert any("freebuff inbox not found" in x for x in r.stderr.splitlines())


def test_cli_ingest_osrun_env_source_missing_file_is_one_clear_line(
    tmp_path: Path,
) -> None:
    r = _cli("ingest", "--host", "osrun", "--ledger", str(tmp_path / "l.jsonl"),
             env_extra={"TOKENOMICS_OSRUN_LEDGER": str(tmp_path / "nope.jsonl")})
    _assert_clean_error(r)
    assert any("osrun ledger not found" in x for x in r.stderr.splitlines())


def test_cli_report_succeeds_and_missing_pricing_stays_fail_soft(
    tmp_path: Path,
) -> None:
    led = _seed(tmp_path / "l.jsonl", ONE_FREE)
    r = _cli("report", "--ledger", str(led),
             "--pricing", str(tmp_path / "absent-pricing.json"))
    # Documented tolerance: an absent pricing catalog warns and uses empty.
    assert r.returncode == 0
    assert "Tokenomics" in r.stdout
    assert any("rejected" in x for x in r.stderr.splitlines())


def test_cli_finops_emits_json_with_core_keys(tmp_path: Path) -> None:
    led = _seed(tmp_path / "l.jsonl", ONE_FREE)
    r = _cli("finops", "--ledger", str(led))
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert "total_cost_usd" in data and data["generated"]


# -- FB150 error-clarity fix (the behaviour change this task is allowed to make)


def test_cli_report_missing_ledger_is_one_clear_line(tmp_path: Path) -> None:
    missing = tmp_path / "absent.jsonl"
    r = _cli("report", "--ledger", str(missing))
    # A typo'd path must NOT render a plausible $0.00 report.
    _assert_clean_error(r, want_line=f"ledger not found: {missing}")
    assert r.stdout == ""
    assert not missing.exists()  # nothing was created by the failed attempt


def test_cli_finops_missing_ledger_is_one_clear_line(tmp_path: Path) -> None:
    missing = tmp_path / "absent-finops.jsonl"
    r = _cli("finops", "--ledger", str(missing))
    _assert_clean_error(r, want_line=f"ledger not found: {missing}")
    assert r.stdout == ""
    assert not missing.exists()


def test_cli_report_directory_as_ledger_is_one_clear_line(tmp_path: Path) -> None:
    d = tmp_path / "not-a-ledger-dir"
    d.mkdir()
    r = _cli("report", "--ledger", str(d))
    _assert_clean_error(r, want_line=f"ledger not found: {d}")
