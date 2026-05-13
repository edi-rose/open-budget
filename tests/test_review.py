"""Tests for the review module's pure helpers + the ignore-flag end-to-end."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from finance.categorise import (
    IGNORED_LABEL,
    Rule,
    apply_rules,
    coverage_summary,
    load_rules,
    load_taxonomy,
)
from finance.review import (
    append_rule_to_config,
    default_pattern_for,
    merchant_buckets_from,
    numbered_top_categories,
    resolve_input_to_category,
)
from finance.spending import is_ignored, is_income, is_spend
from finance.transform import normalise_accounts, normalise_transactions

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Ignore flag
# ---------------------------------------------------------------------------


def test_ignore_rule_marks_transactions_as_ignored():
    rules = [Rule(pattern="(?i)feijoa", ignore=True, priority=100)]
    txns = [{"id": "x", "merchant": "Feijoa", "description": "", "owner": "edi",
             "amount": -3.91, "akahu_category": ""}]
    out = apply_rules(txns, rules)
    assert out[0]["final_category"] == IGNORED_LABEL
    assert out[0]["final_category_top"] == IGNORED_LABEL
    assert out[0]["category_source"] == "ignore"


def test_ignored_excluded_from_spend_and_income():
    rules = [Rule(pattern="feijoa", ignore=True, priority=100)]
    txns = [
        {"id": "ignored",  "merchant": "Feijoa", "description": "", "owner": "edi",
         "amount": -3.91, "akahu_category": ""},
        {"id": "spend",    "merchant": "Countdown", "description": "", "owner": "edi",
         "amount": -45.00, "akahu_category": ""},
    ]
    out = apply_rules(txns, rules)
    by_id = {t["id"]: t for t in out}
    assert is_ignored(by_id["ignored"])
    assert not is_spend(by_id["ignored"])
    assert not is_income(by_id["ignored"])
    assert is_spend(by_id["spend"])


def test_rule_without_category_or_ignore_is_invalid():
    with pytest.raises(ValueError):
        Rule(pattern="x", category="", ignore=False)


def test_coverage_summary_includes_ignore():
    rules = [Rule(pattern="feijoa", ignore=True, priority=100)]
    txns = [{"id": "x", "merchant": "Feijoa", "description": "", "owner": "edi",
             "amount": -1, "akahu_category": ""}]
    out = apply_rules(txns, rules)
    counts = coverage_summary(out)
    assert counts["ignore"] == 1


def test_load_rules_accepts_ignore_entries(tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps([
        {"pattern": "feijoa", "ignore": True, "priority": 100},
        {"pattern": "countdown", "category": "Groceries", "priority": 50},
    ]))
    rules = load_rules(path)
    assert len(rules) == 2
    assert rules[0].ignore is True
    assert rules[0].category == ""
    assert rules[1].category == "Groceries"


# ---------------------------------------------------------------------------
# merchant_buckets_from — only "default" sources, sorted by spend desc
# ---------------------------------------------------------------------------


@pytest.fixture
def categorised_with_uncategorised() -> list[dict]:
    raw_accounts = json.loads((FIXTURES / "sample_akahu_accounts.json").read_text())
    raw_txns = json.loads((FIXTURES / "sample_akahu_transactions.json").read_text())
    account_map = {
        "acc_test_spending": {"owner": "edi", "display_name": "Co-op Spending"},
        "acc_test_savings": {"owner": "edi", "display_name": "Co-op Savings"},
    }
    accounts = normalise_accounts(raw_accounts, account_map)
    txns = normalise_transactions(raw_txns, accounts, fetched_at="x")
    return apply_rules(txns, load_rules())


def test_merchant_buckets_excludes_categorised(categorised_with_uncategorised):
    buckets = merchant_buckets_from(categorised_with_uncategorised)
    merchants = [b.merchant for b in buckets]
    # Countdown, New World, Z Energy, Spotify, Mero — all rule-matched, excluded
    assert "Countdown" not in merchants
    assert "Mero Limited" not in merchants
    # Mystery Cafe + Internal transfer — uncategorised, included
    assert "Mystery Cafe" in merchants


def test_merchant_buckets_sorted_by_total_desc():
    txns = [
        {"id": "a", "merchant": "SmallShop", "description": "", "owner": "edi",
         "amount": -5.0, "akahu_category": "", "final_category": "Uncategorised",
         "final_category_top": "Uncategorised", "category_source": "default"},
        {"id": "b", "merchant": "BigShop", "description": "", "owner": "edi",
         "amount": -120.0, "akahu_category": "", "final_category": "Uncategorised",
         "final_category_top": "Uncategorised", "category_source": "default"},
    ]
    buckets = merchant_buckets_from(txns)
    assert [b.merchant for b in buckets] == ["BigShop", "SmallShop"]


def test_merchant_buckets_aggregates_count_and_total():
    txns = [
        {"id": f"t{i}", "merchant": "Cafe", "description": f"d{i}", "owner": "edi",
         "amount": -10.0, "akahu_category": "", "final_category": "Uncategorised",
         "final_category_top": "Uncategorised", "category_source": "default"}
        for i in range(5)
    ]
    buckets = merchant_buckets_from(txns)
    assert len(buckets) == 1
    assert buckets[0].count == 5
    assert buckets[0].total_abs == 50.0
    assert len(buckets[0].samples) == 3   # capped at 3


# ---------------------------------------------------------------------------
# default_pattern_for — escaping + space normalisation
# ---------------------------------------------------------------------------


def test_default_pattern_escapes_regex_metachars():
    pat = default_pattern_for("Pickle & Pie")
    # & is escaped, spaces become \s+
    assert pat == r"Pickle\s+\&\s+Pie"
    import re
    assert re.search(pat, "Pickle  &   Pie", re.IGNORECASE)
    assert re.search(pat, "PICKLE & PIE", re.IGNORECASE)


def test_default_pattern_handles_apostrophe():
    pat = default_pattern_for("PAK'nSAVE")
    import re
    assert re.search(pat, "PAK'NSAVE", re.IGNORECASE)


# ---------------------------------------------------------------------------
# resolve_input_to_category
# ---------------------------------------------------------------------------


def test_resolve_input_by_number(monkeypatch):
    taxonomy = load_taxonomy()
    top = numbered_top_categories(taxonomy)
    # First top-level — this is alphabetical so should be "Bills" or similar
    first = top[0]
    cat = resolve_input_to_category("1", taxonomy, top)
    assert cat == first


def test_resolve_input_number_plus_subcat():
    taxonomy = load_taxonomy()
    top = numbered_top_categories(taxonomy)
    # Find "Eating Out" index
    idx = top.index("Eating Out") + 1
    cat = resolve_input_to_category(f"{idx} lunch", taxonomy, top)
    assert cat == "Eating Out > Lunch"


def test_resolve_input_full_path():
    taxonomy = load_taxonomy()
    top = numbered_top_categories(taxonomy)
    assert resolve_input_to_category("Eating Out > Coffee", taxonomy, top) == "Eating Out > Coffee"


def test_resolve_input_case_insensitive():
    taxonomy = load_taxonomy()
    top = numbered_top_categories(taxonomy)
    assert resolve_input_to_category("groceries", taxonomy, top) == "Groceries"


def test_resolve_input_returns_none_on_unknown():
    taxonomy = load_taxonomy()
    top = numbered_top_categories(taxonomy)
    assert resolve_input_to_category("not-a-thing", taxonomy, top) is None


# ---------------------------------------------------------------------------
# append_rule_to_config — round-trips
# ---------------------------------------------------------------------------


def test_append_rule_to_config_round_trip(tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps([
        {"_comment": "header"},
        {"pattern": "countdown", "category": "Groceries", "priority": 100},
    ]))
    append_rule_to_config(
        {"pattern": "uber eats", "category": "Eating Out > Delivery", "priority": 100},
        path=path,
    )
    data = json.loads(path.read_text())
    assert len(data) == 3
    assert data[2]["category"] == "Eating Out > Delivery"
    # Original entries preserved
    assert data[0]["_comment"] == "header"
    assert data[1]["category"] == "Groceries"


def test_append_rule_to_config_creates_file(tmp_path):
    path = tmp_path / "new.json"
    append_rule_to_config({"pattern": "x", "ignore": True, "priority": 100}, path=path)
    data = json.loads(path.read_text())
    assert data == [{"pattern": "x", "ignore": True, "priority": 100}]
