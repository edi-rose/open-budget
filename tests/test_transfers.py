"""Tests for the transfer classifier (finance/transfers.py).

Covers:
- Layer A: pair-matching between household accounts
- Layer B: rule-based single-leg classification (transfer_rules.json)
- Layer C: default pass-through
- Property tests: internal pairs sum to zero, mutual exclusivity of predicates
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from finance.transfers import (
    classify,
    classify_pairs,
    classify_via_rules,
    load_transfer_rules,
)
from finance.spending import is_income, is_internal, is_spend

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def accounts_config() -> dict:
    """Minimal accounts config with the three test accounts."""
    return {
        "acc_test_spending": {"owner": "edi", "display_name": "Co-op Spending", "type": "cash"},
        "acc_test_savings":  {"owner": "edi", "display_name": "Co-op Savings",  "type": "cash"},
        "acc_test_home_loan": {"owner": "edi", "display_name": "ANZ Home Loan", "type": "liability"},
    }


@pytest.fixture
def account_types(accounts_config) -> dict:
    return {k: v["type"] for k, v in accounts_config.items()}


def _txn(id_, account_id, date_, amount, description="", merchant="") -> dict:
    """Build a minimal normalised transaction dict."""
    return {
        "id": id_,
        "account_id": account_id,
        "date": date_,
        "amount": float(amount),
        "description": description,
        "merchant": merchant,
        "transfer_role": "income" if float(amount) > 0 else "spend",
        "transfer_kind": None,
        "counter_account_id": None,
        "transfer_pair_id": None,
        "transfer_confidence": "default",
    }


# ---------------------------------------------------------------------------
# Layer A — pair matching
# ---------------------------------------------------------------------------


class TestPairMatching:
    def test_same_day_pair_classified_as_internal(self, account_types):
        txns = [
            _txn("a", "acc_test_spending", "2026-05-03", -200.0, "Internal transfer"),
            _txn("b", "acc_test_savings",  "2026-05-03",  200.0, "Internal transfer"),
        ]
        result = classify_pairs(txns, account_types)
        by_id = {t["id"]: t for t in result}

        assert by_id["a"]["transfer_role"] == "internal"
        assert by_id["b"]["transfer_role"] == "internal"
        assert by_id["a"]["transfer_confidence"] == "paired"
        assert by_id["b"]["transfer_confidence"] == "paired"

    def test_pair_shares_same_pair_id(self, account_types):
        txns = [
            _txn("a", "acc_test_spending", "2026-05-03", -200.0),
            _txn("b", "acc_test_savings",  "2026-05-03",  200.0),
        ]
        result = classify_pairs(txns, account_types)
        by_id = {t["id"]: t for t in result}
        assert by_id["a"]["transfer_pair_id"] == by_id["b"]["transfer_pair_id"]
        assert by_id["a"]["transfer_pair_id"] is not None

    def test_pair_cross_links_counter_account(self, account_types):
        txns = [
            _txn("a", "acc_test_spending", "2026-05-03", -200.0),
            _txn("b", "acc_test_savings",  "2026-05-03",  200.0),
        ]
        result = classify_pairs(txns, account_types)
        by_id = {t["id"]: t for t in result}
        assert by_id["a"]["counter_account_id"] == "acc_test_savings"
        assert by_id["b"]["counter_account_id"] == "acc_test_spending"

    def test_savings_transfer_kind(self, account_types):
        """Transfer from spending (cash) to savings (cash) → savings_out / savings_in."""
        txns = [
            _txn("a", "acc_test_spending", "2026-05-03", -500.0),
            _txn("b", "acc_test_savings",  "2026-05-03",  500.0),
        ]
        result = classify_pairs(txns, account_types)
        by_id = {t["id"]: t for t in result}
        # The outflow from spending goes to a "cash" type account → savings_out
        assert by_id["a"]["transfer_kind"] == "savings_out"
        # The inflow into savings comes from a "cash" type account → savings_in
        assert by_id["b"]["transfer_kind"] == "savings_in"

    def test_debt_payment_transfer_kind(self, account_types):
        """Payment from spending to home loan → debt_payment."""
        txns = [
            _txn("a", "acc_test_spending",  "2026-05-12", -2680.0, "HOME LOAN PAYMENT"),
            _txn("b", "acc_test_home_loan", "2026-05-12",  2680.0, "HOME LOAN PAYMENT"),
        ]
        result = classify_pairs(txns, account_types)
        by_id = {t["id"]: t for t in result}
        # The outflow from spending goes to a "liability" account → debt_payment
        assert by_id["a"]["transfer_kind"] == "debt_payment"
        assert by_id["a"]["transfer_role"] == "internal"

    def test_within_two_days_still_pairs(self, account_types):
        txns = [
            _txn("a", "acc_test_spending", "2026-05-01", -300.0),
            _txn("b", "acc_test_savings",  "2026-05-03",  300.0),
        ]
        result = classify_pairs(txns, account_types)
        by_id = {t["id"]: t for t in result}
        assert by_id["a"]["transfer_role"] == "internal"
        assert by_id["b"]["transfer_role"] == "internal"

    def test_three_days_apart_does_not_pair(self, account_types):
        txns = [
            _txn("a", "acc_test_spending", "2026-05-01", -300.0),
            _txn("b", "acc_test_savings",  "2026-05-04",  300.0),
        ]
        result = classify_pairs(txns, account_types)
        by_id = {t["id"]: t for t in result}
        assert by_id["a"]["transfer_pair_id"] is None
        assert by_id["b"]["transfer_pair_id"] is None

    def test_same_account_does_not_pair(self, account_types):
        txns = [
            _txn("a", "acc_test_spending", "2026-05-03", -100.0),
            _txn("b", "acc_test_spending", "2026-05-03",  100.0),
        ]
        result = classify_pairs(txns, account_types)
        by_id = {t["id"]: t for t in result}
        assert by_id["a"]["transfer_pair_id"] is None

    def test_unknown_account_not_paired(self, account_types):
        """A transaction from an account not in config must not pair."""
        txns = [
            _txn("a", "acc_test_spending", "2026-05-03", -100.0),
            _txn("b", "acc_EXTERNAL",      "2026-05-03",  100.0),
        ]
        result = classify_pairs(txns, account_types)
        by_id = {t["id"]: t for t in result}
        assert by_id["a"]["transfer_pair_id"] is None

    def test_each_transaction_pairs_at_most_once(self, account_types):
        """If two debits match the same credit, only the first pair is formed."""
        txns = [
            _txn("a1", "acc_test_spending", "2026-05-03", -200.0),
            _txn("a2", "acc_test_spending", "2026-05-03", -200.0),
            _txn("b",  "acc_test_savings",  "2026-05-03",  200.0),
        ]
        result = classify_pairs(txns, account_types)
        paired_count = sum(1 for t in result if t.get("transfer_pair_id"))
        assert paired_count == 2  # one pair (2 legs), one unpaired debit

    def test_property_paired_amounts_sum_to_zero(self, account_types):
        """For every paired_id, the two legs sum to exactly 0."""
        txns = [
            _txn("a", "acc_test_spending", "2026-05-03", -200.0),
            _txn("b", "acc_test_savings",  "2026-05-03",  200.0),
            _txn("c", "acc_test_spending", "2026-05-05", -500.0),
            _txn("d", "acc_test_savings",  "2026-05-05",  500.0),
        ]
        result = classify_pairs(txns, account_types)
        pairs: dict[str, list[float]] = {}
        for t in result:
            pid = t.get("transfer_pair_id")
            if pid:
                pairs.setdefault(pid, []).append(t["amount"])
        for pid, amounts in pairs.items():
            assert len(amounts) == 2
            assert round(sum(amounts), 10) == 0.0, f"pair {pid} does not sum to zero: {amounts}"


# ---------------------------------------------------------------------------
# Layer B — rule-based matching
# ---------------------------------------------------------------------------


class TestRuleAccountIdScoping:
    """Rules with account_id only fire on the matching source account."""

    @pytest.fixture
    def scoped_rules(self):
        return [
            {
                "pattern": "Rapid\\s+Save\\s+INTERNET\\s+XFR|Eftpos\\s+INTERNET\\s+XFR",
                "account_id": "acc_spending",
                "counter_account": "Rapid Save",
                "transfer_kind": "savings_out",
                "priority": 110,
            }
        ]

    def test_rule_fires_on_matching_account(self, scoped_rules):
        txn = _txn("a", "acc_spending", "2026-05-05", -500.0, "Eftpos INTERNET XFR")
        result = classify_via_rules([txn], scoped_rules)
        t = result[0]
        assert t["transfer_role"] == "internal"
        assert t["transfer_kind"] == "savings_out"
        assert t["counter_account_id"] == "Rapid Save"

    def test_rule_skipped_on_other_account(self, scoped_rules):
        """Same pattern on a different account must NOT fire the scoped rule."""
        txn = _txn("a", "acc_savings", "2026-05-05", 500.0, "Eftpos INTERNET XFR")
        result = classify_via_rules([txn], scoped_rules)
        t = result[0]
        # Should remain unclassified (default confidence)
        assert t["transfer_confidence"] == "default"
        assert t.get("transfer_role") != "internal"

    def test_unscoped_rule_fires_on_any_account(self):
        """A rule without account_id fires regardless of account."""
        rules = [
            {
                "pattern": "Whai\\s+Rawa",
                "counter_account": "Whai Rawa",
                "transfer_kind": "investment_contrib",
                "priority": 150,
            }
        ]
        for acc_id in ("acc_spending", "acc_OTHER"):
            txn = _txn("a", acc_id, "2026-05-05", -250.0, "Whai Rawa")
            result = classify_via_rules([txn], rules)
            assert result[0]["transfer_role"] == "internal"

    def test_priority_breaks_tie_between_specific_and_general(self):
        """A high-priority scoped rule should beat a lower-priority general rule."""
        rules = [
            {
                "pattern": "FX:\\s+EUR\\s+2800\\.24\\s+Edi\\s+Takutai\\s+Rose",
                "counter_account": "Tyla",
                "transfer_kind": "spousal_settle",
                "priority": 110,
            },
            {
                "pattern": "FX:\\s+EUR\\s+[\\d.]+\\s+Edi\\s+Takutai\\s+Rose",
                "counter_account": "Wise EUR",
                "transfer_kind": "fx_self",
                "priority": 100,
            },
        ]
        txn = _txn("a", "acc_spending", "2026-05-01", -2800.24,
                   "FX: EUR 2800.24 Edi Takutai Rose")
        result = classify_via_rules([txn], rules)
        t = result[0]
        assert t["transfer_kind"] == "spousal_settle"
        assert t["counter_account_id"] == "Tyla"

    def test_general_fx_rule_catches_unknown_amounts(self):
        """A generic FX pattern should match amounts not listed in specific rules."""
        rules = [
            {
                "pattern": "FX:\\s+EUR\\s+[\\d.]+\\s+Edi\\s+Takutai\\s+Rose",
                "counter_account": "Wise EUR",
                "transfer_kind": "fx_self",
                "priority": 100,
            },
        ]
        txn = _txn("a", "acc_spending", "2026-05-01", -999.99,
                   "FX: EUR 999.99 Edi Takutai Rose")
        result = classify_via_rules([txn], rules)
        assert result[0]["transfer_kind"] == "fx_self"
        assert result[0]["counter_account_id"] == "Wise EUR"

    def test_no_duplicate_patterns_in_production_rules(self):
        """Sanity-check: production transfer_rules.json has no duplicate (pattern, account_id) pairs."""
        rules = load_transfer_rules()
        seen: set[tuple[str, str | None]] = set()
        duplicates: list[str] = []
        for rule in rules:
            key = (rule["pattern"], rule.get("account_id"))
            if key in seen:
                duplicates.append(rule["pattern"])
            seen.add(key)
        assert not duplicates, (
            f"Duplicate (pattern, account_id) found in transfer_rules.json: {duplicates}"
        )


class TestRuleOwnerScoping:
    """Rules with owner only fire for that owner's transactions."""

    @pytest.fixture
    def owner_scoped_rules(self):
        return [
            {
                "pattern": "My\\s+Bank\\s+Transfer",
                "owner": "edi",
                "counter_account": "Edi Savings",
                "transfer_kind": "savings_out",
                "priority": 100,
            }
        ]

    def test_rule_fires_for_matching_owner(self, owner_scoped_rules):
        txn = _txn("a", "acc_ANY", "2026-05-01", -100.0, "My Bank Transfer")
        txn["owner"] = "edi"
        result = classify_via_rules([txn], owner_scoped_rules)
        assert result[0]["transfer_role"] == "internal"

    def test_rule_skipped_for_other_owner(self, owner_scoped_rules):
        txn = _txn("a", "acc_ANY", "2026-05-01", -100.0, "My Bank Transfer")
        txn["owner"] = "tyla"
        result = classify_via_rules([txn], owner_scoped_rules)
        assert result[0]["transfer_confidence"] == "default"


