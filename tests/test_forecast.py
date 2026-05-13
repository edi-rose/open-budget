"""Tests for finance/forecast.py — pure projection math, savings-rate derivation, bucket classification."""

from __future__ import annotations

import pytest

from finance.forecast import (
    DEFAULT_RATES,
    FIXED_CONTRIBUTION_TOTAL,
    SCENARIOS,
    allocation_breakdown,
    classify_balances,
    derive_savings_rate,
    load_forecast_config,
    milestone_table,
    project_all_buckets,
    project_bucket,
    projection_scenarios,
)


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------


def _txn(
    *,
    date: str = "2026-04-01",
    amount: float,
    pay_cycle: str = "2026-04",
    category_top: str = "Food",
    owner: str = "edi",
    ignored: bool = False,
) -> dict:
    return {
        "date": date,
        "amount": amount,
        "pay_cycle": pay_cycle,
        "calendar_month": date[:7],
        "final_category_top": category_top,
        "owner": owner,
        "category_source": "ignore" if ignored else "rule",
    }


def _make_txns(
    *,
    income: float = 5000.0,
    spend: float = 3000.0,
    cycle: str = "2026-04",
) -> list[dict]:
    return [
        _txn(amount=income, pay_cycle=cycle, category_top="Income"),
        _txn(amount=-spend, pay_cycle=cycle, category_top="Food"),
    ]


SAMPLE_BALANCES = {
    "whai_rawa": 40_000.0,
    "sharesies":  10_000.0,
    "kiwisaver":  18_000.0,
    "squirrel":    6_000.0,
    "global_etf":      0.0,
    "cash":       50_000.0,
}


# ---------------------------------------------------------------------------
# project_bucket
# ---------------------------------------------------------------------------


def test_project_bucket_month_zero_equals_balance():
    vals = project_bucket(10_000.0, 200.0, months=12, annual_rate=0.08)
    assert vals[0] == pytest.approx(10_000.0)


def test_project_bucket_zero_rate_grows_by_contributions():
    """With 0% rate, FV = P + c × months."""
    vals = project_bucket(1_000.0, 100.0, months=12, annual_rate=0.0)
    assert vals[12] == pytest.approx(1_000.0 + 100.0 * 12, rel=1e-6)


def test_project_bucket_positive_rate_beats_zero_rate():
    zero = project_bucket(10_000.0, 500.0, months=24, annual_rate=0.0)
    pos  = project_bucket(10_000.0, 500.0, months=24, annual_rate=0.08)
    assert pos[24] > zero[24]


def test_project_bucket_length():
    vals = project_bucket(5_000.0, 100.0, months=60, annual_rate=0.07)
    assert len(vals) == 61  # month 0 … month 60


def test_project_bucket_monotone_increasing():
    vals = project_bucket(1_000.0, 200.0, months=12, annual_rate=0.05)
    for i in range(1, len(vals)):
        assert vals[i] > vals[i - 1]


def test_project_bucket_zero_contribution():
    """Balance should grow purely by compound interest."""
    vals = project_bucket(10_000.0, 0.0, months=12, annual_rate=0.12)
    expected = 10_000.0 * (1 + 0.12 / 12) ** 12
    assert vals[12] == pytest.approx(expected, rel=1e-4)


# ---------------------------------------------------------------------------
# project_all_buckets
# ---------------------------------------------------------------------------


def test_project_all_buckets_month_zero_equals_current_nw():
    series = project_all_buckets(SAMPLE_BALANCES, monthly_savings=2_000.0, years=10)
    expected_nw = sum(SAMPLE_BALANCES.values())
    assert series[0]["net_worth"] == pytest.approx(expected_nw, abs=0.01)


def test_project_all_buckets_net_worth_increases():
    series = project_all_buckets(SAMPLE_BALANCES, monthly_savings=2_000.0, years=10)
    assert series[-1]["net_worth"] > series[0]["net_worth"]


def test_project_all_buckets_length():
    series = project_all_buckets(SAMPLE_BALANCES, monthly_savings=2_000.0, years=5)
    assert len(series) == 5 * 12 + 1


def test_project_all_buckets_conservative_vs_aggressive():
    cons = project_all_buckets(SAMPLE_BALANCES, 2_000.0, years=10, scenario="conservative")
    aggr = project_all_buckets(SAMPLE_BALANCES, 2_000.0, years=10, scenario="aggressive")
    assert aggr[-1]["net_worth"] > cons[-1]["net_worth"]


def test_project_all_buckets_etf_gets_remainder():
    """Savings of $2 000 → ETF gets $2 000 − $996 = $1 004."""
    series = project_all_buckets(SAMPLE_BALANCES, monthly_savings=2_000.0, years=1)
    # ETF at month 12 should reflect ~$1004/mo contribution compounded
    expected_etf = project_bucket(0.0, 1_004.0, months=12, annual_rate=DEFAULT_RATES["global_etf"]["moderate"])
    assert series[12]["global_etf"] == pytest.approx(expected_etf[12], rel=1e-4)


