"""Tests for the rules-based categoriser."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from finance.categorise import (
    Rule,
    apply_rules,
    coverage_summary,
    load_rules,
    load_taxonomy,
    validate_rules,
)
from finance.transform import normalise_accounts, normalise_transactions
from finance.transfers import classify_with_accounts, load_transfer_rules

FIXTURES = Path(__file__).parent / "fixtures"

# Account map used across fixtures — includes all three test accounts with types
# so pair-matching and transfer_kind inference work correctly.
_ACCOUNT_MAP = {
    "acc_test_spending":  {"owner": "edi", "display_name": "Co-op Spending",  "type": "cash"},
    "acc_test_savings":   {"owner": "edi", "display_name": "Co-op Savings",   "type": "cash"},
    "acc_test_home_loan": {"owner": "edi", "display_name": "ANZ Home Loan",   "type": "liability"},
}


@pytest.fixture
def categorised_sample() -> list[dict]:
    """Run the full pipeline (normalise → classify transfers → categorise) against fixtures."""
    raw_accounts = json.loads((FIXTURES / "sample_akahu_accounts.json").read_text())
    raw_txns = json.loads((FIXTURES / "sample_akahu_transactions.json").read_text())
    accounts = normalise_accounts(raw_accounts, _ACCOUNT_MAP)
    txns = normalise_transactions(raw_txns, accounts, fetched_at="2026-05-08T12:00:00+00:00")
    # Transfer classification must run before apply_rules
    txns = classify_with_accounts(txns, accounts, load_transfer_rules(), accounts_config=_ACCOUNT_MAP)
    return apply_rules(txns, load_rules())


# ---------------------------------------------------------------------------
# Rule loading + validation against shipped config
# ---------------------------------------------------------------------------


def test_shipped_rules_load_cleanly():
    rules = load_rules()
    assert len(rules) > 0
    assert all(isinstance(r, Rule) for r in rules)


def test_shipped_rules_resolve_to_taxonomy():
    rules = load_rules()
    taxonomy = load_taxonomy()
    warnings = validate_rules(rules, taxonomy)
    assert warnings == [], f"Unknown categories in rules: {warnings}"


# ---------------------------------------------------------------------------
# apply_rules behaviour
# ---------------------------------------------------------------------------


def test_each_sample_transaction_categorised(categorised_sample):
    for t in categorised_sample:
        assert "final_category" in t
        assert "final_category_top" in t
        assert "category_source" in t


def test_grocery_merchants_classified_as_groceries(categorised_sample):
    by_id = {t["id"]: t for t in categorised_sample}
    assert by_id["trans_001"]["final_category"] == "Groceries"  # Countdown
    assert by_id["trans_002"]["final_category"] == "Groceries"  # New World


def test_petrol_classified(categorised_sample):
    by_id = {t["id"]: t for t in categorised_sample}
    assert by_id["trans_003"]["final_category"] == "Transport > Petrol"
    assert by_id["trans_003"]["final_category_top"] == "Transport"


def test_subscription_via_description(categorised_sample):
    by_id = {t["id"]: t for t in categorised_sample}
    assert by_id["trans_004"]["final_category"] == "Bills > Subscriptions"


def test_salary_owner_filter(categorised_sample):
    by_id = {t["id"]: t for t in categorised_sample}
    assert by_id["trans_005"]["final_category"] == "Income > Salary"
    assert by_id["trans_005"]["category_source"] == "rule"


def test_unmatched_falls_back_to_uncategorised(categorised_sample):
    by_id = {t["id"]: t for t in categorised_sample}
    # Mystery Cafe — no rule, no akahu_category
    assert by_id["trans_007"]["final_category"] == "Uncategorised"
    assert by_id["trans_007"]["category_source"] == "default"


def test_priority_higher_wins():
    rules = [
        Rule(pattern="countdown", category="Groceries", priority=10),
        Rule(pattern="countdown", category="Eating Out", priority=100),
    ]
    out = apply_rules(
        [{"id": "x", "merchant": "Countdown", "description": "", "owner": "edi", "amount": -10, "akahu_category": ""}],
        rules,
    )
    assert out[0]["final_category"] == "Eating Out"


def test_owner_filter_on_rule():
    rules = [Rule(pattern="payco", category="Income > Salary", owner="edi", priority=50)]
    txns = [
        {"id": "a", "merchant": "PayCo", "description": "", "owner": "edi",  "amount": 100, "akahu_category": ""},
        {"id": "b", "merchant": "PayCo", "description": "", "owner": "tyla", "amount": 100, "akahu_category": ""},
    ]
    out = apply_rules(txns, rules)
    by_id = {t["id"]: t for t in out}
    assert by_id["a"]["final_category"] == "Income > Salary"
    assert by_id["b"]["final_category"] == "Uncategorised"


def test_apply_rules_does_not_mutate_input():
    rules = [Rule(pattern="x", category="Groceries")]
    src = [{"id": "x", "merchant": "x", "description": "", "owner": "edi", "amount": -1, "akahu_category": ""}]
    snapshot = json.dumps(src, sort_keys=True)
    apply_rules(src, rules)
    assert json.dumps(src, sort_keys=True) == snapshot


def test_coverage_summary(categorised_sample):
    counts = coverage_summary(categorised_sample)
    assert sum(counts.values()) == len(categorised_sample)


# ---------------------------------------------------------------------------
# Transfer classification integration (schema v2)
# ---------------------------------------------------------------------------


def test_pair_matched_transfer_classified_as_internal(categorised_sample):
    """trans_008 (+200 savings) and trans_009 (-200 spending) should be pair-matched."""
    by_id = {t["id"]: t for t in categorised_sample}
    assert by_id["trans_008"]["transfer_role"] == "internal"
    assert by_id["trans_009"]["transfer_role"] == "internal"
    assert by_id["trans_008"]["transfer_confidence"] == "paired"
    assert by_id["trans_008"]["transfer_pair_id"] == by_id["trans_009"]["transfer_pair_id"]


def test_mortgage_payment_not_counted_as_spend(categorised_sample):
    """trans_013 (-2680 home loan payment) must be internal, not spend."""
    from finance.spending import is_spend, is_internal
    by_id = {t["id"]: t for t in categorised_sample}
    assert by_id["trans_013"]["transfer_role"] == "internal"
    assert by_id["trans_013"]["transfer_kind"] == "debt_payment"
    assert not is_spend(by_id["trans_013"])
    assert is_internal(by_id["trans_013"])


def test_sharesies_contribution_internal_via_rule(categorised_sample):
    """trans_010 (Sharesies -250) matched by transfer_rules.json → internal."""
    by_id = {t["id"]: t for t in categorised_sample}
    assert by_id["trans_010"]["transfer_role"] == "internal"
    assert by_id["trans_010"]["transfer_kind"] == "investment_contrib"
    assert by_id["trans_010"]["transfer_confidence"] == "rule"


def test_coverage_summary_counts_internals(categorised_sample):
    """Internal transactions (paired + rule) appear under 'internal', not 'default' or 'ignore'."""
    counts = coverage_summary(categorised_sample)
    # At least the pair (trans_008/009), home loan pair (trans_013/014), and Sharesies rule
    assert counts.get("internal", 0) >= 5