class TestRuleMatching:
    @pytest.fixture
    def sharesies_rules(self):
        return [
            {
                "pattern": "DC\\-\\s+SHARESIES\\s+NOMINEE\\s+LI\\s+Shares|sharesies",
                "counter_account": "Sharesies",
                "transfer_kind": "investment_contrib",
                "priority": 150,
            }
        ]

    def test_sharesies_classified_as_investment_contrib(self, sharesies_rules):
        txns = [_txn("a", "acc_test_spending", "2026-05-05", -250.0,
                      "DC- SHARESIES NOMINEE LI Shares")]
        result = classify_via_rules(txns, sharesies_rules)
        t = result[0]
        assert t["transfer_role"] == "internal"
        assert t["transfer_kind"] == "investment_contrib"
        assert t["counter_account_id"] == "Sharesies"
        assert t["transfer_confidence"] == "rule"

    def test_rule_matching_uses_merchant(self, sharesies_rules):
        txns = [_txn("a", "acc_test_spending", "2026-05-05", -250.0,
                      merchant="Sharesies")]
        result = classify_via_rules(txns, sharesies_rules)
        assert result[0]["transfer_role"] == "internal"

    def test_already_paired_skipped(self, sharesies_rules):
        """Transactions with confidence=paired must not be re-classified."""
        txn = _txn("a", "acc_test_spending", "2026-05-05", -250.0, "DC- SHARESIES NOMINEE LI Shares")
        txn["transfer_confidence"] = "paired"
        txn["transfer_role"] = "internal"
        result = classify_via_rules([txn], sharesies_rules)
        assert result[0]["transfer_confidence"] == "paired"

    def test_unmatched_transaction_unchanged(self, sharesies_rules):
        txn = _txn("a", "acc_test_spending", "2026-05-01", -45.0, "POS COUNTDOWN")
        result = classify_via_rules([txn], sharesies_rules)
        assert result[0]["transfer_role"] == "spend"
        assert result[0]["transfer_confidence"] == "default"


