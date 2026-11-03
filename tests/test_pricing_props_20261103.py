"""Pricing + FinOps property and characterisation tests (FB149, 2026-11-03).

Scope (brief): cost/avoided-spend math in ``tokenomics_core/pricing.py`` and the
aggregate layer in ``tokenomics_core/finops.py`` — non-negativity and
monotonicity in each token count, zero tokens cost zero, the unknown-model
policy pinned, cache-read-vs-uncached placement, rounding stability, and the
finops property that every aggregate equals an independent recomputation over
the same ledger rows. A deterministic 10,000-row drift experiment measures the
float-accumulation error of the production fold against an exact Decimal
reference and asserts the brief's one-cent bound (Decimal is proposed in the
finding, not applied — no production change in this task).

All price tables and ledgers here are synthetic and invented in-test; no real
price list or spend ledger is ever read. ``hypothesis`` is declared in the test
extra (FB148): the example-based pins always run, while the properties section
imports hypothesis behind ``pytest.importorskip`` and therefore skips cleanly
(and with a reason) when the package is absent.
"""
from __future__ import annotations

import json
import math
import pathlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from tokenomics_core import finops
from tokenomics_core.ledger import Ledger, LedgerEntry
from tokenomics_core.pricing import ModelPrice, PricingCatalog, validate_model_price
from tokenomics_core.timeutil import day_key

UTC = timezone.utc
EPOCH = datetime(2026, 1, 3, tzinfo=UTC)
RATE_FIELDS = (
    "usd_per_mtok", "input_usd_per_mtok", "output_usd_per_mtok",
    "cache_read_usd_per_mtok", "cache_write_usd_per_mtok",
    "reasoning_usd_per_mtok",
)


def make_price(in_rate=None, out_rate=None, usd=None, cache_read=None):
    return ModelPrice(
        input_usd_per_mtok=in_rate, output_usd_per_mtok=out_rate,
        usd_per_mtok=usd, cache_read_usd_per_mtok=cache_read)


def iso(dt: datetime) -> str:
    return dt.isoformat()


def row(ts, model, provider="prov-a", tokens_in=1_000, tokens_out=2_000,
        cost_usd=0.003, calls=1, violation=None) -> dict:
    return {"ts_utc": ts, "provider": provider, "model": model,
            "tokens_in": tokens_in, "tokens_out": tokens_out,
            "cost_usd": cost_usd, "calls": calls, "violation": violation}


def build_ledger(path, rows) -> Ledger:
    led = Ledger(path)
    for r in rows:
        led.record(LedgerEntry(**r))
    return led


def fresh_ledger(path, rows) -> Ledger:
    """Like build_ledger, but the file is UNLINKED first — required inside
    hypothesis tests because the function-scoped tmp_path fixture is not reset
    between generated examples, so an append-only ledger would otherwise mix
    rows from different examples."""
    path = pathlib.Path(path)
    path.unlink(missing_ok=True)
    return build_ledger(path, rows)


# ============================================ pricing: cost + unknown policy
def test_cost_rounding_pins_and_determinism():
    """PIN: cost_io applies no rounding at all — repeats are bitwise equal and
    equal the unrounded float expression, and the MIXED branch order is
    component-rates-first."""
    p = make_price(in_rate=0.01, out_rate=0.02)
    assert p.cost_io(1, 0) == 0.01 / 1_000_000
    assert p.cost_io(1, 0) == p.cost_io(1, 0)
    assert p.cost_io(0, 3) == 0.02 * 3 / 1_000_000
    q = make_price(usd=2.0, in_rate=0.0)  # zero component rates -> fallback
    assert q.cost_io(1_000_000, 0) == 2.0
    r_usd = make_price(usd=9.99, in_rate=4.0)  # component rate wins
    assert r_usd.cost_io(1_000_000, 0) == 4.0


def test_unknown_model_policy_pinned():
    """PIN (brief: unknown-model policy): missing/unpriced -> $0 and not
    billed; an empty catalog prices everything at zero."""
    cat = PricingCatalog()
    assert cat.lookup("unknown/model") is None
    assert cat.cost("unknown/model", 5_000_000, 5_000_000) == 0.0
    assert cat.is_billed("unknown/model") is False


