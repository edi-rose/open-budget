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
    cycle_for_owner_at,
    filter_by_calendar_month,
    filter_by_pay_cycle,
    filter_by_range,
    is_income,
    is_internal,
    is_spend,
    totals,
    trend_by_category,
)
from finance.transform import normalise_accounts, normalise_transactions
from finance.transfers import classify_with_accounts, load_transfer_rules

FIXTURES = Path(__file__).parent / "fixtures"

_ACCOUNT_MAP = {
    "acc_test_spending":  {"owner": "edi", "display_name": "Co-op Spending",  "type": "cash"},
    "acc_test_savings":   {"owner": "edi", "display_name": "Co-op Savings",   "type": "cash"},
    "acc_test_home_loan": {"owner": "edi", "display_name": "ANZ Home Loan",   "type": "liability"},
}


@pytest.fixture
def categorised() -> list[dict]:
    raw_accounts = json.loads((FIXTURES / "sample_akahu_accounts.json").read_text())
    raw_txns = json.loads((FIXTURES / "sample_akahu_transactions.json").read_text())
    accounts = normalise_accounts(raw_accounts, _ACCOUNT_MAP)
    txns = normalise_transactions(raw_txns, accounts, fetched_at="x")
    txns = classify_with_accounts(txns, accounts, load_transfer_rules(), accounts_config=_ACCOUNT_MAP)
    return apply_rules(txns, load_rules())


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------


def test_is_spend_excludes_income(categorised):
    income = [t for t in categorised if is_income(t)]
    assert len(income) == 1
    assert income[0]["id"] == "trans_005"
    assert not is_spend(income[0])


def test_is_spend_excludes_internal_transfer(categorised):
    # trans_008 (+200 on savings) is pair-matched with trans_009 (-200 on spending)
    # → transfer_role = "internal"; must be excluded from both spend and income
    by_id = {t["id"]: t for t in categorised}
    assert not is_spend(by_id["trans_008"])
    assert not is_income(by_id["trans_008"])
    assert is_internal(by_id["trans_008"])
    # The matching debit leg is also internal
    assert is_internal(by_id["trans_009"])
    assert not is_spend(by_id["trans_009"])


def test_filter_by_calendar_month(categorised):
    apr = filter_by_calendar_month(categorised, "2026-04")
    assert len(apr) == 6
    assert all(t["calendar_month"] == "2026-04" for t in apr)


def test_filter_by_pay_cycle_handles_19th_boundary(categorised):
    # April salary on the 20th lives in the May pay cycle (20 >= 19 → next month)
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
    rows = status_for_period(categorised, budgets, period="calendar", period_value="2026-04", owner="edi")
    by_cat = {r.category: r for r in rows}
    assert isinstance(by_cat["Groceries"], BudgetStatus)
    assert by_cat["Groceries"].spent == 135.15
    assert by_cat["Groceries"].remaining == round(800 - 135.15, 2)
    assert by_cat["Groceries"].pct_used == round(100 * 135.15 / 800, 1)


def test_status_for_period_zero_budget_no_div_by_zero(categorised):
    rows = status_for_period(categorised, {"Travel": 0}, period="calendar", period_value="2026-04", owner="edi")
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
    assert p["start"] == "2026-12-19"
    assert p["end"] == "2027-01-18"


# ---------------------------------------------------------------------------
# Transfer-aware spend/income exclusions (schema v2)
# ---------------------------------------------------------------------------


def test_mortgage_payment_excluded_from_spend(categorised):
    """trans_013 (-2680 home loan payment) is pair-matched → internal, not spend."""
    by_id = {t["id"]: t for t in categorised}
    assert is_internal(by_id["trans_013"])
    assert not is_spend(by_id["trans_013"])


def test_sharesies_contribution_excluded_from_spend(categorised):
    """trans_010 (-250 Sharesies) matched by transfer_rules.json → internal, not spend."""
    by_id = {t["id"]: t for t in categorised}
    assert is_internal(by_id["trans_010"])
    assert not is_spend(by_id["trans_010"])


