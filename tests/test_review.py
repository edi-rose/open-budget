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
    ignored_merchant_buckets_from,
    merchant_buckets_from,
    numbered_top_categories,
    remove_ignore_rules_for_merchant,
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


def test_merchant_buckets_excludes_rule_matched_transfers():
    """Regression: transfer_rules.json-matched txns must not reappear in review.

    apply_rules() sets category_source="default" on transfer-rule-matched
    transactions because it only knows about category rules.  The review must
    check transfer_role/transfer_confidence to avoid surfacing them again.
    """
    txns = [
        # Genuinely uncategorised — should appear
        {"id": "real", "merchant": "UnknownShop", "description": "", "owner": "edi",
         "amount": -30.0, "akahu_category": "", "final_category": "Uncategorised",
         "final_category_top": "Uncategorised", "category_source": "default",
         "transfer_role": "spend", "transfer_confidence": "default"},
        # Coded as transfer via transfer_rules.json (Layer B) — must NOT appear
        {"id": "xfer_rule", "merchant": "ANZ SAVINGS TRANSFER", "description": "", "owner": "edi",
         "amount": -500.0, "akahu_category": "", "final_category": "Uncategorised",
         "final_category_top": "Uncategorised", "category_source": "default",
         "transfer_role": "internal", "transfer_confidence": "rule"},
        # Pair-matched transfer (Layer A) — must NOT appear
        {"id": "xfer_pair", "merchant": "INTERNET TRANSFER", "description": "", "owner": "edi",
         "amount": -200.0, "akahu_category": "", "final_category": "Uncategorised",
         "final_category_top": "Uncategorised", "category_source": "default",
         "transfer_role": "internal", "transfer_confidence": "paired"},
    ]
    buckets = merchant_buckets_from(txns)
    merchants = [b.merchant for b in buckets]
    assert merchants == ["UnknownShop"], (
        f"Expected only UnknownShop but got: {merchants}. "
        "Transfer-rule-matched and pair-matched transactions must not appear in review."
    )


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


# ---------------------------------------------------------------------------
# ignored_merchant_buckets_from
# ---------------------------------------------------------------------------


def _make_txn(id_, merchant, amount, source):
    return {
        "id": id_, "merchant": merchant, "description": merchant,
        "owner": "edi", "amount": float(amount), "akahu_category": "",
        "final_category": "Ignored" if source == "ignore" else "Uncategorised",
        "final_category_top": "Ignored" if source == "ignore" else "Uncategorised",
        "category_source": source,
    }


def test_ignored_buckets_only_returns_ignore_source():
    txns = [
        _make_txn("a", "Feijoa", -3.91, "ignore"),
        _make_txn("b", "Countdown", -45.00, "rule"),
        _make_txn("c", "Mystery Cafe", -12.00, "default"),
    ]
    buckets = ignored_merchant_buckets_from(txns)
    merchants = [b.merchant for b in buckets]
    assert merchants == ["Feijoa"]


def test_ignored_buckets_sorted_by_spend_desc():
    txns = [
        _make_txn("a", "SmallIgnored", -5.00, "ignore"),
        _make_txn("b", "BigIgnored", -99.00, "ignore"),
        _make_txn("c", "BigIgnored", -1.00, "ignore"),
    ]
    buckets = ignored_merchant_buckets_from(txns)
    assert [b.merchant for b in buckets] == ["BigIgnored", "SmallIgnored"]
    assert buckets[0].count == 2
    assert buckets[0].total_abs == 100.00


def test_ignored_buckets_empty_when_none_ignored():
    txns = [_make_txn("a", "Countdown", -45.00, "rule")]
    assert ignored_merchant_buckets_from(txns) == []


# ---------------------------------------------------------------------------
# remove_ignore_rules_for_merchant
# ---------------------------------------------------------------------------


def test_remove_ignore_rule_removes_matching_entry(tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps([
        {"pattern": "feijoa", "ignore": True, "priority": 100},
        {"pattern": "countdown", "category": "Groceries", "priority": 100},
    ]))
    removed = remove_ignore_rules_for_merchant("Feijoa", path=path)
    assert removed == 1
    data = json.loads(path.read_text())
    assert len(data) == 1
    assert data[0]["pattern"] == "countdown"