def test_lookup_exact_case_leaf_pins():
    """PIN: tolerant lookup — exact, then case-insensitive, then leaf/suffix."""
    entry = make_price(in_rate=3.0)
    cat = PricingCatalog()
    cat.models["vendor/model-x"] = entry
    assert cat.lookup("vendor/model-x") is entry            # exact
    assert cat.lookup("VENDOR/MODEL-X") is entry            # case-insensitive
    assert cat.lookup("model-x") is entry                   # bare leaf match
    assert cat.lookup("a/b/vendor/model-x") is entry        # nested leaf match
    assert cat.lookup("totally-other") is None


def test_pin_leaf_collision_returns_first_inserted():
    """PIN (FB149-FINDING-2): several models that all leaf/suffix-match one
    query resolve to the FIRST inserted candidate — position order, not the
    maximum price and not a stable key match. The companion Rust catalog
    resolves leaf collisions to the MAXIMUM price, so the same query can price
    differently in the two tools."""
    cheap = make_price(in_rate=1.0)
    dear = make_price(in_rate=400.0)
    cat = PricingCatalog()
    cat.models["alpha/model-x"] = cheap    # inserted first
    cat.models["beta/model-x"] = dear
    assert cat.lookup("model-x") is cheap
    cat2 = PricingCatalog()
    cat2.models["beta/model-x"] = dear     # reversed insertion proves it
    cat2.models["alpha/model-x"] = cheap
    assert cat2.lookup("model-x") is dear


def test_pin_cache_read_never_enters_cost_math():
    """PIN (FB149-FINDING-1): cache_read_usd_per_mtok / cache_write survive
    validation and the catalog round-trip, but are consumed by NOTHING —
    cost_io prices input at the uncached rate regardless of the cache rate,
    and finops' effective rate/heuristic ignores the cache discount entirely
    (the finops module docstring advertises 'cache-discount savings' that no
    code path can produce from the shared pricing shape)."""
    for cache_rate in (0.0, 1.0, 99.0):
        p = make_price(in_rate=10.0, cache_read=cache_rate)
        assert p.cost_io(1_000_000, 0) == 10.0
    rp = ModelPrice(input_usd_per_mtok=10.0)
    assert finops._effective_rate(rp) == 0.7 * 10.0 + 0.3 * 0.0


def test_priced_gate_ignores_cache_only_models():
    """PIN: a model carrying ONLY cache rates is 'unpriced' — is_billed False
    and $0 — because is_priced gates on total/input/output only."""
    only_cache = make_price(cache_read=5.0)
    assert only_cache.is_priced() is False
    assert only_cache.cost_io(1_000_000, 0) == 0.0


def test_validate_negative_sentinel_dropped_silently():
    """PIN: the catalog's finite-negative 'unpriced' sentinel (e.g. -1000000)
    is an intentional drop — NO warning — while bool/NaN/Inf DO warn."""
    raw = {"input_usd_per_mtok": -1_000_000, "output_usd_per_mtok": 3.0}
    valid, warnings = validate_model_price("m", raw)
    assert valid is True
    assert raw == {"output_usd_per_mtok": 3.0}
    assert warnings == []
    raw2 = {"input_usd_per_mtok": True}
    valid2, warnings2 = validate_model_price("m", raw2)
    assert valid2 is False
    assert raw2 == {}
    assert any("not a finite number" in w for w in warnings2)
    # a non-object entry fails without mutating anything
    junk = "not-a-dict"
    assert validate_model_price("m", junk) == (False, [
        'model "m": value is not an object, skipping',
    ])