def test_project_all_buckets_zero_savings_still_grows():
    """Even with no new savings, invested balances should compound."""
    series = project_all_buckets(SAMPLE_BALANCES, monthly_savings=0.0, years=5)
    assert series[-1]["net_worth"] > series[0]["net_worth"]


# ---------------------------------------------------------------------------
# projection_scenarios
# ---------------------------------------------------------------------------


def test_projection_scenarios_returns_all_three():
    result = projection_scenarios(SAMPLE_BALANCES, 2_000.0, years=5)
    for s in SCENARIOS:
        assert s in result


def test_projection_scenarios_ordering():
    """At every yearly checkpoint: aggressive ≥ moderate ≥ conservative."""
    result = projection_scenarios(SAMPLE_BALANCES, 2_000.0, years=10)
    for yr in range(1, 11):
        m = yr * 12
        cons = result["conservative"][m]["net_worth"]
        mod  = result["moderate"][m]["net_worth"]
        aggr = result["aggressive"][m]["net_worth"]
        assert aggr >= mod >= cons, f"Ordering violated at year {yr}: {cons} / {mod} / {aggr}"


# ---------------------------------------------------------------------------
# milestone_table
# ---------------------------------------------------------------------------


def test_milestone_table_keys():
    scenarios = projection_scenarios(SAMPLE_BALANCES, 2_000.0, years=10)
    rows = milestone_table(scenarios, checkpoints=(1, 5, 10))
    assert len(rows) == 3
    for row in rows:
        assert "year" in row
        for s in SCENARIOS:
            assert s in row


def test_milestone_table_omits_beyond_horizon():
    scenarios = projection_scenarios(SAMPLE_BALANCES, 2_000.0, years=5)
    rows = milestone_table(scenarios, checkpoints=(1, 5, 10, 20))
    years = [r["year"] for r in rows]
    assert 10 not in years
    assert 20 not in years


def test_milestone_table_year1_gt_current():
    scenarios = projection_scenarios(SAMPLE_BALANCES, 2_000.0, years=5)
    rows = milestone_table(scenarios, checkpoints=(1,))
    current_nw = sum(SAMPLE_BALANCES.values())
    assert rows[0]["moderate"] > current_nw


# ---------------------------------------------------------------------------
# derive_savings_rate
# ---------------------------------------------------------------------------


def test_derive_savings_rate_basic():
    txns = _make_txns(income=5_000.0, spend=3_000.0, cycle="2026-04")
    result = derive_savings_rate(txns, cycles=6)
    assert result["avg_income"] == pytest.approx(5_000.0, abs=0.01)
    assert result["avg_spend"] == pytest.approx(3_000.0, abs=0.01)
    assert result["avg_net"] == pytest.approx(2_000.0, abs=0.01)


def test_derive_savings_rate_multiple_cycles():
    txns = (
        _make_txns(income=5_000.0, spend=3_000.0, cycle="2026-02")
        + _make_txns(income=6_000.0, spend=4_000.0, cycle="2026-03")
        + _make_txns(income=5_500.0, spend=3_500.0, cycle="2026-04")
    )
    result = derive_savings_rate(txns, cycles=3)
    assert result["cycles_used"] == 3
    assert result["avg_income"] == pytest.approx((5_000 + 6_000 + 5_500) / 3, abs=0.01)
    assert result["avg_net"] == pytest.approx(2_000.0, abs=0.01)


def test_derive_savings_rate_respects_cycles_limit():
    txns = (
        _make_txns(income=5_000.0, spend=3_000.0, cycle="2026-01")
        + _make_txns(income=5_000.0, spend=3_000.0, cycle="2026-02")
        + _make_txns(income=5_000.0, spend=3_000.0, cycle="2026-03")
        + _make_txns(income=5_000.0, spend=3_000.0, cycle="2026-04")
    )
    result = derive_savings_rate(txns, cycles=2)
    assert result["cycles_used"] == 2


def test_derive_savings_rate_empty_returns_zeros():
    result = derive_savings_rate([], cycles=6)
    assert result["avg_net"] == 0.0
    assert result["cycles_used"] == 0


def test_derive_savings_rate_owner_filter():
    txns = (
        _make_txns(income=5_000.0, spend=3_000.0, cycle="2026-04")  # owner=edi
        + [_txn(amount=8_000.0, pay_cycle="2026-04", category_top="Income", owner="tyla")]
    )
    result = derive_savings_rate(txns, cycles=6, owner="edi")
    assert result["avg_income"] == pytest.approx(5_000.0, abs=0.01)


# ---------------------------------------------------------------------------
# classify_balances
# ---------------------------------------------------------------------------


def _balance_row(date: str, name: str, btype: str, balance: float) -> dict:
    return {"date": date, "name": name, "type": btype, "balance": balance}