def test_internal_transfers_do_not_inflate_totals(categorised):
    """May totals should not include the $2680 mortgage or $200 savings sweep."""
    may = filter_by_calendar_month(categorised, "2026-05")
    t = totals(may)
    # The only genuine May spend is: trans_007 Mystery Cafe $12 + trans_011 dinner $50
    # trans_013 ($2680 mortgage) and trans_009 ($200 sweep) are internal — excluded
    assert t["spend_total"] == round(12.00 + 50.00, 2)


def test_no_internal_transactions_in_by_category(categorised):
    """by_category must never include internal transfers."""
    rows = by_category(categorised, top_level_only=False)
    # Confirm pair-matched amounts don't appear anywhere
    all_totals = [r["total"] for r in rows]
    # $2680 mortgage would dominate if it leaked through
    assert all(t < 200 for t in all_totals), f"Unexpected large total: {max(all_totals)}"


# ---------------------------------------------------------------------------
# cycle_for_owner_at
# ---------------------------------------------------------------------------


def _salary_txn(id_: str, owner: str, date_: str, cycle: str) -> dict:
    """Build a minimal salary transaction for cycle_for_owner_at tests."""
    from finance.categorise import SALARY_CATEGORY
    return {
        "id": id_,
        "account_id": "acc_any",
        "date": date_,
        "amount": 5000.0,
        "description": "Salary",
        "merchant": "Employer",
        "owner": owner,
        "pay_cycle": cycle,
        "final_category": SALARY_CATEGORY,
        "final_category_top": "Income",
        "transfer_role": "income",
        "transfer_confidence": "default",
    }


class TestCycleForOwnerAt:
    @pytest.fixture
    def edi_txns(self):
        """Three pay cycles of Edi salary data: Apr 20, May 19, Jun 19 (roughly)."""
        return [
            _salary_txn("s1", "edi", "2026-04-20", "2026-05"),
            _salary_txn("s2", "edi", "2026-05-19", "2026-06"),
            _salary_txn("s3", "edi", "2026-06-18", "2026-07"),
        ]

    def test_date_within_cycle_returns_correct_label(self, edi_txns):
        # 2026-05-10 falls between Apr-20 and May-19 pay dates → cycle 2026-05
        assert cycle_for_owner_at("2026-05-10", "edi", edi_txns) == "2026-05"

    def test_date_on_pay_day_returns_new_cycle(self, edi_txns):
        # On May-19 pay day, the new cycle 2026-06 starts
        assert cycle_for_owner_at("2026-05-19", "edi", edi_txns) == "2026-06"

    def test_date_after_last_pay_returns_latest_cycle(self, edi_txns):
        # 2026-07-05 is after the last recorded salary → returns the last cycle
        assert cycle_for_owner_at("2026-07-05", "edi", edi_txns) == "2026-07"

    def test_date_before_first_pay_falls_back(self, edi_txns):
        # 2026-03-01 is before the first salary → falls back to config formula
        result = cycle_for_owner_at("2026-03-01", "edi", edi_txns)
        # 2026-03-01 → day < 19 → calendar month 2026-03
        assert result == "2026-03"

    def test_unknown_owner_falls_back_to_formula(self, edi_txns):
        # "tyla" has no salary data in edi_txns → falls back to formula
        result = cycle_for_owner_at("2026-04-10", "tyla", edi_txns)
        # 2026-04-10 → day < 19 → 2026-04
        assert result == "2026-04"

    def test_empty_txns_falls_back(self):
        result = cycle_for_owner_at("2026-04-10", "edi", [])
        assert result == "2026-04"

    def test_owner_isolation(self, edi_txns):
        """Adding Tyla salary data doesn't affect Edi's cycle lookups."""
        tyla_txns = [_salary_txn("t1", "tyla", "2026-04-01", "2026-04")]
        all_txns = edi_txns + tyla_txns
        # Edi still gets the same result
        assert cycle_for_owner_at("2026-05-10", "edi", all_txns) == "2026-05"
        # Tyla gets her own cycle label
        assert cycle_for_owner_at("2026-04-15", "tyla", all_txns) == "2026-04"
