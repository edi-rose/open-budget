"""Tests for pure transform functions: dates, accounts, transactions."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

import pytest

from finance.config import to_calendar_month, to_pay_cycle
from finance.transform import (
    balance_snapshot,
    group_transactions_by_month,
    normalise_accounts,
    normalise_transactions,
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def raw_accounts() -> list[dict]:
    return json.loads((FIXTURES / "sample_akahu_accounts.json").read_text())


@pytest.fixture
def raw_transactions() -> list[dict]:
    return json.loads((FIXTURES / "sample_akahu_transactions.json").read_text())


@pytest.fixture
def account_map() -> dict[str, dict[str, str]]:
    return {
        "acc_test_spending": {"owner": "edi", "display_name": "Co-op Spending"},
        "acc_test_savings": {"owner": "edi", "display_name": "Co-op Savings"},
    }


# ---------------------------------------------------------------------------
# Pay-cycle math (the most fiddly part of the project)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("d, expected", [
    (date(2026, 4, 1),  "2026-04"),  # mid-cycle
    (date(2026, 4, 18), "2026-04"),  # last day of cycle (day before pay)
    (date(2026, 4, 19), "2026-05"),  # pay day — first day of next cycle
    (date(2026, 4, 20), "2026-05"),  # day after pay, still in new cycle
    (date(2026, 4, 30), "2026-05"),
    (date(2026, 12, 18), "2026-12"),  # last day of December cycle
    (date(2026, 12, 19), "2027-01"),  # pay day — year boundary
    (date(2026, 12, 20), "2027-01"),
    (date(2027, 1, 18),  "2027-01"),  # last day of January cycle
    (date(2027, 1, 19),  "2027-02"),  # pay day
])
def test_to_pay_cycle(d, expected):
    assert to_pay_cycle(d) == expected


def test_to_pay_cycle_accepts_datetime():
    assert to_pay_cycle(datetime(2026, 4, 20, 14, 30)) == "2026-05"


def test_to_calendar_month():
    assert to_calendar_month(date(2026, 4, 20)) == "2026-04"


# ---------------------------------------------------------------------------
# Account normalisation
# ---------------------------------------------------------------------------


def test_normalise_accounts_uses_config_overrides(raw_accounts, account_map):
    out = normalise_accounts(raw_accounts, account_map)
    # 3 accounts in fixture: spending, savings, home_loan
    assert len(out) == 3
    by_id = {a["id"]: a for a in out}
    assert by_id["acc_test_spending"]["display_name"] == "Co-op Spending"
    assert by_id["acc_test_spending"]["owner"] == "edi"
    assert by_id["acc_test_spending"]["balance"] == 1234.56


def test_normalise_accounts_falls_back_to_bank_plus_name(raw_accounts):
    out = normalise_accounts(raw_accounts, account_map={})
    by_id = {a["id"]: a for a in out}
    assert by_id["acc_test_spending"]["display_name"] == "Co-operative Bank — Spending"
    # Falls back to OWNER_DEFAULT (which is "edi")
    assert by_id["acc_test_spending"]["owner"] == "edi"


def test_normalise_accounts_sorted_for_stable_diff(raw_accounts, account_map):
    out = normalise_accounts(raw_accounts, account_map)
    # Sorted by (owner, display_name); home loan falls back to "ANZ — Home Loan"
    display_names = [a["display_name"] for a in out]
    assert display_names == sorted(display_names)


# ---------------------------------------------------------------------------
# Transaction normalisation
# ---------------------------------------------------------------------------


def test_normalise_transactions_shape(raw_transactions, raw_accounts, account_map):
    accounts = normalise_accounts(raw_accounts, account_map)
    out = normalise_transactions(raw_transactions, accounts, fetched_at="2026-05-08T12:00:00+00:00")

    # Fixture has 14 rows (original 8 + 6 new transfer scenario rows)
    assert len(out) == 14
    expected_keys = {
        "id", "date", "calendar_month", "pay_cycle", "owner",
        "account_id", "account", "description", "merchant",
        "amount", "akahu_category", "fetched_at",
        # schema v2 transfer fields
        "transfer_role", "transfer_kind", "counter_account_id",
        "transfer_pair_id", "transfer_confidence",
    }
    assert set(out[0].keys()) == expected_keys


def test_normalise_transactions_pay_cycle_assignment(raw_transactions, raw_accounts, account_map):
    accounts = normalise_accounts(raw_accounts, account_map)
    out = normalise_transactions(raw_transactions, accounts, fetched_at="x")
    by_id = {t["id"]: t for t in out}
    # April 18 → April pay cycle (last day before the 19th boundary)
    assert by_id["trans_004"]["pay_cycle"] == "2026-04"
    # April 20 (Mero salary) → May pay cycle (20 >= 19)
    assert by_id["trans_005"]["pay_cycle"] == "2026-05"
    # Calendar months unaffected
    assert by_id["trans_005"]["calendar_month"] == "2026-04"


def test_normalise_transactions_amount_rounded(raw_transactions, raw_accounts, account_map):
    accounts = normalise_accounts(raw_accounts, account_map)
    out = normalise_transactions(raw_transactions, accounts, fetched_at="x")
    for t in out:
        # amount has at most 2 decimals
        assert round(t["amount"], 2) == t["amount"]


def test_normalise_transactions_sorted_by_date_then_id(raw_transactions, raw_accounts, account_map):
    accounts = normalise_accounts(raw_accounts, account_map)
    out = normalise_transactions(raw_transactions, accounts, fetched_at="x")
    keys = [(t["date"], t["id"]) for t in out]
    assert keys == sorted(keys)


def test_group_transactions_by_month(raw_transactions, raw_accounts, account_map):
    accounts = normalise_accounts(raw_accounts, account_map)
    out = normalise_transactions(raw_transactions, accounts, fetched_at="x")
    grouped = group_transactions_by_month(out)
    assert sorted(grouped.keys()) == ["2026-04", "2026-05"]
    assert len(grouped["2026-04"]) == 6
    # May: trans_007/008 (original) + trans_009-014 (6 new transfer scenario rows)
    assert len(grouped["2026-05"]) == 8


# ---------------------------------------------------------------------------
# Balance snapshot
# ---------------------------------------------------------------------------


def test_balance_snapshot(raw_accounts, account_map):
    accounts = normalise_accounts(raw_accounts, account_map)
    snap = balance_snapshot(accounts, snapshot_date=date(2026, 5, 8))
    # 3 accounts in fixture now
    assert len(snap) == 3
    assert snap[0]["date"] == "2026-05-08"
    assert snap[0]["pay_cycle"] == "2026-05"
    assert snap[0]["source"] == "akahu"