SAMPLE_ROWS = [
    _balance_row("2026-05-09", "Whai Rawa",                  "investments", 40_000.0),
    _balance_row("2026-05-09", "Sharesies — Edi's Investments","investments", 10_000.0),
    _balance_row("2026-05-09", "Simplicity — Edi's Kiwisaver","kiwisaver",   18_000.0),
    _balance_row("2026-05-09", "Squirrel",                    "investments",  6_000.0),
    _balance_row("2026-05-09", "Co-op Bank",                  "cash",        50_000.0),
]


def test_classify_balances_whai_rawa():
    b = classify_balances(SAMPLE_ROWS)
    assert b.get("whai_rawa", 0) == pytest.approx(40_000.0)


def test_classify_balances_kiwisaver():
    b = classify_balances(SAMPLE_ROWS)
    assert b.get("kiwisaver", 0) == pytest.approx(18_000.0)


def test_classify_balances_sharesies():
    b = classify_balances(SAMPLE_ROWS)
    assert b.get("sharesies", 0) == pytest.approx(10_000.0)


def test_classify_balances_squirrel():
    b = classify_balances(SAMPLE_ROWS)
    assert b.get("squirrel", 0) == pytest.approx(6_000.0)


def test_classify_balances_cash():
    b = classify_balances(SAMPLE_ROWS)
    assert b.get("cash", 0) == pytest.approx(50_000.0)


def test_classify_balances_uses_latest_date():
    rows = SAMPLE_ROWS + [
        _balance_row("2026-04-01", "Co-op Bank", "cash", 999_999.0),
    ]
    b = classify_balances(rows)
    assert b.get("cash", 0) == pytest.approx(50_000.0)


def test_classify_balances_empty():
    assert classify_balances([]) == {}


def test_classify_balances_liability_excluded_from_buckets():
    rows = SAMPLE_ROWS + [_balance_row("2026-05-09", "Credit Card", "liability", -2_000.0)]
    b = classify_balances(rows)
    assert "liability" in b
    assert b["liability"] == pytest.approx(-2_000.0)


# ---------------------------------------------------------------------------
# allocation_breakdown
# ---------------------------------------------------------------------------


def test_allocation_breakdown_fixed_buckets():
    alloc = allocation_breakdown(2_000.0)
    assert alloc["whai_rawa"] == 250.0
    assert alloc["sharesies"] == 250.0
    assert alloc["kiwisaver"] == 496.0
    assert alloc["global_etf"] == pytest.approx(2_000.0 - FIXED_CONTRIBUTION_TOTAL)


def test_allocation_breakdown_etf_floors_at_zero():
    alloc = allocation_breakdown(500.0)  # less than fixed total
    assert alloc["global_etf"] == 0.0


# ---------------------------------------------------------------------------
# load_forecast_config
# ---------------------------------------------------------------------------


def test_load_forecast_config_missing(tmp_path):
    result = load_forecast_config(tmp_path / "nonexistent.json")
    assert result == {}


def test_load_forecast_config_loads_rates(tmp_path):
    import json
    p = tmp_path / "forecast.json"
    p.write_text(json.dumps({
        "_comment": "ignored",
        "rates": {"sharesies": {"moderate": 0.10}},
    }))
    result = load_forecast_config(p)
    assert result["rates"]["sharesies"]["moderate"] == 0.10
    assert "_comment" not in result


# ---------------------------------------------------------------------------
# debt_schedule integration — project_all_buckets / projection_scenarios
# ---------------------------------------------------------------------------


def test_projection_with_debt_schedule_reduces_net_worth():
    """When a debt_schedule is supplied, net worth should be lower (more
    liability subtracted) than without it — at least initially."""
    from finance.forecast import projection_scenarios

    balances = {"cash": 50_000.0}
    # Static liability path: no debt_schedule, liability = 0
    scenarios_no_debt = projection_scenarios(balances, 500.0, years=5)
    nw_no_debt_m0 = scenarios_no_debt["moderate"][0]["net_worth"]

    # With a debt schedule: 100k outstanding, declining
    debt_sched = [100_000.0 - 500 * m for m in range(5 * 12 + 1)]
    debt_sched = [max(0, v) for v in debt_sched]
    scenarios_with_debt = projection_scenarios(
        balances, 500.0, years=5, debt_schedule=debt_sched
    )
    nw_with_debt_m0 = scenarios_with_debt["moderate"][0]["net_worth"]

    # With debt schedule, net worth at month 0 is lower (debt subtracted)
    assert nw_with_debt_m0 < nw_no_debt_m0


def test_projection_without_debt_schedule_unchanged():
    """Omitting debt_schedule (None) gives same result as before this feature."""
    from finance.forecast import projection_scenarios

    balances = {"cash": 50_000.0, "liability": -20_000.0}
    original = projection_scenarios(balances, 500.0, years=5)
    # liability is already in balances as negative; net worth = 50000 - 20000 = 30000
    assert original["moderate"][0]["net_worth"] == pytest.approx(30_000.0, abs=1.0)
