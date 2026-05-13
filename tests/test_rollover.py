"""Unit tests for finance.rollover.

All tests use synthetic transactions — no filesystem reads required.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from finance.rollover import (
    ConditionConfig,
    RolloverCategoryConfig,
    RolloverConfig,
    check_condition,
    compute_rollover_balances,
    effective_budgets_with_rollover,
    load_rollover_config,
    prior_completed_cycle,
)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

def _txn(cycle: str, category: str, amount: float) -> dict:
    """Build a minimal spend transaction for a given pay cycle."""
    return {
        "pay_cycle": cycle,
        "final_category_top": category,
        "final_category": category,
        "amount": -abs(amount),      # spending is negative in the store
        "category_source": "rule",
    }


def _base_budgets() -> dict[str, float]:
    return {
        "Gifts & Donations": 100.0,
        "Eating Out": 400.0,
        "Groceries": 350.0,
        "Travel": 200.0,
    }


def _rollover_config(
    cats: dict[str, dict] | None = None,
    condition_type: str = "none",
    condition_cats: list[str] | None = None,
) -> RolloverConfig:
    if cats is None:
        cats = {"Gifts & Donations": {"cap": 500.0}}
    return RolloverConfig(
        categories={
            name: RolloverCategoryConfig(**cfg)
            for name, cfg in cats.items()
        },
        condition=ConditionConfig(
            type=condition_type,
            categories=condition_cats or [],
        ),
    )


# ---------------------------------------------------------------------------
# compute_rollover_balances
# ---------------------------------------------------------------------------

class TestComputeRolloverBalances:
    def test_no_history_returns_zero_balances(self):
        cfg = _rollover_config()
        balances = compute_rollover_balances([], _base_budgets(), cfg, "2026-05")
        assert balances == {"Gifts & Donations": 0.0}

    def test_single_underspend_cycle(self):
        # Spent $60 vs $100 budget → $40 surplus
        txns = [_txn("2026-04", "Gifts & Donations", 60)]
        cfg = _rollover_config()
        balances = compute_rollover_balances(txns, _base_budgets(), cfg, "2026-05")
        assert balances["Gifts & Donations"] == pytest.approx(40.0)

    def test_multiple_underspend_cycles_accumulate(self):
        # Mar: spent $0 → +$100; Apr: spent $30 → +$70; total = $170
        txns = [
            _txn("2026-03", "Gifts & Donations", 0),
            _txn("2026-04", "Gifts & Donations", 30),
        ]
        cfg = _rollover_config()
        balances = compute_rollover_balances(txns, _base_budgets(), cfg, "2026-05")
        # Mar contributes the full $100 (no spend txn = $0 spent)
        assert balances["Gifts & Donations"] == pytest.approx(170.0)

    def test_overspend_floored_at_zero_by_default(self):
        # Spent $150 vs $100 budget → -$50 surplus, floored to 0
        txns = [_txn("2026-04", "Gifts & Donations", 150)]
        cfg = _rollover_config()
        balances = compute_rollover_balances(txns, _base_budgets(), cfg, "2026-05")
        assert balances["Gifts & Donations"] == 0.0

    def test_overspend_carries_deficit_when_allow_deficit_true(self):
        txns = [_txn("2026-04", "Gifts & Donations", 150)]
        cfg = _rollover_config(cats={"Gifts & Donations": {"cap": 500.0, "allow_deficit": True}})
        balances = compute_rollover_balances(txns, _base_budgets(), cfg, "2026-05")
        assert balances["Gifts & Donations"] == pytest.approx(-50.0)

    def test_cap_is_respected(self):
        # 6 cycles of no spending at $100/cycle = $600, but cap is $500
        txns = [_txn(f"2026-0{i}", "Gifts & Donations", 0) for i in range(1, 7)]
        cfg = _rollover_config(cats={"Gifts & Donations": {"cap": 500.0}})
        balances = compute_rollover_balances(txns, _base_budgets(), cfg, "2026-07")
        assert balances["Gifts & Donations"] == 500.0

    def test_current_cycle_excluded(self):
        # Transaction in 2026-05 (the current cycle) must not be counted
        txns = [
            _txn("2026-04", "Gifts & Donations", 60),  # prior → counts
            _txn("2026-05", "Gifts & Donations", 0),   # current → excluded
        ]
        cfg = _rollover_config()
        balances = compute_rollover_balances(txns, _base_budgets(), cfg, "2026-05")
        assert balances["Gifts & Donations"] == pytest.approx(40.0)

    def test_only_configured_categories_returned(self):
        txns = [_txn("2026-04", "Eating Out", 350)]
        cfg = _rollover_config(cats={"Gifts & Donations": {"cap": 500.0}})
        balances = compute_rollover_balances(txns, _base_budgets(), cfg, "2026-05")
        assert "Eating Out" not in balances
        assert "Gifts & Donations" in balances

    def test_balance_rounds_to_two_decimal_places(self):
        # $100 budget, $33.33 spent → $66.67 surplus
        txns = [_txn("2026-04", "Gifts & Donations", 33.33)]
        cfg = _rollover_config()
        balances = compute_rollover_balances(txns, _base_budgets(), cfg, "2026-05")
        assert balances["Gifts & Donations"] == pytest.approx(66.67, abs=0.01)

    def test_recovery_after_deficit_when_allow_deficit(self):
        # Apr: overspend $50 → balance = -$50
        # May: underspend $80 → balance = -$50 + $80 = $30
        txns = [
            _txn("2026-04", "Gifts & Donations", 150),
            _txn("2026-05", "Gifts & Donations", 20),
        ]
        cfg = _rollover_config(cats={"Gifts & Donations": {"cap": 500.0, "allow_deficit": True}})
        balances = compute_rollover_balances(txns, _base_budgets(), cfg, "2026-06")
        assert balances["Gifts & Donations"] == pytest.approx(30.0)


# ---------------------------------------------------------------------------
# check_condition
# ---------------------------------------------------------------------------

class TestCheckCondition:
    def test_condition_none_always_met(self):
        cfg = _rollover_config(condition_type="none")
        met, reason = check_condition([], _base_budgets(), "2026-04", cfg)
        assert met is True
        assert reason == ""

    def test_no_prior_cycle_condition_met(self):
        cfg = _rollover_config(condition_type="no_overspend_in", condition_cats=["Eating Out"])
        met, reason = check_condition([], _base_budgets(), None, cfg)
        assert met is True

    def test_no_overspend_in_passes_when_under_budget(self):
        # Eating Out: spent $350 vs $400 budget → OK
        txns = [_txn("2026-04", "Eating Out", 350)]
        cfg = _rollover_config(condition_type="no_overspend_in", condition_cats=["Eating Out"])
        met, reason = check_condition(txns, _base_budgets(), "2026-04", cfg)
        assert met is True
        assert reason == ""

    def test_no_overspend_in_fails_when_over_budget(self):
        # Eating Out: spent $420 vs $400 budget
        txns = [_txn("2026-04", "Eating Out", 420)]
        cfg = _rollover_config(condition_type="no_overspend_in", condition_cats=["Eating Out"])
        met, reason = check_condition(txns, _base_budgets(), "2026-04", cfg)
        assert met is False
        assert "Eating Out" in reason
        assert "420" in reason or "over" in reason.lower()

    def test_no_overspend_checks_all_guard_categories(self):
        # Eating Out OK, but Groceries over
        txns = [
            _txn("2026-04", "Eating Out", 350),
            _txn("2026-04", "Groceries", 400),   # budget is 350
        ]
        cfg = _rollover_config(
            condition_type="no_overspend_in",
            condition_cats=["Eating Out", "Groceries"],
        )
        met, reason = check_condition(txns, _base_budgets(), "2026-04", cfg)
        assert met is False
        assert "Groceries" in reason

    def test_overall_surplus_passes_when_under(self):
        # Spend $800, total budget $1050 (Gifts+EatOut+Groceries+Travel) → surplus
        txns = [
            _txn("2026-04", "Eating Out", 300),
            _txn("2026-04", "Groceries", 300),
        ]
        cfg = _rollover_config(condition_type="overall_surplus")
        met, reason = check_condition(txns, _base_budgets(), "2026-04", cfg)
        assert met is True

    def test_overall_surplus_fails_when_over(self):
        # All categories massively over budget
        txns = [
            _txn("2026-04", "Eating Out", 600),
            _txn("2026-04", "Groceries", 600),
            _txn("2026-04", "Travel", 600),
            _txn("2026-04", "Gifts & Donations", 600),
        ]
        cfg = _rollover_config(condition_type="overall_surplus")
        met, reason = check_condition(txns, _base_budgets(), "2026-04", cfg)
        assert met is False
        assert "budget" in reason.lower()

    def test_unknown_condition_type_fails_open(self):
        cfg = _rollover_config(condition_type="future_unknown_type")
        met, _ = check_condition([], _base_budgets(), "2026-04", cfg)
        assert met is True


# ---------------------------------------------------------------------------
# effective_budgets_with_rollover
# ---------------------------------------------------------------------------

class TestEffectiveBudgets:
    def test_rollover_added_when_condition_met(self):
        base = {"Gifts & Donations": 100.0, "Eating Out": 400.0}
        balances = {"Gifts & Donations": 150.0}
        result = effective_budgets_with_rollover(base, balances, condition_met=True)
        assert result["Gifts & Donations"] == pytest.approx(250.0)
        assert result["Eating Out"] == pytest.approx(400.0)   # unchanged

    def test_rollover_not_added_when_condition_not_met(self):
        base = {"Gifts & Donations": 100.0}
        balances = {"Gifts & Donations": 150.0}
        result = effective_budgets_with_rollover(base, balances, condition_met=False)
        assert result["Gifts & Donations"] == pytest.approx(100.0)

    def test_zero_balance_not_added(self):
        base = {"Gifts & Donations": 100.0}
        balances = {"Gifts & Donations": 0.0}
        result = effective_budgets_with_rollover(base, balances, condition_met=True)
        assert result["Gifts & Donations"] == pytest.approx(100.0)

    def test_categories_without_rollover_unchanged(self):
        base = {"Groceries": 350.0, "Gifts & Donations": 100.0}
        balances = {"Gifts & Donations": 50.0}
        result = effective_budgets_with_rollover(base, balances, condition_met=True)
        assert result["Groceries"] == pytest.approx(350.0)

    def test_does_not_mutate_base_budgets(self):
        base = {"Gifts & Donations": 100.0}
        original = dict(base)
        effective_budgets_with_rollover(base, {"Gifts & Donations": 50.0}, condition_met=True)
        assert base == original


# ---------------------------------------------------------------------------
# prior_completed_cycle
# ---------------------------------------------------------------------------

class TestPriorCompletedCycle:
    def test_returns_most_recent_past_cycle(self):
        txns = [
            _txn("2026-03", "Eating Out", 100),
            _txn("2026-04", "Eating Out", 100),
        ]
        assert prior_completed_cycle(txns, "2026-05") == "2026-04"

    def test_excludes_current_cycle(self):
        txns = [_txn("2026-05", "Eating Out", 100)]
        assert prior_completed_cycle(txns, "2026-05") is None

    def test_returns_none_with_no_history(self):
        assert prior_completed_cycle([], "2026-05") is None


# ---------------------------------------------------------------------------
# enabled_from
# ---------------------------------------------------------------------------

class TestEnabledFrom:
    """enabled_from causes compute_rollover_balances to skip earlier cycles."""

    def test_cycles_before_enabled_from_excluded(self):
        # Two prior cycles: 2026-03 (before enabled_from) and 2026-04 (after)
        # Only 2026-04 should count.
        txns = [
            _txn("2026-03", "Gifts & Donations", 0),   # $100 surplus — should be ignored
            _txn("2026-04", "Gifts & Donations", 60),  # $40 surplus — should count
        ]
        cfg = RolloverConfig(
            categories={"Gifts & Donations": RolloverCategoryConfig(cap=500.0)},
            condition=ConditionConfig(type="none"),
            enabled_from="2026-04",
        )
        balances = compute_rollover_balances(txns, _base_budgets(), cfg, "2026-05")
        assert balances["Gifts & Donations"] == pytest.approx(40.0)

    def test_all_cycles_excluded_when_enabled_from_is_current(self):
        # enabled_from matches current_cycle — no past cycles qualify.
        txns = [
            _txn("2026-03", "Gifts & Donations", 0),
            _txn("2026-04", "Gifts & Donations", 0),
        ]
        cfg = RolloverConfig(
            categories={"Gifts & Donations": RolloverCategoryConfig(cap=500.0)},
            condition=ConditionConfig(type="none"),
            enabled_from="2026-05",
        )
        balances = compute_rollover_balances(txns, _base_budgets(), cfg, "2026-05")
        assert balances["Gifts & Donations"] == 0.0

    def test_no_enabled_from_uses_all_history(self):
        # enabled_from=None should include all past cycles.
        txns = [
            _txn("2025-01", "Gifts & Donations", 0),  # $100 surplus
            _txn("2026-04", "Gifts & Donations", 0),  # $100 surplus
        ]
        cfg = RolloverConfig(
            categories={"Gifts & Donations": RolloverCategoryConfig(cap=500.0)},
            condition=ConditionConfig(type="none"),
            enabled_from=None,
        )
        balances = compute_rollover_balances(txns, _base_budgets(), cfg, "2026-05")
        assert balances["Gifts & Donations"] == pytest.approx(200.0)


# ---------------------------------------------------------------------------
# load_rollover_config
# ---------------------------------------------------------------------------

class TestLoadRolloverConfig:
    def test_returns_none_when_file_missing(self, tmp_path):
        result = load_rollover_config(tmp_path / "rollover.json")
        assert result is None

    def test_loads_valid_config(self, tmp_path):
        cfg_file = tmp_path / "rollover.json"
        cfg_file.write_text(json.dumps({
            "categories": {
                "Gifts & Donations": {"cap": 500},
                "Travel": {"cap": 2000, "allow_deficit": True},
            },
            "condition": {
                "type": "no_overspend_in",
                "categories": ["Eating Out"],
            },
        }))
        result = load_rollover_config(cfg_file)
        assert result is not None
        assert "Gifts & Donations" in result.categories
        assert result.categories["Gifts & Donations"].cap == 500.0
        assert result.categories["Gifts & Donations"].allow_deficit is False
        assert result.categories["Travel"].allow_deficit is True
        assert result.condition.type == "no_overspend_in"
        assert "Eating Out" in result.condition.categories

    def test_missing_condition_defaults_to_none(self, tmp_path):
        cfg_file = tmp_path / "rollover.json"
        cfg_file.write_text(json.dumps({"categories": {"Gifts & Donations": {"cap": 100}}}))
        result = load_rollover_config(cfg_file)
        assert result.condition.type == "none"

    def test_raises_on_invalid_format(self, tmp_path):
        cfg_file = tmp_path / "rollover.json"
        cfg_file.write_text("[1, 2, 3]")
        with pytest.raises(RuntimeError):
            load_rollover_config(cfg_file)

    def test_loads_enabled_from(self, tmp_path):
        cfg_file = tmp_path / "rollover.json"
        cfg_file.write_text(json.dumps({
            "categories": {"Gifts & Donations": {"cap": 500}},
            "condition": {"type": "none"},
            "enabled_from": "2026-05",
        }))
        result = load_rollover_config(cfg_file)
        assert result.enabled_from == "2026-05"

    def test_missing_enabled_from_defaults_to_none(self, tmp_path):
        cfg_file = tmp_path / "rollover.json"
        cfg_file.write_text(json.dumps({"categories": {"Gifts & Donations": {"cap": 100}}}))
        result = load_rollover_config(cfg_file)
        assert result.enabled_from is None