# ---------------------------------------------------------------------------
# Layer C — default pass-through
# ---------------------------------------------------------------------------


class TestDefaultClassification:
    def test_negative_amount_defaults_to_spend(self, accounts_config):
        txns = [_txn("a", "acc_EXTERNAL", "2026-05-01", -50.0, "COUNTDOWN")]
        result = classify(txns, accounts_config, transfer_rules=[])
        assert result[0]["transfer_role"] == "spend"
        assert result[0]["transfer_confidence"] == "default"

    def test_positive_amount_defaults_to_income(self, accounts_config):
        txns = [_txn("a", "acc_EXTERNAL", "2026-05-01", 5000.0, "SALARY")]
        result = classify(txns, accounts_config, transfer_rules=[])
        assert result[0]["transfer_role"] == "income"
        assert result[0]["transfer_confidence"] == "default"


# ---------------------------------------------------------------------------
# Integration: full classify() cascade with fixture transactions
# ---------------------------------------------------------------------------


class TestClassifyIntegration:
    @pytest.fixture
    def normalised_fixture_txns(self):
        """Load + normalise the sample fixture transactions."""
        from finance.transform import normalise_accounts, normalise_transactions
        raw_txns = json.loads((FIXTURES / "sample_akahu_transactions.json").read_text())
        raw_accs = json.loads((FIXTURES / "sample_akahu_accounts.json").read_text())
        account_map = {
            "acc_test_spending":  {"owner": "edi", "display_name": "Co-op Spending"},
            "acc_test_savings":   {"owner": "edi", "display_name": "Co-op Savings"},
            "acc_test_home_loan": {"owner": "edi", "display_name": "ANZ Home Loan"},
        }
        accounts = normalise_accounts(raw_accs, account_map)
        return normalise_transactions(raw_txns, accounts, fetched_at="2026-05-15T00:00:00+00:00")

    def test_internal_pair_classified(self, normalised_fixture_txns, accounts_config):
        rules = load_transfer_rules()
        result = classify(normalised_fixture_txns, accounts_config, transfer_rules=rules)
        by_id = {t["id"]: t for t in result}

        # trans_008 (+200 on savings) and trans_009 (-200 on spending) should be paired
        assert by_id["trans_008"]["transfer_role"] == "internal"
        assert by_id["trans_009"]["transfer_role"] == "internal"
        assert by_id["trans_008"]["transfer_pair_id"] == by_id["trans_009"]["transfer_pair_id"]
        assert by_id["trans_008"]["transfer_pair_id"] is not None

    def test_sharesies_contribution_via_rules(self, normalised_fixture_txns, accounts_config):
        rules = load_transfer_rules()
        result = classify(normalised_fixture_txns, accounts_config, transfer_rules=rules)
        by_id = {t["id"]: t for t in result}

        # trans_010 is a Sharesies contribution
        t = by_id["trans_010"]
        assert t["transfer_role"] == "internal"
        assert t["transfer_kind"] == "investment_contrib"
        assert t["transfer_confidence"] == "rule"

    def test_mortgage_payment_classified_as_debt_payment(self, normalised_fixture_txns, accounts_config):
        rules = load_transfer_rules()
        result = classify(normalised_fixture_txns, accounts_config, transfer_rules=rules)
        by_id = {t["id"]: t for t in result}

        # trans_013 (-2680 from spending) and trans_014 (+2680 on home loan) should pair
        assert by_id["trans_013"]["transfer_role"] == "internal"
        assert by_id["trans_013"]["transfer_kind"] == "debt_payment"
        assert by_id["trans_014"]["transfer_role"] == "internal"

    def test_mortgage_payment_not_counted_as_spend(self, normalised_fixture_txns, accounts_config):
        rules = load_transfer_rules()
        result = classify(normalised_fixture_txns, accounts_config, transfer_rules=rules)
        by_id = {t["id"]: t for t in result}
        assert not is_spend(by_id["trans_013"])
        assert not is_spend(by_id["trans_014"])

    def test_regular_spend_unchanged(self, normalised_fixture_txns, accounts_config):
        rules = load_transfer_rules()
        result = classify(normalised_fixture_txns, accounts_config, transfer_rules=rules)
        by_id = {t["id"]: t for t in result}

        # Countdown grocery is plain spend
        assert is_spend(by_id["trans_001"])
        assert not is_internal(by_id["trans_001"])

    def test_salary_unchanged(self, normalised_fixture_txns, accounts_config):
        rules = load_transfer_rules()
        result = classify(normalised_fixture_txns, accounts_config, transfer_rules=rules)
        by_id = {t["id"]: t for t in result}

        # Salary is not internal — it arrives from outside
        assert not is_internal(by_id["trans_005"])

    def test_reimbursement_stays_in_dead_zone(self, normalised_fixture_txns, accounts_config):
        """Anahera's +$25 reimbursement: not income (no Income category), not spend, not internal."""
        rules = load_transfer_rules()
        result = classify(normalised_fixture_txns, accounts_config, transfer_rules=rules)
        by_id = {t["id"]: t for t in result}
        t = by_id["trans_012"]
        # After classification: transfer_role=income (default for positive amount)
        # but it hasn't been categorised as Income yet — that happens in categorise.py.
        # At this stage we just confirm it is NOT classified as internal.
        assert not is_internal(t)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestProperties:
    def test_internal_pairs_sum_to_zero_across_all_accounts(self, accounts_config):
        """For every pair_id in output, the two paired legs sum to exactly 0."""
        account_types = {k: v["type"] for k, v in accounts_config.items()}
        txns = [
            _txn("a", "acc_test_spending", "2026-05-01", -100.0),
            _txn("b", "acc_test_savings",  "2026-05-01",  100.0),
            _txn("c", "acc_test_spending", "2026-05-02", -250.0),
            _txn("d", "acc_test_savings",  "2026-05-02",  250.0),
            _txn("e", "acc_test_spending", "2026-05-03", -50.0),  # no matching pair
        ]
        result = classify_pairs(txns, account_types)
        pairs: dict[str, list[float]] = {}
        for t in result:
            pid = t.get("transfer_pair_id")
            if pid:
                pairs.setdefault(pid, []).append(t["amount"])
        for pid, amounts in pairs.items():
            assert len(amounts) == 2
            assert abs(sum(amounts)) < 1e-9

    def test_predicates_consistent(self, accounts_config):
        """is_spend, is_income, is_internal are mutually exclusive for every transaction."""
        account_types = {k: v["type"] for k, v in accounts_config.items()}
        txns = [
            _txn("a", "acc_test_spending", "2026-05-01", -100.0),
            _txn("b", "acc_test_savings",  "2026-05-01",  100.0),
            _txn("c", "acc_EXTERNAL",      "2026-05-01", -50.0),
            _txn("d", "acc_EXTERNAL",      "2026-05-02",  3000.0),
        ]
        # Manually set salary category for trans d
        txns[-1]["final_category_top"] = "Income"

        result = classify(txns, accounts_config, transfer_rules=[])
        for t in result:
            flags = [is_spend(t), is_income(t), is_internal(t)]
            assert sum(flags) <= 1, (
                f"Transaction {t['id']} has multiple True predicates: "
                f"spend={flags[0]}, income={flags[1]}, internal={flags[2]}"
            )