def test_catalog_roundtrip_and_avoided(tmp_path):
    cat = PricingCatalog()
    cat.generated, cat.window = "g", "w"
    cat.baseline_usd_per_mtok, cat.baseline_model = 12.5, "frontier"
    cat.models["vendor/model-x"] = make_price(in_rate=2.0, out_rate=6.0)
    tmp = tmp_path / "pricing.json"
    cat.save(tmp)
    assert tmp.read_text().endswith("\n")
    re = PricingCatalog.load(tmp, posix=False)
    assert re.generated == "g" and re.window == "w"
    assert re.baseline_usd_per_mtok == 12.5
    assert re.models["vendor/model-x"].cost_io(1_000_000, 0) == 2.0
    # avoided(): the baseline-priced counterfactual
    assert cat.baseline_usd_per_mtok > 0
    assert cat.avoided(0) == 0.0
    assert cat.avoided(1_000_000) == 12.5
    assert cat.avoided(500_000) == 6.25
    assert cat.lookup("model-x") is not None


# ================================================================= finops
def test_report_totals_equal_manual_fold(tmp_path):
    """Brief property, example form: every finops total equals an independent
    single fold over the same ledger rows (bitwise — same order, same adds)."""
    rows = [row(iso(EPOCH + timedelta(seconds=60 * i)),
                f"m{i % 2}", cost_usd=1.0 + i)
            for i in range(7)]
    led = build_ledger(tmp_path / "led.jsonl", rows)
    rep = finops.build_finops_report(led, PricingCatalog())
    manual_cost, manual_tokens, manual_calls = 0.0, 0, 0
    for e in led.entries():
        manual_cost += e.cost_usd
        manual_tokens += e.tokens_in + e.tokens_out
        manual_calls += 1
    assert rep.total_cost_usd == manual_cost   # bitwise: identical fold
    assert rep.total_tokens == manual_tokens
    assert rep.total_calls == manual_calls
    assert sum(r.tokens for r in rep.by_model_realized) == manual_tokens
    assert sum(r.calls for r in rep.by_model_realized) == manual_calls
    for groups in (rep.by_provider, rep.by_caller, rep.by_task):
        assert sum(g.tokens_in + g.tokens_out for g in groups) == manual_tokens
        assert sum(g.calls for g in groups) == manual_calls
        assert sum(g.cost_usd for g in groups) == pytest.approx(
            manual_cost, rel=1e-12, abs=1e-12)


def test_report_empty_ledger_pin(tmp_path):
    led = Ledger(tmp_path / "led.jsonl")  # never written -> read_text OSError -> []
    rep = finops.build_finops_report(led, PricingCatalog())
    assert rep.total_cost_usd == 0.0
    assert rep.total_tokens == 0 and rep.total_calls == 0
    assert rep.by_provider == [] and rep.by_caller == [] and rep.by_task == []
    assert rep.by_model_realized == [] and rep.advisor == []
    assert rep.forecast.avg_daily_cost_usd == 0.0
    assert rep.forecast.sample_days == 0


def test_pin_unattached_tags_group_untagged(tmp_path):
    """PIN: caller/task tags absent from plain host rows group ALL spend under
    __untagged__ (one group per absent dimension)."""
    led = build_ledger(tmp_path / "led.jsonl", [
        row(iso(EPOCH), "m1"), row(iso(EPOCH), "m2"),
    ])
    groups = finops.spend_by_dimension(led, "caller")
    assert [g.key for g in groups] == ["__untagged__"]
    assert groups[0].calls == 2


def test_pin_non_iso_timestamp_crashes_reports(tmp_path):
    """CHARACTERISATION (FB149-FINDING-3): a line that is valid JSON with a
    non-ISO ts_utc passes ledger.entries() (which only checks that the field
    is a string) but makes EVERY finops report raise ValueError — the finops
    layer has no fail-soft (ledger._parse_ts and on_malformed do). A hostile
    or half-broken host writer wedges the whole report instead of dropping one
    row. The xfail probe right below pins the desired skip behaviour."""
    led = build_ledger(tmp_path / "led.jsonl", [])
    led.path.write_text(json.dumps({
        "ts_utc": "not-a-timestamp", "provider": "a", "model": "m",
        "tokens_in": 1, "tokens_out": 1, "cost_usd": 1.0,
    }) + "\n")
    assert [e.model for e in led.entries()] == ["m"]  # ledger itself tolerates it
    with pytest.raises(ValueError):
        finops.build_finops_report(led, PricingCatalog())


