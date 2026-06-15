"""Tests for budget.py — period progress helpers, load_budgets, status_for_period."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from finance.budget import (
    BudgetStatus,
    budgets_for_owner,
    calendar_period_progress,
    cycle_period_progress,
    load_budgets,
    status_for_period,
)

# ---------------------------------------------------------------------------
# calendar_period_progress
# ---------------------------------------------------------------------------


def test_calendar_progress_start_of_month():
    result = calendar_period_progress("2026-04", today=date(2026, 4, 1))
    assert result["days_elapsed"] == 1
    assert result["days_in_period"] == 30
    assert result["start"] == "2026-04-01"
    assert result["end"] == "2026-04-30"


def test_calendar_progress_mid_month():
    result = calendar_period_progress("2026-04", today=date(2026, 4, 15))
    assert result["days_elapsed"] == 15
    assert round(result["pct_elapsed"], 0) == 50.0


def test_calendar_progress_end_of_month():
    result = calendar_period_progress("2026-04", today=date(2026, 4, 30))
    assert result["days_elapsed"] == 30
    assert result["pct_elapsed"] == 100.0


def test_calendar_progress_before_period():
    result = calendar_period_progress("2026-04", today=date(2026, 3, 15))
    assert result["days_elapsed"] == 0


def test_calendar_progress_after_period():
    result = calendar_period_progress("2026-04", today=date(2026, 5, 10))
    assert result["days_elapsed"] == result["days_in_period"]
    assert result["pct_elapsed"] == 100.0


def test_calendar_progress_february_leap():
    result = calendar_period_progress("2024-02", today=date(2024, 2, 29))
    assert result["days_in_period"] == 29
    assert result["days_elapsed"] == 29


# ---------------------------------------------------------------------------
# cycle_period_progress
# ---------------------------------------------------------------------------


def test_cycle_progress_start():
    # Cycle "2026-05" = 19 Apr → 18 May. Pay day (Apr 19) = day 1.
    result = cycle_period_progress("2026-05", today=date(2026, 4, 19))
    assert result["start"] == "2026-04-19"
    assert result["end"] == "2026-05-18"
    assert result["days_elapsed"] == 1


def test_cycle_progress_mid():
    result = cycle_period_progress("2026-05", today=date(2026, 5, 4))
    assert result["days_elapsed"] == 16  # Apr 19 → May 4 = 16 days elapsed


def test_cycle_progress_end():
    result = cycle_period_progress("2026-05", today=date(2026, 5, 18))
    assert result["days_elapsed"] == result["days_in_period"]


def test_cycle_progress_january_wraps_year():
    # Cycle "2026-01" = 19 Dec 2025 → 18 Jan 2026
    result = cycle_period_progress("2026-01", today=date(2025, 12, 19))
    assert result["start"] == "2025-12-19"
    assert result["end"] == "2026-01-18"
    assert result["days_elapsed"] == 1


# ---------------------------------------------------------------------------
# load_budgets
# ---------------------------------------------------------------------------


def test_load_budgets_basic(tmp_path: Path):
    data = {"_comment": "ignore me", "_period": "cycle", "Groceries": 800, "Transport": 200}
    p = tmp_path / "budgets.json"
    p.write_text(json.dumps(data))
    budgets, period, _ = load_budgets(p)
    assert period == "cycle"
    assert budgets == {"Groceries": 800.0, "Transport": 200.0}


def test_load_budgets_default_period(tmp_path: Path):
    data = {"Groceries": 500}
    p = tmp_path / "budgets.json"
    p.write_text(json.dumps(data))
    budgets, period, _ = load_budgets(p)
    assert period == "calendar"


def test_load_budgets_missing_file(tmp_path: Path):
    budgets, period, _ = load_budgets(tmp_path / "nonexistent.json")
    assert budgets == {}
    assert period == "calendar"


def test_load_budgets_invalid_type(tmp_path: Path):
    p = tmp_path / "budgets.json"
    p.write_text(json.dumps([1, 2, 3]))
    with pytest.raises(RuntimeError):
        load_budgets(p)


# ---------------------------------------------------------------------------
# status_for_period
# ---------------------------------------------------------------------------


def _make_txn(
    amount: float,
    category: str,
    *,
    owner: str = "edi",
    calendar_month: str = "2026-04",
    pay_cycle: str = "2026-04",
    category_source: str = "rule",
) -> dict:
    top = category.split(" > ")[0]
    return {
        "amount": amount,
        "final_category": category,
        "final_category_top": top,
        "category_source": category_source,
        "calendar_month": calendar_month,
        "pay_cycle": pay_cycle,
        "owner": owner,
    }


def test_status_for_period_basic():
    txns = [
        _make_txn(-120.0, "Groceries"),
        _make_txn(-60.0, "Groceries"),
        _make_txn(-40.0, "Transport"),
    ]
    # status_for_period now requires plain-key budgets and an explicit owner.
    budgets = {"Groceries": 500.0, "Transport": 100.0}
    rows = status_for_period(txns, budgets, period="calendar", period_value="2026-04", owner="edi")

    by_cat = {r.category: r for r in rows}
    assert by_cat["Groceries"].spent == pytest.approx(180.0)
    assert by_cat["Groceries"].remaining == pytest.approx(320.0)
    assert by_cat["Transport"].spent == pytest.approx(40.0)


def test_status_for_period_no_spend():
    txns = [_make_txn(2000.0, "Income", category_source="rule")]
    budgets = {"Groceries": 500.0}
    rows = status_for_period(txns, budgets, period="calendar", period_value="2026-04", owner="edi")
    assert rows[0].spent == 0.0


def test_status_for_period_cycle_filter():
    txns = [
        _make_txn(-100.0, "Groceries", pay_cycle="2026-04"),
        _make_txn(-200.0, "Groceries", pay_cycle="2026-05"),
    ]
    budgets = {"Groceries": 500.0}
    rows = status_for_period(txns, budgets, period="cycle", period_value="2026-04", owner="edi")
    assert rows[0].spent == pytest.approx(100.0)


def test_status_sorted_by_pct_used():
    txns = [
        _make_txn(-90.0, "Groceries"),   # 90/100 = 90%
        _make_txn(-40.0, "Transport"),   # 40/200 = 20%
    ]
    budgets = {"Groceries": 100.0, "Transport": 200.0}
    rows = status_for_period(txns, budgets, period="calendar", period_value="2026-04", owner="edi")
    assert rows[0].category == "Groceries"
    assert rows[1].category == "Transport"


def test_budget_status_dataclass():
    b = BudgetStatus(category="Groceries", budget=500.0, spent=250.0)
    assert b.remaining == pytest.approx(250.0)
    assert b.pct_used == pytest.approx(50.0)


def test_budget_status_zero_budget():
    b = BudgetStatus(category="Travel", budget=0.0, spent=0.0)
    assert b.pct_used == 0.0


# ---------------------------------------------------------------------------
# budgets_for_owner
# ---------------------------------------------------------------------------


def test_budgets_for_owner_global_only():
    """When there are no owner-specific keys, all global budgets are returned."""
    budgets = {"Groceries": 800.0, "Transport": 200.0}
    result = budgets_for_owner(budgets, "edi")
    assert result == {"Groceries": 800.0, "Transport": 200.0}


def test_budgets_for_owner_specific_overrides_global():
    budgets = {"Groceries": 800.0, "Groceries:edi": 400.0, "Groceries:tyla": 400.0}
    edi = budgets_for_owner(budgets, "edi")
    tyla = budgets_for_owner(budgets, "tyla")
    assert edi == {"Groceries": 400.0}
    assert tyla == {"Groceries": 400.0}


def test_budgets_for_owner_mixed():
    """Category with owner key + category without owner key."""
    budgets = {
        "Groceries": 800.0,
        "Eating Out": 300.0,
        "Eating Out:edi": 150.0,
    }
    result = budgets_for_owner(budgets, "edi")
    assert result["Eating Out"] == 150.0   # owner-specific wins
    assert result["Groceries"] == 800.0    # global fallback


def test_budgets_for_owner_unknown_owner_falls_back_to_global():
    budgets = {"Groceries": 800.0, "Groceries:edi": 400.0}
    result = budgets_for_owner(budgets, "joint")
    assert result == {"Groceries": 800.0}


# ---------------------------------------------------------------------------
# status_for_period with owner filter
# ---------------------------------------------------------------------------


def _make_owned_txn(
    amount: float,
    category: str,
    owner: str,
    *,
    calendar_month: str = "2026-04",
    pay_cycle: str = "2026-04",
) -> dict:
    top = category.split(" > ")[0]
    return {
        "amount": amount,
        "final_category": category,
        "final_category_top": top,
        "category_source": "rule",
        "calendar_month": calendar_month,
        "pay_cycle": pay_cycle,
        "owner": owner,
    }


def test_status_for_period_owner_filter():
    """Each owner only sees their own transactions; budgets must be pre-resolved."""
    txns = [
        _make_owned_txn(-100.0, "Groceries", "edi"),
        _make_owned_txn(-200.0, "Groceries", "tyla"),
    ]
    raw_budgets = {"Groceries:edi": 500.0, "Groceries:tyla": 500.0}
    # Callers must pre-resolve via budgets_for_owner before passing to status_for_period.
    edi_rows = status_for_period(txns, budgets_for_owner(raw_budgets, "edi"),
                                 period="calendar", period_value="2026-04", owner="edi")
    tyla_rows = status_for_period(txns, budgets_for_owner(raw_budgets, "tyla"),
                                  period="calendar", period_value="2026-04", owner="tyla")
    assert edi_rows[0].spent == pytest.approx(100.0)
    assert tyla_rows[0].spent == pytest.approx(200.0)


def test_status_for_period_owner_isolation():
    """Transactions from other owners are excluded even when budgets overlap."""
    txns = [
        _make_owned_txn(-150.0, "Groceries", "edi"),
        _make_owned_txn(-300.0, "Groceries", "tyla"),
    ]
    # Global key — both users share the same budget amount.
    budgets = {"Groceries": 800.0}
    edi_rows = status_for_period(txns, budgets, period="calendar",
                                 period_value="2026-04", owner="edi")
    tyla_rows = status_for_period(txns, budgets, period="calendar",
                                  period_value="2026-04", owner="tyla")
    assert edi_rows[0].spent == pytest.approx(150.0)
    assert tyla_rows[0].spent == pytest.approx(300.0)
