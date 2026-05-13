"""Tests for finance/debt.py — pure unit tests, no I/O."""

from __future__ import annotations

import json
import math
from datetime import date
from pathlib import Path

import pytest

from finance.debt import (
    Debt,
    amortise,
    debt_paydown_schedule,
    debt_summary,
    load_debt_payments_map,
    load_debts,
    months_to_payoff,
    payments_in_period,
    payoff_date_from_months,
    resolve_current_balance,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

FIXTURES_DIR = Path(__file__).parent / "fixtures"
SAMPLE_DEBTS_FILE = FIXTURES_DIR / "sample_debts.json"


def _make_debt(
    name="Test Loan",
    dtype="personal_loan",
    balance=10000.0,
    rate=0.06,
    monthly_payment=200.0,
    **kwargs,
) -> Debt:
    return Debt(
        name=name,
        type=dtype,
        balance=balance,
        rate=rate,
        monthly_payment=monthly_payment,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# load_debts
# ---------------------------------------------------------------------------


def test_load_debts_from_fixture():
    debts = load_debts(SAMPLE_DEBTS_FILE)
    assert len(debts) == 3
    names = [d.name for d in debts]
    assert "Home Loan" in names
    assert "Visa" in names
    assert "Student Loan" in names


def test_load_debts_skips_comment_only_entry(tmp_path):
    f = tmp_path / "debts.json"
    f.write_text(json.dumps([{"_comment": "template only"}]))
    assert load_debts(f) == []


def test_load_debts_empty_array(tmp_path):
    f = tmp_path / "debts.json"
    f.write_text("[]")
    assert load_debts(f) == []


def test_load_debts_missing_file(tmp_path):
    assert load_debts(tmp_path / "nonexistent.json") == []


def test_load_debts_bad_type_raises(tmp_path):
    f = tmp_path / "debts.json"
    f.write_text(json.dumps([{"name": "Bad", "type": "spaceship", "balance": 1000, "rate": 0.05, "monthly_payment": 50}]))
    with pytest.raises(RuntimeError, match="unknown type"):
        load_debts(f)


def test_load_debts_balance_stored_positive(tmp_path):
    f = tmp_path / "debts.json"
    f.write_text(json.dumps([{"name": "CC", "type": "credit_card", "balance": -500.0, "rate": 0.2, "monthly_payment": 50}]))
    debts = load_debts(f)
    assert debts[0].balance == 500.0


# ---------------------------------------------------------------------------
# months_to_payoff
# ---------------------------------------------------------------------------


def test_months_to_payoff_zero_balance():
    assert months_to_payoff(0.0, 0.06, 200.0) == 0


def test_months_to_payoff_zero_payment():
    assert months_to_payoff(10000.0, 0.06, 0.0) is None


def test_months_to_payoff_payment_below_interest():
    # Monthly interest = 10000 * 0.12 / 12 = 100; payment of 50 can't amortise
    assert months_to_payoff(10000.0, 0.12, 50.0) is None


def test_months_to_payoff_zero_rate():
    # 1000 / 100 = 10 months
    assert months_to_payoff(1000.0, 0.0, 100.0) == 10


def test_months_to_payoff_partial_last_payment():
    # 1050 / 100 → 11 months (10 full + 1 remainder)
    assert months_to_payoff(1050.0, 0.0, 100.0) == 11


def test_months_to_payoff_known_mortgage():
    """Verify against a hand-computed example.

    $400,000 at 6.5% p.a., $2,700/mo
    n = -log(1 - r*P/c) / log(1+r) ≈ 300.23 → 301 months (25.1 years)
    We accept ±3 months tolerance for floating-point/ceiling rounding.
    """
    m = months_to_payoff(400_000, 0.065, 2700.0)
    assert m is not None
    assert abs(m - 301) <= 3


def test_months_to_payoff_credit_card():
    """$5,000 at 20.95% p.a., $200/mo — should amortise in ~33 months."""
    m = months_to_payoff(5000.0, 0.2095, 200.0)
    assert m is not None
    assert 28 <= m <= 38


# ---------------------------------------------------------------------------
# amortise
# ---------------------------------------------------------------------------


def test_amortise_zero_rate():
    """$1000 at 0% with $200/mo — should be 1000, 800, 600, 400, 200, 0."""
    sched = amortise(1000.0, 0.0, 200.0, 5)
    assert sched[0] == 1000.0
    assert sched[5] == 0.0
    assert sched[3] == pytest.approx(400.0, abs=0.01)


def test_amortise_length():
    sched = amortise(5000.0, 0.06, 200.0, 12)
    assert len(sched) == 13  # months + 1


def test_amortise_hand_verified():
    """One payment: $10,000 at 12% p.a., $1,000/mo.

    After month 1:
        interest = 10000 * 0.01 = 100
        principal = 900
        remaining = 9100
    """
    sched = amortise(10_000.0, 0.12, 1_000.0, 1)
    assert sched[1] == pytest.approx(9100.0, abs=0.02)


def test_amortise_never_goes_negative():
    sched = amortise(1000.0, 0.0, 300.0, 5)
    assert all(v >= 0 for v in sched)


def test_amortise_stays_at_zero_after_payoff():
    sched = amortise(500.0, 0.0, 300.0, 5)
    # After 2 payments balance reaches 0; stays there
    assert sched[3] == 0.0
    assert sched[5] == 0.0


# ---------------------------------------------------------------------------
# resolve_current_balance
# ---------------------------------------------------------------------------


def test_resolve_static_balance():
    debt = _make_debt(balance=5000.0)
    assert resolve_current_balance(debt, []) == 5000.0


def test_resolve_akahu_id_found():
    debt = _make_debt(balance=5000.0, akahu_account_id="acc_123")
    snapshot = [{"akahu_id": "acc_123", "balance": 4200.0, "name": "Visa"}]
    assert resolve_current_balance(debt, snapshot) == 4200.0


def test_resolve_akahu_id_absent_falls_back():
    debt = _make_debt(balance=5000.0, akahu_account_id="acc_missing")
    assert resolve_current_balance(debt, []) == 5000.0


def test_resolve_negative_akahu_balance_stored_positive():
    debt = _make_debt(balance=1000.0, akahu_account_id="acc_cc")
    snapshot = [{"akahu_id": "acc_cc", "balance": -800.0, "name": "Credit Card"}]
    assert resolve_current_balance(debt, snapshot) == 800.0


# ---------------------------------------------------------------------------
# payments_in_period
# ---------------------------------------------------------------------------


def test_payments_in_period_matched():
    debt = _make_debt(name="Home Loan")
    txns = [
        {"date": "2026-01-15", "description": "MORTGAGE PAYMENT", "amount": -2700.0},
        {"date": "2026-01-10", "description": "GROCERY STORE", "amount": -80.0},
    ]
    debt_map = [{"debt": "Home Loan", "pattern": "MORTGAGE"}]
    total = payments_in_period(txns, debt_map, debt, "2026-01-01", "2026-01-31")
    assert total == pytest.approx(2700.0, abs=0.01)


def test_payments_in_period_no_map():
    debt = _make_debt(name="Home Loan")
    txns = [{"date": "2026-01-15", "description": "MORTGAGE PAYMENT", "amount": -2700.0}]
    total = payments_in_period(txns, [], debt, "2026-01-01", "2026-01-31")
    assert total == 0.0


def test_payments_in_period_out_of_range():
    debt = _make_debt(name="Home Loan")
    txns = [{"date": "2025-12-01", "description": "MORTGAGE PAYMENT", "amount": -2700.0}]
    debt_map = [{"debt": "Home Loan", "pattern": "MORTGAGE"}]
    total = payments_in_period(txns, debt_map, debt, "2026-01-01", "2026-01-31")
    assert total == 0.0


def test_payments_in_period_auto_deducted():
    debt = _make_debt(name="Student Loan", auto_deducted=True)
    txns = [{"date": "2026-01-15", "description": "STUDYLOAN", "amount": -300.0}]
    debt_map = [{"debt": "Student Loan", "pattern": "STUDYLOAN"}]
    total = payments_in_period(txns, debt_map, debt, "2026-01-01", "2026-01-31")
    assert total == 0.0  # auto_deducted — never appears as a transaction


# ---------------------------------------------------------------------------
# debt_summary — empty case
# ---------------------------------------------------------------------------


def test_debt_summary_empty_returns_well_formed():
    result = debt_summary([], [], [], [])
    assert result["has_debts"] is False
    assert result["total_owed"] == 0.0
    assert result["weighted_avg_rate"] == 0.0
    assert result["total_min_payments"] == 0.0
    assert result["total_paid_cycle"] == 0.0
    assert result["debts"] == []


# ---------------------------------------------------------------------------
# debt_summary — with debts
# ---------------------------------------------------------------------------


def test_debt_summary_totals():
    d1 = _make_debt(name="Loan A", balance=10_000.0, rate=0.05, monthly_payment=300.0)
    d2 = _make_debt(name="Loan B", balance=5_000.0, rate=0.10, monthly_payment=150.0)
    result = debt_summary([d1, d2], [], [], [])
    assert result["has_debts"] is True
    assert result["total_owed"] == pytest.approx(15_000.0, abs=0.01)
    assert result["total_min_payments"] == pytest.approx(450.0, abs=0.01)
    # Weighted avg rate = (10000*0.05 + 5000*0.10) / 15000 = 1000/15000 = 0.0667
    assert result["weighted_avg_rate"] == pytest.approx(1000 / 15000, abs=0.001)


def test_debt_summary_payoff_date_present():
    d = _make_debt(balance=12_000.0, rate=0.06, monthly_payment=500.0)
    result = debt_summary([d], [], [], [], today=date(2026, 1, 1))
    row = result["debts"][0]
    assert row["payoff_date"] is not None
    # Sanity: payoff should be in the future
    assert row["payoff_date"] > "2026-01-01"


def test_debt_summary_never_payoff_when_payment_too_low():
    # 10000 at 24% — monthly interest = 200; payment of 100 → never
    d = _make_debt(balance=10_000.0, rate=0.24, monthly_payment=100.0)
    result = debt_summary([d], [], [], [])
    row = result["debts"][0]
    assert row["months_left"] is None
    assert row["payoff_date"] is None


# ---------------------------------------------------------------------------
# debt_paydown_schedule
# ---------------------------------------------------------------------------


def test_debt_paydown_schedule_empty():
    schedule = debt_paydown_schedule([], 12)
    assert len(schedule) == 13  # months + 1
    assert all(v == 0.0 for v in schedule)


def test_debt_paydown_schedule_decreases():
    d = _make_debt(balance=10_000.0, rate=0.06, monthly_payment=500.0)
    schedule = debt_paydown_schedule([d], 12)
    assert schedule[0] == pytest.approx(10_000.0, abs=1.0)
    assert schedule[12] < schedule[0]  # balance should decrease


def test_debt_paydown_schedule_length():
    d = _make_debt(balance=5_000.0, rate=0.0, monthly_payment=100.0)
    schedule = debt_paydown_schedule([d], 24)
    assert len(schedule) == 25


def test_debt_paydown_schedule_multiple_debts():
    d1 = _make_debt(name="D1", balance=5_000.0, rate=0.0, monthly_payment=500.0)
    d2 = _make_debt(name="D2", balance=3_000.0, rate=0.0, monthly_payment=300.0)
    schedule = debt_paydown_schedule([d1, d2], 12)
    assert schedule[0] == pytest.approx(8_000.0, abs=0.01)
    # After 10 months both paid down: 5000-5000=0, 3000-3000=0
    assert schedule[10] == 0.0


# ---------------------------------------------------------------------------
# payoff_date_from_months
# ---------------------------------------------------------------------------


def test_payoff_date_advances_correctly():
    d = payoff_date_from_months(12, today=date(2026, 1, 1))
    assert d == date(2027, 1, 1)


def test_payoff_date_rolls_year():
    d = payoff_date_from_months(24, today=date(2026, 6, 1))
    assert d == date(2028, 6, 1)