@pytest.mark.xfail(strict=True, reason=(
    "FB149-FINDING-3: a non-ISO ts_utc row makes build_finops_report raise "
    "ValueError instead of skipping the row like ledger._parse_ts/on_malformed"
    " do"))
def test_probe_non_iso_timestamp_should_skip():
    led = build_ledger(pathlib.Path("/nonexistent-fb149-probe") / "led.jsonl", [
        row(iso(EPOCH), "m1", cost_usd=2.0),
    ])
    led.path.write_text(led.path.read_text() + json.dumps({
        "ts_utc": "not-a-timestamp", "provider": "a", "model": "m",
        "tokens_in": 1, "tokens_out": 1, "cost_usd": 1.0,
    }) + "\n")
    rep = finops.build_finops_report(led, PricingCatalog())
    assert rep.total_cost_usd == 2.0  # bad row skipped, good row aggregated


def test_realized_rate_nan_without_tokens(tmp_path):
    """PIN: a paid row with zero tokens yields NaN realized rate (without
    poisoning other models) and rows sort by cost descending."""
    led = build_ledger(tmp_path / "led.jsonl", [
        row(iso(EPOCH), "m1", tokens_in=0, tokens_out=0, cost_usd=5.0),
        row(iso(EPOCH), "m2", tokens_in=1_000_000, tokens_out=0, cost_usd=1.0),
        row(iso(EPOCH), "m3", tokens_in=2_000_000, tokens_out=0, cost_usd=10.0),
    ])
    by_model = {r.model: r for r in finops.realized_rate_by_model(led)}
    assert math.isnan(by_model["m1"].realized_usd_per_mtok)
    assert by_model["m2"].realized_usd_per_mtok == 1.0
    assert by_model["m3"].realized_usd_per_mtok == 5.0
    assert [r.model for r in finops.realized_rate_by_model(led)] == [
        "m3", "m1", "m2"]


def test_window_inclusive_boundaries_pin(tmp_path):
    """PIN: since/until are both INCLUSIVE (>= since and <= until kept)."""
    since = EPOCH + timedelta(minutes=2)
    until = EPOCH + timedelta(minutes=4)
    led = build_ledger(tmp_path / "led.jsonl",
                       [row(iso(EPOCH + timedelta(minutes=i)), "m1")
                        for i in range(6)])
    rep = finops.build_finops_report(led, PricingCatalog(), since=since, until=until)
    assert rep.total_calls == 3
    assert sum(g.calls for g in rep.by_caller) == 3


def test_advisor_empty_when_single_model_or_unpriced_catalog(tmp_path):
    led = Ledger(tmp_path / "led.jsonl")
    led.record(LedgerEntry(ts_utc=iso(EPOCH), provider="p", model="m1",
                           tokens_in=1_000_000, tokens_out=0, cost_usd=10.0))
    cat_one = PricingCatalog()
    cat_one.models["m1"] = ModelPrice(usd_per_mtok=25.0)
    assert finops.cheapest_equivalent_advisor(led, cat_one) == []
    assert finops.cheapest_equivalent_advisor(led, PricingCatalog()) == []
    # zero-cost rows are not 'paid' and never appear
    led_free = Ledger(tmp_path / "led_free.jsonl")
    led_free.record(LedgerEntry(ts_utc=iso(EPOCH), provider="p", model="m1",
                                tokens_in=100, tokens_out=0, cost_usd=0.0))
    assert finops.cheapest_equivalent_advisor(led_free, cat_one) == []


def test_forecast_never_negative_for_declining_spend(tmp_path):
    rows = [row(iso(EPOCH + timedelta(days=i)), "m1", cost_usd=1_000.0 - 10 * i)
            for i in range(10)]
    led = build_ledger(tmp_path / "led.jsonl", rows)
    fc = finops.forecast_burn(led, window_days=30)
    assert fc.avg_daily_cost_usd > 0.0
    assert fc.forecast_7d_usd >= 0.0 and fc.forecast_30d_usd >= 0.0
    assert fc.sample_days == 10


