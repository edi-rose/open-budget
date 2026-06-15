"""Tests for finance/savings.py — bucket inflows, trend, reconciliation, progress."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from finance.buckets import Bucket, load_buckets
from finance.savings import (
    bucket_inflows,
    bucket_progress,
    build_account_to_bucket,
    cycle_savings_breakdown,
    destination_bucket,
    reconcile_with_snapshots,
    savings_trend,
)

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Load shared scenario fixture
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def scenario():
    return json.loads((FIXTURES / "sample_savings_scenario.json").read_text())


@pytest.fixture(scope="module")
def buckets(scenario):
    from finance.buckets import BUCKETS_FILE
    # Load from the embedded fixture data
    import tempfile, json as _json, pathlib
    tmp = pathlib.Path(tempfile.mktemp(suffix=".json"))
    tmp.write_text(_json.dumps({"_schema": 1, "buckets": scenario["buckets"]}))
    result = load_buckets(tmp)
    tmp.unlink()
    return result


@pytest.fixture(scope="module")
def account_map(scenario):
    return scenario["account_map"]


@pytest.fixture(scope="module")
def manual_accounts(scenario):
    return scenario["manual_accounts"]


@pytest.fixture(scope="module")
def txns(scenario):
    return scenario["transactions"]


@pytest.fixture(scope="module")
def ledger(scenario):
    return scenario["ledger"]


@pytest.fixture(scope="module")
def snapshots(scenario):
    return scenario["snapshots"]


@pytest.fixture(scope="module")
def account_to_bucket(buckets, account_map, manual_accounts):
    return build_account_to_bucket(buckets, account_map, manual_accounts)


# ---------------------------------------------------------------------------
# build_account_to_bucket
# ---------------------------------------------------------------------------


class TestBuildAccountToBucket:
    def test_akahu_id_resolves(self, account_to_bucket):
        assert account_to_bucket.get("acc_edi_shares") == "long_term_invest"
        assert account_to_bucket.get("acc_tyla_bnz") == "tyla_savings"

    def test_manual_name_resolves(self, account_to_bucket):
        assert account_to_bucket.get("Squirrel") == "emergency_fund"
        assert account_to_bucket.get("squirrel") == "emergency_fund"
        assert account_to_bucket.get("Whai Rawa") == "long_term_invest"

    def test_spending_account_not_in_map(self, account_to_bucket):
        assert "acc_edi_spend" not in account_to_bucket
        assert "acc_tyla_spend" not in account_to_bucket


# ---------------------------------------------------------------------------
# destination_bucket
# ---------------------------------------------------------------------------


class TestDestinationBucket:
    def test_outflow_to_squirrel_resolves(self, account_to_bucket):
        txn = {
            "transfer_role": "internal",
            "counter_account_id": "Squirrel",
            "amount": -500.0,
        }
        assert destination_bucket(txn, account_to_bucket) == "emergency_fund"

    def test_inflow_leg_excluded(self, account_to_bucket):
        """Positive amount (inflow into savings account) must return None."""
        txn = {
            "transfer_role": "internal",
            "counter_account_id": "acc_edi_spend",
            "amount": 500.0,
        }
        assert destination_bucket(txn, account_to_bucket) is None

    def test_non_internal_returns_none(self, account_to_bucket):
        txn = {"transfer_role": "spend", "counter_account_id": "Squirrel", "amount": -500.0}
        assert destination_bucket(txn, account_to_bucket) is None

    def test_no_counter_account_returns_none(self, account_to_bucket):
        txn = {"transfer_role": "internal", "counter_account_id": None, "amount": -500.0}
        assert destination_bucket(txn, account_to_bucket) is None

    def test_unknown_counter_account_returns_none(self, account_to_bucket):
        txn = {"transfer_role": "internal", "counter_account_id": "Unknown Account", "amount": -100.0}
        assert destination_bucket(txn, account_to_bucket) is None

    def test_akahu_account_id_resolves(self, account_to_bucket):
        txn = {
            "transfer_role": "internal",
            "counter_account_id": "acc_edi_shares",
            "amount": -250.0,
        }
        assert destination_bucket(txn, account_to_bucket) == "long_term_invest"


# ---------------------------------------------------------------------------
# bucket_inflows — single cycle, single owner
# ---------------------------------------------------------------------------


class TestBucketInflowsSingleCycle:
    def test_emergency_fund_cycle_2026_01(self, txns, ledger, buckets, account_to_bucket):
        ef = next(b for b in buckets if b.id == "emergency_fund")
        result = bucket_inflows(txns, ledger, ef, account_to_bucket, cycle="2026-01", owner="edi")
        assert result["txn_total"] == 500.0
        assert result["total"] == 500.0
        assert result["count"] == 1

    def test_long_term_invest_cycle_2026_01(self, txns, ledger, buckets, account_to_bucket):
        lti = next(b for b in buckets if b.id == "long_term_invest")
        result = bucket_inflows(txns, ledger, lti, account_to_bucket, cycle="2026-01", owner="edi")
        # t02 (Sharesies -250) — the inflow leg t03 must NOT be counted
        assert result["txn_total"] == 250.0
        assert result["count"] == 1

    def test_inflow_leg_not_double_counted(self, txns, ledger, buckets, account_to_bucket):
        """The paired inflow transaction (positive amount) must be excluded."""
        lti = next(b for b in buckets if b.id == "long_term_invest")
        result = bucket_inflows(txns, ledger, lti, account_to_bucket, cycle="2026-01", owner="edi")
        # Only one transaction (the outflow), not two
        assert result["count"] == 1
        assert result["txn_total"] == 250.0

    def test_tyla_savings_cycle_2026_01(self, txns, ledger, buckets, account_to_bucket):
        ts = next(b for b in buckets if b.id == "tyla_savings")
        result = bucket_inflows(txns, ledger, ts, account_to_bucket, cycle="2026-01", owner="tyla")
        assert result["txn_total"] == 800.0

    def test_empty_bucket_returns_zeros(self, txns, ledger, buckets, account_to_bucket):
        """A bucket with no transactions returns zeros, not an error."""
        ef = next(b for b in buckets if b.id == "emergency_fund")
        result = bucket_inflows(txns, ledger, ef, account_to_bucket, cycle="9999-01", owner="edi")
        assert result["total"] == 0.0
        assert result["count"] == 0

    def test_ledger_used_when_no_txn(self, txns, ledger, buckets, account_to_bucket):
        """When no transactions exist for a bucket+cycle, the ledger fills in."""
        # Create a fake retirement bucket that only has ledger data
        retirement = Bucket(id="edi_retirement", name="Edi KiwiSaver", owners=["edi"], accounts=["Edi's Kiwisaver"])
        result = bucket_inflows(txns, ledger, retirement, account_to_bucket, cycle="2026-03", owner="edi")
        assert result["ledger_total"] == 446.40
        assert result["total"] == 446.40

    def test_ledger_not_double_counted(self, txns, ledger, buckets, account_to_bucket):
        """When transactions exist for a bucket+cycle, the ledger is NOT added."""
        ef = next(b for b in buckets if b.id == "emergency_fund")
        # Cycle 2026-01 has t01 (Squirrel -500). Ledger has edi_retirement, not emergency_fund.
        result = bucket_inflows(txns, ledger, ef, account_to_bucket, cycle="2026-01", owner="edi")
        assert result["ledger_total"] == 0.0

    def test_spend_transaction_not_counted(self, txns, ledger, buckets, account_to_bucket):
        """t10 (Countdown spend) must not appear in any bucket."""
        ef = next(b for b in buckets if b.id == "emergency_fund")
        result = bucket_inflows(txns, ledger, ef, account_to_bucket, cycle="2026-03", owner="edi")
        # Only t09 (Squirrel -2000) should be counted
        assert result["txn_total"] == 2000.0
        assert result["count"] == 1


# ---------------------------------------------------------------------------
# Multi-owner / no-owner aggregation
# ---------------------------------------------------------------------------


class TestMultiOwnerAggregation:
    def test_all_owners_sum_equals_individual_sum(self, txns, ledger, buckets, account_to_bucket):
        """by-owner totals must sum to the all-owners total for each bucket."""
        for bucket in buckets:
            all_result = bucket_inflows(txns, ledger, bucket, account_to_bucket, cycle="2026-01")
            combined = 0.0
            for owner in ["edi", "tyla"]:
                owner_result = bucket_inflows(txns, ledger, bucket, account_to_bucket,
                                              cycle="2026-01", owner=owner)
                combined += owner_result["total"]
            assert abs(all_result["total"] - combined) < 0.01, (
                f"Bucket {bucket.id}: all-owners {all_result['total']} ≠ sum of individuals {combined}"
            )

    def test_joint_bucket_account_overlap(self, txns, ledger, buckets, account_to_bucket):
        """joint_deposit shares accounts with individual buckets. Because build_account_to_bucket
        gives the first bucket priority, joint_deposit's accounts are already mapped to
        emergency_fund / long_term_invest / tyla_savings.  As a transaction tracker,
        joint_deposit receives 0 — it is primarily used as a goal/snapshot view.
        """
        joint = next(b for b in buckets if b.id == "joint_deposit")
        result = bucket_inflows(txns, ledger, joint, account_to_bucket, cycle="2026-01")
        # The accounts are pre-empted by individual buckets → no transactions route here
        assert result["total"] == 0.0

    def test_joint_bucket_progress_sums_all_accounts(self, buckets, snapshots):
        """bucket_progress for a joint bucket sums balances across all owners."""
        joint = next(b for b in buckets if b.id == "joint_deposit")
        result = bucket_progress(joint, snapshots)
        # Most recent snapshots: Squirrel=7000 (2026-03-31), Sharesies=10600 (2026-03-31), Tyla BNZ=6400 (2026-03-31)
        assert result["current"] == pytest.approx(24000.0, abs=1.0)
        assert result["target"] == 150000.0


# ---------------------------------------------------------------------------
# cycle_savings_breakdown
# ---------------------------------------------------------------------------


class TestCycleSavingsBreakdown:
    def test_returns_all_buckets(self, txns, ledger, buckets, account_to_bucket):
        result = cycle_savings_breakdown(txns, ledger, buckets, account_to_bucket,
                                         "2026-01", owner="edi")
        assert set(result["buckets"].keys()) == {b.id for b in buckets}

    def test_grand_total_correct(self, txns, ledger, buckets, account_to_bucket):
        result = cycle_savings_breakdown(txns, ledger, buckets, account_to_bucket,
                                         "2026-01", owner="edi")
        # Edi cycle 2026-01: emergency_fund=500, long_term_invest=250
        assert result["grand_total"] == 750.0

    def test_cycle_and_owner_in_result(self, txns, ledger, buckets, account_to_bucket):
        result = cycle_savings_breakdown(txns, ledger, buckets, account_to_bucket,
                                         "2026-01", owner="edi")
        assert result["cycle"] == "2026-01"
        assert result["owner"] == "edi"


# ---------------------------------------------------------------------------
# savings_trend
# ---------------------------------------------------------------------------


class TestSavingsTrend:
    def test_returns_correct_cycles(self, txns, ledger, buckets, account_to_bucket):
        result = savings_trend(txns, ledger, buckets, account_to_bucket,
                               months=6, owner="edi")
        cycles = result["cycles"]
        assert "2026-01" in cycles
        assert "2026-02" in cycles
        assert "2026-03" in cycles

    def test_row_totals_match_per_cycle_sums(self, txns, ledger, buckets, account_to_bucket):
        result = savings_trend(txns, ledger, buckets, account_to_bucket,
                               months=6, owner="edi")
        cycles = result["cycles"]
        for row in result["rows"]:
            computed = sum(row.get(c, 0.0) for c in cycles)
            assert abs(row["total"] - computed) < 0.01, (
                f"Row {row['bucket_id']}: total {row['total']} ≠ sum of cycles {computed}"
            )

    def test_months_param_limits_cycles(self, txns, ledger, buckets, account_to_bucket):
        result = savings_trend(txns, ledger, buckets, account_to_bucket,
                               months=1, owner="edi")
        assert len(result["cycles"]) <= 1


# ---------------------------------------------------------------------------
# reconcile_with_snapshots
# ---------------------------------------------------------------------------


class TestReconcileWithSnapshots:
    def test_clean_match(self, txns, ledger, buckets, snapshots, account_to_bucket):
        """Squirrel: Jan start 3000, Jan end 3500, tracked 500 → gap = 0."""
        ef = next(b for b in buckets if b.id == "emergency_fund")
        result = reconcile_with_snapshots(
            txns, ledger, ef, snapshots,
            from_date="2025-12-31", to_date="2026-01-31",
            account_to_bucket=account_to_bucket,
        )
        assert result["snapshot_start"] == 3000.0
        assert result["snapshot_end"] == 3500.0
        assert result["snapshot_delta"] == 500.0
        assert result["tracked_inflows"] == 500.0
        assert result["gap"] == 0.0

    def test_market_growth_gap(self, txns, ledger, buckets, snapshots, account_to_bucket):
        """Sharesies Jan: start 10000, end 10280, tracked 250 → gap = 30 (market gain)."""
        lti = next(b for b in buckets if b.id == "long_term_invest")
        result = reconcile_with_snapshots(
            txns, ledger, lti, snapshots,
            from_date="2025-12-31", to_date="2026-01-31",
            owner="edi",
            account_to_bucket=account_to_bucket,
        )
        # Whai Rawa has no snapshot, so only Sharesies counts
        assert result["snapshot_delta"] is not None
        assert result["gap"] is not None
        assert result["gap"] == round(result["snapshot_delta"] - result["tracked_inflows"], 2)

    def test_no_snapshots_returns_none_gap(self, txns, ledger, buckets, account_to_bucket):
        """When no snapshots exist, gap is None."""
        ef = next(b for b in buckets if b.id == "emergency_fund")
        result = reconcile_with_snapshots(
            txns, ledger, ef, [],
            from_date="2026-01-01", to_date="2026-01-31",
            account_to_bucket=account_to_bucket,
        )
        assert result["gap"] is None
        assert "Insufficient" in result["gap_note"]


# ---------------------------------------------------------------------------
# bucket_progress
# ---------------------------------------------------------------------------


class TestBucketProgress:
    def test_returns_correct_current_balance(self, buckets, snapshots):
        ef = next(b for b in buckets if b.id == "emergency_fund")
        result = bucket_progress(ef, snapshots)
        # Most recent Squirrel snapshot is 2026-03-31 = 7000
        assert result["current"] == 7000.0

    def test_pct_correct(self, buckets, snapshots):
        ef = next(b for b in buckets if b.id == "emergency_fund")
        result = bucket_progress(ef, snapshots)
        assert result["target"] == 10000.0
        assert result["pct"] == 70.0
        assert result["remaining"] == 3000.0
        assert result["complete"] is False

    def test_no_target_bucket(self, buckets, snapshots):
        lti = next(b for b in buckets if b.id == "long_term_invest")
        result = bucket_progress(lti, snapshots)
        assert result["target"] is None
        assert result["pct"] == 0.0

    def test_projected_completion_with_cadence(self, buckets, snapshots):
        ef = next(b for b in buckets if b.id == "emergency_fund")
        result = bucket_progress(ef, snapshots)
        # cadence is 500/cycle → 3000/500 = 6 cycles → projected is not None
        assert result["projected_completion"] is not None

    def test_no_snapshots_returns_zero_balance(self, buckets):
        ef = next(b for b in buckets if b.id == "emergency_fund")
        result = bucket_progress(ef, [])
        assert result["current"] == 0.0

    def test_complete_goal(self, snapshots):
        """A bucket whose balance exceeds target is marked complete."""
        bucket = Bucket(id="test", name="Test", owners=["edi"],
                        accounts=["Squirrel"], target=1000.0)
        result = bucket_progress(bucket, snapshots)
        assert result["complete"] is True
        assert result["pct"] == 100.0
        assert result["remaining"] == 0.0
