"""Tests for budget.py — period progress helpers, load_budgets, status_for_period."""

from __future__ import annotations

import json
import tempfile
from datetime import date
from pathlib import Path

import pytest

from finance.budget import (
    BudgetStatus,
    calendar_period_progress,
    cycle_period_progress,
    default_period_value,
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
    # Cycle "2026-05" = 20 Apr → 19 May. Start of cycle = 20 Apr.
    result = cycle_period_progress("2026-05", today=date(2026, 4, 20))
    assert result["start"] == "2026-04-20"
    assert result["end"] == "2026-05-19"
    assert result["days_elapsed"] == 1


def test_cycle_progress_mid():
    result = cycle_period_progress("2026-05", today=date(2026, 5, 4))
    assert result["days_elapsed"] == 15  # Apr 20 → May 4 = 15 days elapsed


def test_cycle_progress_end():
    result = cycle_period_progress("2026-05", today=date(2026, 5, 19))
    assert result["days_elapsed"] == result["days_in_period"]


def test_cycle_progress_january_wraps_year():
    # Cycle "2026-01" = 20 Dec 2025 → 19 Jan 2026
    result = cycle_period_progress("2026-01", today=date(2025, 12, 20))
    assert result["start"] == "2025-12-20"
    assert result["end"] == "2026-01-19"
    assert result["days_elapsed"] == 1


# ---------------------------------------------------------------------------
# load_budgets
# ---------------------------------------------------------------------------


def test_load_budgets_basic(tmp_path: Path):
    data = {"_comment": "ignore me", "_period": "cycle", "Groceries": 800, "Transport": 200}
    p = tmp_path / "budgets.json"
    p.write_text(json.dumps(data))
    budgets, period = load_budgets(p)
    assert period == "cycle"
    assert budgets == {"Groceries": 800.0, "Transport": 200.0}


def test_load_budgets_default_period(tmp_path: Path):
    data = {"Groceries": 500}
    p = tmp_path / "budgets.json"
    p.write_text(json.dumps(data))
    budgets, period = load_budgets(p)
    assert period == "calendar"


def test_load_budgets_missing_file(tmp_path: Path):
    budgets, period = load_budgets(tmp_path / "nonexistent.json")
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
    }


def test_status_for_period_basic():
    txns = [
        _make_txn(-120.0, "Groceries"),
        _make_txn(-60.0, "Groceries"),
        _make_txn(-40.0, "Transport"),
    ]
    budgets = {"Groceries": 500.0, "Transport": 100.0}
    rows = status_for_period(txns, budgets, period="calendar", period_value="2026-04")

    by_cat = {r.category: r for r in rows}
    assert by_cat["Groceries"].spent == pytest.approx(180.0)
    assert by_cat["Groceries"].remaining == pytest.approx(320.0)
    assert by_cat["Transport"].spent == pytest.approx(40.0)


def test_status_for_period_no_spend():
    txns = [_make_txn(2000.0, "Income", category_source="rule")]
    budgets = {"Groceries": 500.0}
    rows = status_for_period(txns, budgets, period="calendar", period_value="2026-04")
    assert rows[0].spent == 0.0


def test_status_for_period_cycle_filter():
    txns = [
        _make_txn(-100.0, "Groceries", pay_cycle="2026-04"),
        _make_txn(-200.0, "Groceries", pay_cycle="2026-05"),
    ]
    budgets = {"Groceries": 500.0}
    rows = status_for_period(txns, budgets, period="cycle", period_value="2026-04")
    assert rows[0].spent == pytest.approx(100.0)


def test_status_sorted_by_pct_used():
    txns = [
        _make_txn(-90.0, "Groceries"),   # 90/100 = 90%
        _make_txn(-40.0, "Transport"),   # 40/200 = 20%
    ]
    budgets = {"Groceries": 100.0, "Transport": 200.0}
    rows = status_for_period(txns, budgets, period="calendar", period_value="2026-04")
    assert rows[0].category == "Groceries"
    assert rows[1].category == "Transport"


def test_budget_status_dataclass():
    b = BudgetStatus(category="Groceries", budget=500.0, spent=250.0)
    assert b.remaining == pytest.approx(250.0)
    assert b.pct_used == pytest.approx(50.0)


def test_budget_status_zero_budget():
    b = BudgetStatus(category="Travel", budget=0.0, spent=0.0)
    assert b.pct_used == 0.0