# ====================================================== properties (hypothesis;
# skips cleanly when the test extra is absent — pytest.importorskip raises a
# skip at collection, exactly like FB148's property file)
hypothesis = pytest.importorskip("hypothesis", reason="hypothesis not installed (declared in test extra)")
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

SETTINGS = settings(
    max_examples=150, deadline=None, print_blob=True,
    # tmp_path is function-scoped but short-lived here; hypothesis's warning
    # (state can leak BETWEEN generated inputs) is acknowledged and safe: every
    # ledger file is written once per run_step and never read across runs.
    suppress_health_check=[HealthCheck.function_scoped_fixture],)


def numeric_or_junk():
    """Rate-shaped values a malformed price entry might carry."""
    return st.one_of(
        st.floats(0, 2_000, allow_nan=False, allow_infinity=False),
        st.floats(-1e6, -0.001, allow_nan=False, allow_infinity=False),
        st.just(float("nan")), st.just(float("inf")),
        st.just(-float("inf")), st.booleans(),
        st.integers(0, 1_000_000),
        st.one_of(st.none(), st.text(max_size=8)),
    )


@SETTINGS
@given(in_rate=st.floats(0, 2_000, allow_nan=False, allow_infinity=False),
       out_rate=st.floats(0, 2_000, allow_nan=False, allow_infinity=False),
       t_in=st.integers(0, 5_000_000), t_out=st.integers(0, 5_000_000))
def test_cost_nonnegative(in_rate, out_rate, t_in, t_out):
    p = make_price(in_rate=in_rate, out_rate=out_rate, usd=1.0)
    assert p.cost_io(t_in, t_out) >= 0.0
    assert math.isfinite(p.cost_io(t_in, t_out))


@SETTINGS
@given(in_rate=st.floats(0, 2_000, allow_nan=False, allow_infinity=False),
       out_rate=st.floats(0, 2_000, allow_nan=False, allow_infinity=False),
       usd=st.floats(0, 2_000, allow_nan=False, allow_infinity=False),
       t_in=st.integers(0, 5_000_000), t_out=st.integers(0, 5_000_000),
       d_in=st.integers(0, 1_000), d_out=st.integers(0, 1_000))
def test_cost_monotone_in_each_token_count(in_rate, out_rate, usd,
                                           t_in, t_out, d_in, d_out):
    """Weak monotonicity: more input or output tokens never cost less, with the
    other count and all rates fixed — holds under both the component-rate
    branch and the usd_per_mtok fallback branch of ``cost_io``."""
    p = make_price(in_rate=in_rate, out_rate=out_rate, usd=usd)
    base = p.cost_io(t_in, t_out)
    assert p.cost_io(t_in + d_in, t_out) >= base
    assert p.cost_io(t_in, t_out + d_out) >= base


@SETTINGS
@given(in_rate=st.floats(0, 2_000, allow_nan=False, allow_infinity=False),
       out_rate=st.floats(0, 2_000, allow_nan=False, allow_infinity=False),
       usd=st.floats(0, 2_000, allow_nan=False, allow_infinity=False))
def test_zero_tokens_cost_zero(in_rate, out_rate, usd):
    """Exact zero: no tokens of any kind -> $0, whatever the rates are."""
    assert make_price(in_rate=in_rate, out_rate=out_rate).cost_io(0, 0) == 0.0
    assert make_price(usd=usd).cost_io(0, 0) == 0.0
    assert make_price().cost_io(0, 0) == 0.0


@SETTINGS
@given(in_rate=st.floats(0, 2_000, allow_nan=False, allow_infinity=False),
       out_rate=st.floats(0, 2_000, allow_nan=False, allow_infinity=False),
       a_in=st.integers(0, 5_000_000), a_out=st.integers(0, 5_000_000),
       b_in=st.integers(0, 1_000), b_out=st.integers(0, 1_000))
