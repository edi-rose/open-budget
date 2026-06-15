"""Tests for finance/buckets.py — bucket loading, resolution, and validation."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from finance.buckets import (
    Bucket,
    build_name_to_bucket_id,
    load_buckets,
    resolve_bucket_accounts,
    validate_buckets,
)

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE_BUCKETS = FIXTURES / "sample_buckets.json"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_account_map() -> dict:
    return {
        "acc_edi_spend":    {"owner": "edi",  "display_name": "Edi Spending"},
        "acc_edi_shares":   {"owner": "edi",  "display_name": "Edi's Sharesies"},
        "acc_tyla_spend":   {"owner": "tyla", "display_name": "Tyla Spending"},
        "acc_tyla_bnz":     {"owner": "tyla", "display_name": "Tyla BNZ Savings 1.7%"},
    }


@pytest.fixture
def sample_manual_accounts() -> list:
    return [
        {"name": "Squirrel",  "type": "cash",        "owner": "edi"},
        {"name": "Whai Rawa", "type": "investments",  "owner": "edi"},
    ]


@pytest.fixture
def sample_buckets(sample_account_map, sample_manual_accounts) -> list[Bucket]:
    return load_buckets(SAMPLE_BUCKETS)


# ---------------------------------------------------------------------------
# load_buckets
# ---------------------------------------------------------------------------


class TestLoadBuckets:
    def test_loads_all_buckets(self, sample_buckets):
        assert len(sample_buckets) == 4

    def test_bucket_ids(self, sample_buckets):
        ids = [b.id for b in sample_buckets]
        assert "emergency_fund" in ids
        assert "long_term_invest" in ids
        assert "tyla_savings" in ids
        assert "joint_deposit" in ids

    def test_bucket_owners(self, sample_buckets):
        by_id = {b.id: b for b in sample_buckets}
        assert by_id["emergency_fund"].owners == ["edi"]
        assert by_id["tyla_savings"].owners == ["tyla"]
        assert sorted(by_id["joint_deposit"].owners) == ["edi", "tyla"]

    def test_bucket_accounts(self, sample_buckets):
        by_id = {b.id: b for b in sample_buckets}
        assert "Squirrel" in by_id["emergency_fund"].accounts
        assert "Edi's Sharesies" in by_id["long_term_invest"].accounts
        assert "Whai Rawa" in by_id["long_term_invest"].accounts

    def test_target_parsed(self, sample_buckets):
        by_id = {b.id: b for b in sample_buckets}
        assert by_id["emergency_fund"].target == 10000.0
        assert by_id["joint_deposit"].target == 150000.0
        assert by_id["tyla_savings"].target is None

    def test_deadline_parsed(self, sample_buckets):
        by_id = {b.id: b for b in sample_buckets}
        assert by_id["joint_deposit"].deadline == date(2028, 6, 30)
        assert by_id["emergency_fund"].deadline is None

    def test_cadence_parsed(self, sample_buckets):
        by_id = {b.id: b for b in sample_buckets}
        assert by_id["long_term_invest"].cadence_per_cycle == 500.0
        assert by_id["tyla_savings"].cadence_per_cycle is None

    def test_empty_file_returns_empty_list(self, tmp_path):
        p = tmp_path / "buckets.json"
        p.write_text('{"buckets": []}')
        assert load_buckets(p) == []

    def test_missing_file_returns_empty_list(self, tmp_path):
        p = tmp_path / "nonexistent.json"
        assert load_buckets(p) == []

    def test_malformed_file_raises(self, tmp_path):
        p = tmp_path / "buckets.json"
        p.write_text("not-valid-json")
        with pytest.raises(Exception):
            load_buckets(p)

    def test_missing_id_skipped(self, tmp_path):
        p = tmp_path / "buckets.json"
        p.write_text(json.dumps({"buckets": [
            {"name": "No ID", "owners": ["edi"], "accounts": ["Squirrel"]},
            {"id": "valid_bucket", "name": "Valid", "owners": ["edi"], "accounts": ["Squirrel"]},
        ]}))
        buckets = load_buckets(p)
        assert len(buckets) == 1
        assert buckets[0].id == "valid_bucket"

    def test_duplicate_id_raises(self, tmp_path):
        p = tmp_path / "buckets.json"
        p.write_text(json.dumps({"buckets": [
            {"id": "dup", "name": "A", "owners": ["edi"], "accounts": ["Squirrel"]},
            {"id": "dup", "name": "B", "owners": ["edi"], "accounts": ["Whai Rawa"]},
        ]}))
        with pytest.raises(RuntimeError, match="duplicate"):
            load_buckets(p)

    def test_top_level_not_object_raises(self, tmp_path):
        p = tmp_path / "buckets.json"
        p.write_text(json.dumps([{"id": "x"}]))
        with pytest.raises(RuntimeError):
            load_buckets(p)

    def test_is_goal_flag(self, sample_buckets):
        by_id = {b.id: b for b in sample_buckets}
        assert by_id["emergency_fund"].is_goal is True
        assert by_id["long_term_invest"].is_goal is False

    def test_is_shared_flag(self, sample_buckets):
        by_id = {b.id: b for b in sample_buckets}
        assert by_id["joint_deposit"].is_shared is True
        assert by_id["emergency_fund"].is_shared is False


# ---------------------------------------------------------------------------
# build_name_to_bucket_id
# ---------------------------------------------------------------------------


class TestBuildNameToBucketId:
    def test_returns_mapping(self, sample_buckets):
        mapping = build_name_to_bucket_id(sample_buckets)
        assert mapping["squirrel"] == "emergency_fund"
        assert mapping["edi's sharesies"] == "long_term_invest"
        assert mapping["whai rawa"] == "long_term_invest"
        assert mapping["tyla bnz savings 1.7%"] == "tyla_savings"

    def test_first_bucket_wins_for_shared_account(self, tmp_path):
        """When account appears in two buckets, first bucket wins."""
        p = tmp_path / "buckets.json"
        p.write_text(json.dumps({"buckets": [
            {"id": "first", "name": "First", "owners": ["edi"], "accounts": ["Squirrel"]},
            {"id": "second", "name": "Second", "owners": ["edi", "tyla"], "accounts": ["Squirrel"]},
        ]}))
        buckets = load_buckets(p)
        mapping = build_name_to_bucket_id(buckets)
        assert mapping["squirrel"] == "first"

    def test_keys_are_lowercase(self, sample_buckets):
        mapping = build_name_to_bucket_id(sample_buckets)
        for key in mapping:
            assert key == key.lower()


# ---------------------------------------------------------------------------
# resolve_bucket_accounts
# ---------------------------------------------------------------------------


class TestResolveBucketAccounts:
    def test_akahu_accounts_resolved(self, sample_buckets, sample_account_map, sample_manual_accounts):
        result = resolve_bucket_accounts(sample_buckets, sample_account_map, sample_manual_accounts)
        assert result.get("acc_edi_shares") == "long_term_invest"
        assert result.get("acc_tyla_bnz") == "tyla_savings"

    def test_manual_accounts_resolved(self, sample_buckets, sample_account_map, sample_manual_accounts):
        result = resolve_bucket_accounts(sample_buckets, sample_account_map, sample_manual_accounts)
        assert result.get("manual:Squirrel") == "emergency_fund"
        assert result.get("manual:Whai Rawa") == "long_term_invest"

    def test_spending_account_not_in_any_bucket(self, sample_buckets, sample_account_map, sample_manual_accounts):
        result = resolve_bucket_accounts(sample_buckets, sample_account_map, sample_manual_accounts)
        assert "acc_edi_spend" not in result
        assert "acc_tyla_spend" not in result

    def test_empty_buckets_returns_empty(self, sample_account_map):
        result = resolve_bucket_accounts([], sample_account_map)
        assert result == {}


# ---------------------------------------------------------------------------
# validate_buckets
# ---------------------------------------------------------------------------


class TestValidateBuckets:
    def test_valid_config_has_no_warnings(self, sample_buckets, sample_account_map, sample_manual_accounts):
        warnings = validate_buckets(sample_buckets, sample_account_map, sample_manual_accounts)
        assert warnings == []

    def test_unknown_account_produces_warning(self, sample_account_map):
        buckets = [
            Bucket(id="test", name="Test", owners=["edi"],
                   accounts=["NonExistentAccount"])
        ]
        warnings = validate_buckets(buckets, sample_account_map)
        assert any("NonExistentAccount" in w for w in warnings)

    def test_unknown_owner_produces_warning(self, sample_account_map, sample_manual_accounts):
        buckets = [
            Bucket(id="test", name="Test", owners=["unknown_person"],
                   accounts=["Squirrel"])
        ]
        warnings = validate_buckets(buckets, sample_account_map, sample_manual_accounts)
        assert any("unknown_person" in w for w in warnings)

    def test_no_accounts_produces_warning(self, sample_account_map):
        buckets = [Bucket(id="empty", name="Empty", owners=["edi"], accounts=[])]
        warnings = validate_buckets(buckets, sample_account_map)
        assert any("no accounts" in w.lower() for w in warnings)

    def test_no_owners_produces_warning(self, sample_account_map, sample_manual_accounts):
        buckets = [Bucket(id="noowner", name="No Owner", owners=[], accounts=["Squirrel"])]
        warnings = validate_buckets(buckets, sample_account_map, sample_manual_accounts)
        assert any("no owners" in w.lower() for w in warnings)

    def test_warning_includes_bucket_id(self, sample_account_map):
        buckets = [
            Bucket(id="my_bucket", name="My Bucket", owners=["edi"],
                   accounts=["Nonexistent"])
        ]
        warnings = validate_buckets(buckets, sample_account_map)
        assert any("my_bucket" in w for w in warnings)

    def test_production_buckets_valid(self):
        """Smoke test: production config/buckets.json + accounts.json validates clean."""
        from finance.buckets import load_buckets, validate_buckets, BUCKETS_FILE
        from finance.config import load_account_map
        from finance.net_worth import load_manual_accounts

        buckets = load_buckets(BUCKETS_FILE)
        account_map = load_account_map()
        manual = load_manual_accounts()
        warnings = validate_buckets(buckets, account_map, manual)
        assert warnings == [], f"Production config has bucket warnings: {warnings}"