def test_remove_ignore_rule_leaves_category_rules_intact(tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps([
        {"pattern": "feijoa", "category": "Groceries", "priority": 100},
    ]))
    removed = remove_ignore_rules_for_merchant("Feijoa", path=path)
    assert removed == 0
    data = json.loads(path.read_text())
    assert len(data) == 1  # category rule untouched


def test_remove_ignore_rule_handles_missing_file(tmp_path):
    path = tmp_path / "nonexistent.json"
    removed = remove_ignore_rules_for_merchant("Feijoa", path=path)
    assert removed == 0


def test_remove_ignore_rule_removes_multiple_matching(tmp_path):
    """Edge case: if the same merchant was ignored twice, both are removed."""
    path = tmp_path / "rules.json"
    path.write_text(json.dumps([
        {"pattern": "feijoa", "ignore": True, "priority": 100},
        {"pattern": "feijoa", "ignore": True, "priority": 50},
        {"pattern": "countdown", "category": "Groceries", "priority": 100},
    ]))
    removed = remove_ignore_rules_for_merchant("Feijoa", path=path)
    assert removed == 2
    data = json.loads(path.read_text())
    assert len(data) == 1


def test_remove_ignore_rule_preserves_comment_entries(tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps([
        {"_comment": "header"},
        {"pattern": "feijoa", "ignore": True, "priority": 100},
    ]))
    remove_ignore_rules_for_merchant("Feijoa", path=path)
    data = json.loads(path.read_text())
    assert data[0]["_comment"] == "header"


# ---------------------------------------------------------------------------
# --review-ignored end-to-end (run_interactive with review_ignored=True)
# ---------------------------------------------------------------------------


def test_review_ignored_reassigns_merchant(tmp_path, monkeypatch):
    """Choosing a category in --review-ignored mode removes the ignore rule
    and writes a new category rule."""
    import finance.review as rev_mod
    from finance.review import run_interactive

    rules_path = tmp_path / "rules.json"
    rules_path.write_text(json.dumps([
        {"pattern": "feijoa", "ignore": True, "priority": 100},
    ]))

    # Simulate categorised data: only Feijoa is ignored
    txns = [_make_txn("a", "Feijoa", -3.91, "ignore")]
    monkeypatch.setattr(rev_mod, "load_categorised", lambda: txns)
    monkeypatch.setattr(rev_mod, "save_categorised", lambda _: None)

    inputs = iter(["Groceries", ""])  # category then accept default pattern
    run_interactive(
        review_ignored=True,
        input_fn=lambda _: next(inputs),
        rules_path=rules_path,
        transfer_rules_path=tmp_path / "transfer_rules.json",
    )

    data = json.loads(rules_path.read_text())
    # Old ignore rule gone, new category rule present
    assert not any(e.get("ignore") for e in data), "old ignore rule should be removed"
    assert any(e.get("category") == "Groceries" for e in data), "new category rule should exist"


def test_review_ignored_keep_ignoring_leaves_rule_intact(tmp_path, monkeypatch):
    """Pressing 'k' in --review-ignored mode leaves the existing rule untouched."""
    import finance.review as rev_mod
    from finance.review import run_interactive

    rules_path = tmp_path / "rules.json"
    original = [{"pattern": "feijoa", "ignore": True, "priority": 100}]
    rules_path.write_text(json.dumps(original))

    txns = [_make_txn("a", "Feijoa", -3.91, "ignore")]
    monkeypatch.setattr(rev_mod, "load_categorised", lambda: txns)
    monkeypatch.setattr(rev_mod, "save_categorised", lambda _: None)

    run_interactive(
        review_ignored=True,
        input_fn=lambda _: "k",  # keep ignoring
        rules_path=rules_path,
        transfer_rules_path=tmp_path / "transfer_rules.json",
    )

    data = json.loads(rules_path.read_text())
    assert data == original  # file completely unchanged
