"""Tests for store.py schema versioning — _wrap, _load_records, round-trips."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from finance.store import (
    SCHEMA_VERSION,
    _load_records,
    _wrap,
    load_accounts,
    load_all_balance_snapshots,
    load_categorised,
    load_transactions,
    save_accounts,
    save_balance_snapshot,
    save_categorised,
    save_transactions_for_month,
)

# ---------------------------------------------------------------------------
# _wrap
# ---------------------------------------------------------------------------


def test_wrap_produces_schema_envelope():
    records = [{"id": "t1"}, {"id": "t2"}]
    result = _wrap(records)
    assert result["_schema"] == SCHEMA_VERSION
    assert result["records"] == records


def test_wrap_empty_list():
    assert _wrap([]) == {"_schema": SCHEMA_VERSION, "records": []}


# ---------------------------------------------------------------------------
# _load_records — envelope formats
# ---------------------------------------------------------------------------


def test_load_records_missing_file(tmp_path: Path):
    assert _load_records(tmp_path / "nope.json") is None


def test_load_records_versioned_envelope(tmp_path: Path):
    p = tmp_path / "data.json"
    p.write_text(json.dumps({"_schema": 1, "records": [{"x": 1}]}))
    assert _load_records(p) == [{"x": 1}]


def test_load_records_legacy_plain_list(tmp_path: Path):
    """Old files written before schema versioning still load correctly."""
    p = tmp_path / "data.json"
    p.write_text(json.dumps([{"x": 1}, {"x": 2}]))
    assert _load_records(p) == [{"x": 1}, {"x": 2}]


def test_load_records_wrong_schema_version_loads_with_warning(tmp_path: Path):
    """A future schema version still loads; a warning is emitted."""
    p = tmp_path / "data.json"
    p.write_text(json.dumps({"_schema": 99, "records": [{"a": "b"}]}))
    # Should not raise, just warn
    result = _load_records(p)
    assert result == [{"a": "b"}]


def test_load_records_bad_records_type(tmp_path: Path):
    p = tmp_path / "data.json"
    p.write_text(json.dumps({"_schema": 1, "records": "not-a-list"}))
    with pytest.raises(RuntimeError, match="records"):
        _load_records(p)


def test_load_records_unexpected_top_level_type(tmp_path: Path):
    p = tmp_path / "data.json"
    p.write_text('"just a string"')
    with pytest.raises(RuntimeError, match="unexpected top-level type"):
        _load_records(p)


# ---------------------------------------------------------------------------
# Round-trip tests: save then load
# ---------------------------------------------------------------------------


def test_accounts_round_trip(tmp_path: Path, monkeypatch):
    import finance.config as cfg
    import finance.store as store
    monkeypatch.setattr(cfg, "ACCOUNTS_FILE", tmp_path / "accounts.json")
    monkeypatch.setattr(store, "ACCOUNTS_FILE", tmp_path / "accounts.json")

    accounts = [{"id": "acc_1", "name": "Checking", "balance": 100.0}]
    save_accounts(accounts)

    # File on disk must have the schema envelope
    raw = json.loads((tmp_path / "accounts.json").read_text())
    assert raw["_schema"] == SCHEMA_VERSION
    assert raw["records"] == accounts

    # load_accounts must return the unwrapped list
    assert load_accounts() == accounts


def test_categorised_round_trip(tmp_path: Path, monkeypatch):
    import finance.config as cfg
    import finance.store as store
    cat_file = tmp_path / "categorised.json"
    monkeypatch.setattr(cfg, "CATEGORISED_FILE", cat_file)
    monkeypatch.setattr(store, "CATEGORISED_FILE", cat_file)

    txns = [{"id": "t1", "amount": -50.0, "final_category": "Groceries"}]
    save_categorised(txns)

    raw = json.loads(cat_file.read_text())
    assert raw["_schema"] == SCHEMA_VERSION

    assert load_categorised() == txns


def test_transactions_round_trip(tmp_path: Path, monkeypatch):
    import finance.config as cfg
    import finance.store as store
    txn_dir = tmp_path / "transactions"
    txn_dir.mkdir()
    monkeypatch.setattr(cfg, "TRANSACTIONS_DIR", txn_dir)
    monkeypatch.setattr(store, "TRANSACTIONS_DIR", txn_dir)

    txns = [{"id": "t1", "date": "2026-04-15", "amount": -20.0}]
    save_transactions_for_month("2026-04", txns)

    raw = json.loads((txn_dir / "2026-04.json").read_text())
    assert raw["_schema"] == SCHEMA_VERSION

    loaded = load_transactions(months=["2026-04"])
    assert loaded == txns


def test_balance_snapshot_round_trip(tmp_path: Path, monkeypatch):
    import finance.config as cfg
    import finance.store as store
    bal_dir = tmp_path / "balances"
    bal_dir.mkdir()
    monkeypatch.setattr(cfg, "BALANCES_DIR", bal_dir)
    monkeypatch.setattr(store, "BALANCES_DIR", bal_dir)

    snapshot = [{"name": "Checking", "balance": 500.0, "date": "2026-05-01"}]
    save_balance_snapshot(date(2026, 5, 1), snapshot)

    raw = json.loads((bal_dir / "2026-05-01.json").read_text())
    assert raw["_schema"] == SCHEMA_VERSION

    loaded = load_all_balance_snapshots()
    assert loaded == snapshot


def test_legacy_plain_list_transactions_load(tmp_path: Path, monkeypatch):
    """Pre-schema transaction files (plain JSON lists) load without error."""
    import finance.config as cfg
    import finance.store as store
    txn_dir = tmp_path / "transactions"
    txn_dir.mkdir()
    monkeypatch.setattr(cfg, "TRANSACTIONS_DIR", txn_dir)
    monkeypatch.setattr(store, "TRANSACTIONS_DIR", txn_dir)

    # Write a legacy plain-list file
    old_file = txn_dir / "2026-03.json"
    old_file.write_text(json.dumps([{"id": "old1", "date": "2026-03-01", "amount": -5.0}]))

    loaded = load_transactions(months=["2026-03"])
    assert len(loaded) == 1
    assert loaded[0]["id"] == "old1"