def test_cost_rounding_stable(in_rate, out_rate, a_in, a_out, b_in, b_out):
    """Splitting one call into two costs at most an ulp-scale amount different
    from the combined call — the worst 'unit' the money resolution can hide."""
    p = make_price(in_rate=in_rate, out_rate=out_rate, usd=0.0)
    split = p.cost_io(a_in, a_out) + p.cost_io(b_in, b_out)
    whole = p.cost_io(a_in + b_in, a_out + b_out)
    scale = max(1.0, abs(whole), abs(split))
    assert abs(split - whole) <= 2e-9 * scale


@SETTINGS
@given(fields=st.dictionaries(st.sampled_from(RATE_FIELDS), numeric_or_junk()))
def test_validate_leaves_only_finite_nonneg_fields(fields):
    """After validation every surviving numeric rate is a finite non-negative
    plain number; junk, bools, NaN/Inf and finite negatives are dropped
    (silently for negatives, with a warning for the rest), and validity is
    exactly 'at least one rate survives'."""
    raw = dict(fields)
    valid, warnings = validate_model_price("m", raw)
    for f in RATE_FIELDS:
        v = raw.get(f)
        if v is None:
            continue
        assert isinstance(v, (int, float)) and not isinstance(v, bool)
        assert math.isfinite(v) and v >= 0
    assert valid == any(isinstance(raw.get(f), (int, float))
                        and not isinstance(raw.get(f), bool) for f in RATE_FIELDS)
    assert isinstance(warnings, list)


@SETTINGS
@given(baseline=st.floats(0, 2_000, allow_nan=False, allow_infinity=False),
       tokens=st.integers(0, 5_000_000))
def test_avoided_nonnegative_monotone(baseline, tokens):
    cat = PricingCatalog()
    cat.baseline_usd_per_mtok = baseline
    assert cat.avoided(tokens) >= 0.0
    assert cat.avoided(tokens + 1) >= cat.avoided(tokens)
    assert cat.avoided(0) == 0.0


@SETTINGS
@given(rates=st.lists(st.integers(1, 100), min_size=2, max_size=5),
       paid_idx=st.lists(st.integers(0, 4), min_size=1, max_size=4))
def test_advisor_picks_the_global_cheapest_other_model(rates, paid_idx, tmp_path):
    """Advisor properties: the alt is the globally cheapest PRICED model that
    is not the paid one; estimated cost, savings and ratio recompute exactly
    from the same floats; savings never negative and at most the paid cost."""
    models = {f"m{i}": float(r) for i, r in enumerate(rates)}
    cat = PricingCatalog()
    for m, rate in models.items():
        cat.models[m] = ModelPrice(usd_per_mtok=rate)
    eff = {m: finops._effective_rate(cat.models[m]) for m in models}
    assert min(eff.values()) > 0

    names = sorted(models)
    ledger_models = [names[i % len(names)] for i in paid_idx]
    rows = [row(iso(EPOCH + timedelta(seconds=60 * i)), m,
                tokens_in=1_000_000, tokens_out=0, cost_usd=50.0 + i)
            for i, m in enumerate(ledger_models)]
    led = fresh_ledger(tmp_path / "led.jsonl", rows)
    out = finops.cheapest_equivalent_advisor(led, cat)
    assert isinstance(out, list)
    for a in out:
        # the alt is the cheapest EFFECTIVE rate among the models that are not
        # the paid one — recomputed here independently from the same rates
        expected_alt_rate = min(eff[m] for m in eff if m != a.paid_model)
        expected_alt_model = min(
            (m for m in eff if m != a.paid_model), key=eff.get)
        assert a.paid_model in eff
        assert a.cheapest_alt_model == expected_alt_model
        assert a.cheapest_alt_usd_per_mtok == expected_alt_rate
        assert a.cheapest_alt_estimated_cost_usd == (
            expected_alt_rate * a.tokens) / 1_000_000
        assert a.potential_savings_usd == max(
            0.0, a.paid_cost_usd - a.cheapest_alt_estimated_cost_usd)
        assert 0.0 <= a.potential_savings_usd <= a.paid_cost_usd
        assert a.potential_savings_ratio == pytest.approx(
            a.potential_savings_usd / a.paid_cost_usd, rel=1e-12)
        assert a.calls == sum(1 for m in ledger_models if m == a.paid_model)
        assert a.tokens == sum(1_000_000 for m in ledger_models
                               if m == a.paid_model)


