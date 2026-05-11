"""Tests for net_worth.py — snapshot building, aggregation, trend series."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from finance.net_worth import (
    _account_type_from_akahu,
    build_snapshot,
    load_manual_accounts,
    load_snapshot_series,
    net_worth_totals,
    update_manual_last_value,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


AKAHU_ACCOUNTS = [
    {"id": "acc_1", "display_name": "Co-op Bank", "owner": "edi", "balance": 629.93, "type": "CHECKING"},
    {"id": "acc_2", "display_name": "Sharesies — Investments", "owner": "edi", "balance": 2096.61, "type": "INVESTMENT"},
    {"id": "acc_3", "display_name": "Simplicity KiwiSaver", "owner": "edi", "balance": 60056.62, "type": "KIWISAVER"},
]

MANUAL_ACCOUNTS = [
    {"name": "Squirrel", "type": "investments", "owner": "edi", "last_value": None},
    {"name": "Whai Rawa", "type": "investments", "owner": "edi", "last_value": 500.0},
]

MANUAL_VALUES = {"Squirrel": 9000.0, "Whai Rawa": 510.0}


# ---------------------------------------------------------------------------
# _account_type_from_akahu
# ---------------------------------------------------------------------------


def test_type_checking():
    assert _account_type_from_akahu({"type": "CHECKING"}) == "cash"


def test_type_kiwisaver_by_name():
    assert _account_type_from_akahu({"type": "SAVINGS", "display_name": "Simplicity KiwiSaver"}) == "kiwisaver"


def test_type_investments_by_name():
    assert _account_type_from_akahu({"display_name": "Sharesies — Investments"}) == "investments"


def test_type_unknown_defaults_to_cash():
    assert _account_type_from_akahu({"type": "UNKNOWN"}) == "cash"


# ---------------------------------------------------------------------------
# build_snapshot
# ---------------------------------------------------------------------------


def test_build_snapshot_includes_akahu_accounts():
    snap = build_snapshot(AKAHU_ACCOUNTS, MANUAL_VALUES, MANUAL_ACCOUNTS,
                          snapshot_date=date(2026, 5, 9))
    names = [r["name"] for r in snap]
    assert "Co-op Bank" in names
    assert "Sharesies — Investments" in names
    assert "Simplicity KiwiSaver" in names


def test_build_snapshot_includes_manual_accounts():
    snap = build_snapshot(AKAHU_ACCOUNTS, MANUAL_VALUES, MANUAL_ACCOUNTS,
                          snapshot_date=date(2026, 5, 9))
    names = [r["name"] for r in snap]
    assert "Squirrel" in names
    assert "Whai Rawa" in names


def test_build_snapshot_sources():
    snap = build_snapshot(AKAHU_ACCOUNTS, MANUAL_VALUES, MANUAL_ACCOUNTS,
                          snapshot_date=date(2026, 5, 9))
    by_name = {r["name"]: r for r in snap}
    assert by_name["Co-op Bank"]["source"] == "akahu"
    assert by_name["Squirrel"]["source"] == "manual"


def test_build_snapshot_date_stamped():
    snap = build_snapshot(AKAHU_ACCOUNTS, MANUAL_VALUES, MANUAL_ACCOUNTS,
                          snapshot_date=date(2026, 5, 9))
    assert all(r["date"] == "2026-05-09" for r in snap)


def test_build_snapshot_omits_missing_manual():
    # Only Squirrel provided — Whai Rawa should be absent
    snap = build_snapshot(AKAHU_ACCOUNTS, {"Squirrel": 9000.0}, MANUAL_ACCOUNTS,
                          snapshot_date=date(2026, 5, 9))
    names = [r["name"] for r in snap]
    assert "Squirrel" in names
    assert "Whai Rawa" not in names


# ---------------------------------------------------------------------------
# net_worth_totals
# ---------------------------------------------------------------------------


def test_net_worth_totals_basic():
    snap = build_snapshot(AKAHU_ACCOUNTS, MANUAL_VALUES, MANUAL_ACCOUNTS,
                          snapshot_date=date(2026, 5, 9))
    totals = net_worth_totals(snap)
    expected_assets = 629.93 + 2096.61 + 60056.62 + 9000.0 + 510.0
    assert totals["total_assets"] == pytest.approx(expected_assets, abs=0.01)
    assert totals["total_liabilities"] == 0.0
    assert totals["net_worth"] == pytest.approx(expected_assets, abs=0.01)


def test_net_worth_totals_with_liability():
    snap = [
        {"date": "2026-05-09", "name": "Bank", "type": "cash", "balance": 1000.0},
        {"date": "2026-05-09", "name": "Credit Card", "type": "liability", "balance": -300.0},
    ]
    totals = net_worth_totals(snap)
    assert totals["total_assets"] == pytest.approx(1000.0)
    assert totals["total_liabilities"] == pytest.approx(300.0)
    assert totals["net_worth"] == pytest.approx(700.0)


def test_net_worth_totals_date():
    snap = build_snapshot(AKAHU_ACCOUNTS, MANUAL_VALUES, MANUAL_ACCOUNTS,
                          snapshot_date=date(2026, 5, 9))
    totals = net_worth_totals(snap)
    assert totals["date"] == "2026-05-09"


def test_net_worth_totals_by_type():
    snap = [
        {"date": "2026-05-09", "name": "Bank", "type": "cash", "balance": 500.0},
        {"date": "2026-05-09", "name": "Shares", "type": "investments", "balance": 1000.0},
        {"date": "2026-05-09", "name": "KiwiSaver", "type": "kiwisaver", "balance": 5000.0},
    ]
    totals = net_worth_totals(snap)
    assert totals["by_type"]["cash"] == pytest.approx(500.0)
    assert totals["by_type"]["investments"] == pytest.approx(1000.0)
    assert totals["by_type"]["kiwisaver"] == pytest.approx(5000.0)


# ---------------------------------------------------------------------------
# load_snapshot_series
# ---------------------------------------------------------------------------


def _make_rows(snapshot_date: str, nw: float) -> list[dict]:
    return [
        {"date": snapshot_date, "name": "Bank", "type": "cash", "balance": nw},
    ]


def test_load_snapshot_series_sorted():
    all_rows = (
        _make_rows("2026-03-19", 70000.0)
        + _make_rows("2026-05-09", 72500.0)
        + _make_rows("2026-04-18", 71000.0)
    )
    series = load_snapshot_series(all_rows)
    dates = [s["date"] for s in series]
    assert dates == sorted(dates)


def test_load_snapshot_series_net_worth_values():
    all_rows = (
        _make_rows("2026-03-19", 70000.0)
        + _make_rows("2026-04-18", 71000.0)
    )
    series = load_snapshot_series(all_rows)
    assert series[0]["net_worth"] == pytest.approx(70000.0)
    assert series[1]["net_worth"] == pytest.approx(71000.0)


def test_load_snapshot_series_empty():
    assert load_snapshot_series([]) == []


# ---------------------------------------------------------------------------
# load_manual_accounts / update_manual_last_value
# ---------------------------------------------------------------------------


def test_load_manual_accounts(tmp_path: Path):
    data = [
        {"_comment": "ignore me"},
        {"name": "Squirrel", "type": "investments", "owner": "edi", "last_value": None},
        {"name": "Whai Rawa", "type": "investments", "owner": "edi", "last_value": 500.0},
    ]
    p = tmp_path / "manual_balances.json"
    p.write_text(json.dumps(data))
    accounts = load_manual_accounts(p)
    assert len(accounts) == 2
    assert accounts[0]["name"] == "Squirrel"
    assert accounts[1]["last_value"] == 500.0


def test_update_manual_last_value(tmp_path: Path):
    data = [{"name": "Squirrel", "type": "investments", "last_value": None}]
    p = tmp_path / "manual_balances.json"
    p.write_text(json.dumps(data))
    update_manual_last_value("Squirrel", 9500.0, path=p)
    updated = json.loads(p.read_text())
    assert updated[0]["last_value"] == 9500.0


def test_load_manual_accounts_missing_file(tmp_path: Path):
    assert load_manual_accounts(tmp_path / "nonexistent.json") == []
