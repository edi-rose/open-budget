"""Tests for spending rollups and budget status."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from finance.budget import (
    BudgetStatus,
    calendar_period_progress,
    cycle_period_progress,
    status_for_period,
)
from finance.categorise import apply_rules, load_rules
from finance.spending import (
    by_category,
    by_top_merchant,
    filter_by_calendar_month,
    filter_by_pay_cycle,
    filter_by_range,
    is_income,
    is_spend,
    totals,
    trend_by_category,
)
from finance.transform import normalise_accounts, normalise_transactions

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def categorised() -> list[dict]:
    raw_accounts = json.loads((FIXTURES / "sample_akahu_accounts.json").read_text())
    raw_txns = json.loads((FIXTURES / "sample_akahu_transactions.json").read_text())
    account_map = {
        "acc_test_spending": {"owner": "edi", "display_name": "Co-op Spending"},
        "acc_test_savings": {"owner": "edi", "display_name": "Co-op Savings"},
    }
    accounts = normalise_accounts(raw_accounts, account_map)
    txns = normalise_transactions(raw_txns, accounts, fetched_at="x")
    return apply_rules(txns, load_rules())


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------


def test_is_spend_excludes_income(categorised):
    income = [t for t in categorised if is_income(t)]
    assert len(income) == 1
    assert income[0]["id"] == "trans_005"
    assert not is_spend(income[0])


def test_is_spend_excludes_positive_non_income(categorised):
    # trans_008 is +200 with no rule match — should be neither spend nor income
    by_id = {t["id"]: t for t in categorised}
    assert not is_spend(by_id["trans_008"])
    assert not is_income(by_id["trans_008"])


def test_filter_by_calendar_month(categorised):
    apr = filter_by_calendar_month(categorised, "2026-04")
    assert len(apr) == 6
    assert all(t["calendar_month"] == "2026-04" for t in apr)


def test_filter_by_pay_cycle_handles_20th_boundary(categorised):
    # April salary on the 20th lives in the May pay cycle
    may_cycle = filter_by_pay_cycle(categorised, "2026-05")
    ids = {t["id"] for t in may_cycle}
    assert "trans_005" in ids   # salary (Apr 20)
    assert "trans_006" in ids   # Uber Eats (Apr 25)
    assert "trans_007" in ids   # Mystery Cafe (May 2)
    assert "trans_001" not in ids  # Apr 5 → April cycle


def test_filter_by_range(categorised):
    sliced = filter_by_range(categorised, from_="2026-04-15", to="2026-04-25")
    assert len(sliced) == 4  # trans 003, 004, 005, 006
    sliced = filter_by_range(categorised, owner="edi")
    assert all(t["owner"] == "edi" for t in sliced)
    sliced = filter_by_range(categorised, category="Groceries")
    assert {t["id"] for t in sliced} == {"trans_001", "trans_002"}


# ---------------------------------------------------------------------------
# Rollups
# ---------------------------------------------------------------------------


def test_by_category_sums_spend_only(categorised):
    apr = filter_by_calendar_month(categorised, "2026-04")
    rows = by_category(apr, top_level_only=True)
    by_cat = {r["category"]: r for r in rows}
    # Groceries: 45.20 + 89.95 = 135.15
    assert by_cat["Groceries"]["total"] == 135.15
    assert by_cat["Groceries"]["count"] == 2
    # No Income row in spend rollup
    assert "Income" not in by_cat


def test_by_category_subcategories(categorised):
    apr = filter_by_calendar_month(categorised, "2026-04")
    rows = by_category(apr, top_level_only=False)
    cats = {r["category"] for r in rows}
    assert "Transport > Petrol" in cats
    assert "Bills > Subscriptions" in cats
    assert "Eating Out > Delivery" in cats


def test_by_top_merchant(categorised):
    rows = by_top_merchant(categorised, n=3)
    assert len(rows) == 3
    # Sorted by total descending
    totals_ = [r["total"] for r in rows]
    assert totals_ == sorted(totals_, reverse=True)


def test_totals(categorised):
    apr = filter_by_calendar_month(categorised, "2026-04")
    t = totals(apr)
    assert t["spend_total"] == 45.20 + 89.95 + 72.50 + 15.99 + 38.50
    assert t["income_total"] == 5474.82
    assert t["spend_count"] == 5
    assert t["income_count"] == 1
    assert t["net"] == round(t["income_total"] - t["spend_total"], 2)


def test_trend_by_category(categorised):
    matrix = trend_by_category(categorised, months=12, period="calendar", top_level_only=True)
    assert matrix["periods"] == ["2026-04", "2026-05"]
    by_cat = {r["category"]: r for r in matrix["rows"]}
    assert by_cat["Groceries"]["2026-04"] == 135.15
    assert by_cat["Groceries"]["2026-05"] == 0.0


# ---------------------------------------------------------------------------
# Budget status
# ---------------------------------------------------------------------------


def test_status_for_period(categorised):
    budgets = {"Groceries": 800, "Transport": 250, "Bills": 400, "Eating Out": 300}
    rows = status_for_period(categorised, budgets, period="calendar", period_value="2026-04")
    by_cat = {r.category: r for r in rows}
    assert isinstance(by_cat["Groceries"], BudgetStatus)
    assert by_cat["Groceries"].spent == 135.15
    assert by_cat["Groceries"].remaining == round(800 - 135.15, 2)
    assert by_cat["Groceries"].pct_used == round(100 * 135.15 / 800, 1)


def test_status_for_period_zero_budget_no_div_by_zero(categorised):
    rows = status_for_period(categorised, {"Travel": 0}, period="calendar", period_value="2026-04")
    assert rows[0].pct_used == 0.0


def test_calendar_period_progress():
    p = calendar_period_progress("2026-04", today=date(2026, 4, 15))
    assert p["days_in_period"] == 30
    assert p["days_elapsed"] == 15
    assert p["pct_elapsed"] == 50.0


def test_calendar_period_progress_clamps():
    before = calendar_period_progress("2026-04", today=date(2026, 3, 1))
    assert before["days_elapsed"] == 0
    after = calendar_period_progress("2026-04", today=date(2026, 12, 1))
    assert after["days_elapsed"] == 30


def test_cycle_period_progress_handles_year_boundary():
    p = cycle_period_progress("2027-01", today=date(2027, 1, 1))
    assert p["start"] == "2026-12-20"
    assert p["end"] == "2027-01-19"