@SETTINGS
@given(rows=st.lists(
    st.tuples(st.integers(0, 9),                        # day offset
              st.sampled_from(["m1", "m2"]),           # model
              st.floats(0, 1_000, allow_nan=False,       # cost
                        allow_infinity=False)),
    max_size=25))
def test_forecast_equals_manual_bucket_fold(rows, tmp_path):
    """Burn forecast equals the independent recomputation over the same daily
    buckets (mean/median exact — same fold), sample_days counts bucket keys,
    and 7d/30d projections are never negative."""
    rows = [row(iso(EPOCH + timedelta(days=day, seconds=60 * i)), model,
                cost_usd=cost)
            for i, (day, model, cost) in enumerate(rows)]
    led = fresh_ledger(tmp_path / "led.jsonl", rows)
    fc = finops.forecast_burn(led, window_days=30)
    daily: dict[str, float] = {}
    for e in led.entries():
        k = day_key(datetime.fromisoformat(e.ts_utc.replace("Z", "+00:00")))
        daily.setdefault(k, 0.0)
        daily[k] += e.cost_usd
    keys = sorted(daily)
    ys = [daily[k] for k in keys]
    mean_manual = sum(ys) / len(ys) if ys else 0.0
    assert fc.avg_daily_cost_usd == mean_manual
    s = sorted(ys)
    mid = len(s) // 2
    median_manual = (0.0 if not s
                     else s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2)
    assert fc.median_daily_cost_usd == median_manual
    assert fc.window_days == 30
    assert fc.sample_days == len(ys)
    assert fc.forecast_7d_usd >= 0.0 and fc.forecast_30d_usd >= 0.0


# ================================ 10k-row float-drift experiment (reporting)
DRIFT_CENTS_BOUND = 0.01


def test_ten_thousand_row_drift_experiment(tmp_path):
    """Deterministic drift experiment (brief): a 10,000-row ledger spanning two
    realistic magnitude regimes; the production accumulation order (the plain
    left-to-right fold finops builds totals with) is compared against an exact
    Decimal reference, and the measured error is REPORTED. The test asserts the
    brief's one-cent bound; if that ever fails the finding's proposal is to
    switch finops aggregation to Decimal (or fsum), NOT a sweeping change here.
    """
    import random
    rng = random.Random(149)
    rows = []
    for i in range(5_000):  # regime A: cache-era micro-charges
        cost = float(Decimal(rng.randrange(1, 5_000))
                     / Decimal(rng.randrange(90_000, 110_000)))
        rows.append((f"2026-01-{(i % 27) + 1:02d}T00:00:00+00:00", cost))
    for i in range(5_000):  # regime B: ordinary per-call dollar charges
        cost = float(Decimal(rng.randrange(1_000, 300_000)) / Decimal(10_000))
        rows.append((f"2026-01-{(i % 27) + 1:02d}T00:00:00+00:00", cost))

    path = tmp_path / "drift.jsonl"
    led = Ledger(path)
    for ts, cost in rows:
        led.record(LedgerEntry(ts_utc=ts, provider="p", model="m",
                               tokens_in=0, tokens_out=0, cost_usd=cost))
    entries = led.entries()
    assert len(entries) == 10_000

    naive = 0.0            # the fold production accumulates with
    for e in entries:
        naive += e.cost_usd
    # exact reference: Decimal over the shortest repr of each stored float
    exact_sum = sum(Decimal(repr(e.cost_usd)) for e in entries)
    drift = abs(exact_sum - Decimal(naive))
    print(f"FB149 10k-row drift experiment: naive={naive!r} "
          f"exact={exact_sum!r} drift={drift!r} USD")
    assert drift <= Decimal(DRIFT_CENTS_BOUND)
