"""Tests for assign_pay_cycles_from_salary and apply_rules × akahu_map."""

from __future__ import annotations

from finance.categorise import (
    IGNORED_LABEL,
    Rule,
    apply_rules,
    assign_pay_cycles_from_salary,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_txn(
    id: str,
    date: str,
    amount: float,
    merchant: str = "Shop",
    category: str = "Uncategorised",
    *,
    owner: str = "edi",
    akahu_category: str = "",
) -> dict:
    return {
        "id": id,
        "date": date,
        "amount": amount,
        "merchant": merchant,
        "description": merchant,
        "owner": owner,
        "akahu_category": akahu_category,
        "final_category": category,
        "final_category_top": category.split(" > ", 1)[0],
        "category_source": "default",
    }


def _salary(id: str, date: str, owner: str = "edi") -> dict:
    return _make_txn(id, date, 3000.0, merchant="Employer Ltd",
                     category="Income > Salary", owner=owner)


# ---------------------------------------------------------------------------
# assign_pay_cycles_from_salary — single salary stream
# ---------------------------------------------------------------------------


def test_single_salary_stamps_own_cycle():
    txns = [
        _salary("pay1", "2026-04-18"),
        _make_txn("s1", "2026-04-19", -50),
        _make_txn("s2", "2026-04-25", -20),
    ]
    out = {t["id"]: t for t in assign_pay_cycles_from_salary(txns)}
    assert out["pay1"]["pay_cycle"] == "2026-04"
    assert out["s1"]["pay_cycle"] == "2026-04"
    assert out["s2"]["pay_cycle"] == "2026-04"


def test_transactions_before_first_salary_get_first_cycle():
    txns = [
        _make_txn("early", "2026-03-01", -10),
        _salary("pay1", "2026-03-20"),
        _make_txn("after", "2026-03-25", -5),
    ]
    out = {t["id"]: t for t in assign_pay_cycles_from_salary(txns)}
    # "early" is before first salary but must still get a cycle — the first one
    assert out["early"]["pay_cycle"] == "2026-03"
    assert out["after"]["pay_cycle"] == "2026-03"


def test_salary_day_itself_belongs_to_its_own_cycle():
    txns = [
        _salary("pay1", "2026-04-18"),
        _make_txn("same_day", "2026-04-18", -5),
    ]
    out = {t["id"]: t for t in assign_pay_cycles_from_salary(txns)}
    assert out["same_day"]["pay_cycle"] == "2026-04"


# ---------------------------------------------------------------------------
# assign_pay_cycles_from_salary — multiple salary events
# ---------------------------------------------------------------------------


def test_multiple_salaries_partition_correctly():
    txns = [
        _salary("pay1", "2026-03-20"),
        _make_txn("t1", "2026-03-22", -10),
        _make_txn("t2", "2026-04-01", -15),
        _salary("pay2", "2026-04-18"),
        _make_txn("t3", "2026-04-19", -20),
        _make_txn("t4", "2026-04-30", -25),
        _salary("pay3", "2026-05-16"),
        _make_txn("t5", "2026-05-20", -30),
    ]
    out = {t["id"]: t for t in assign_pay_cycles_from_salary(txns)}
    assert out["t1"]["pay_cycle"] == "2026-03"
    assert out["t2"]["pay_cycle"] == "2026-03"   # before pay2
    assert out["t3"]["pay_cycle"] == "2026-04"
    assert out["t4"]["pay_cycle"] == "2026-04"
    assert out["t5"]["pay_cycle"] == "2026-05"


def test_multiple_salaries_do_not_mutate_input():
    import json
    txns = [
        _salary("pay1", "2026-04-18"),
        _make_txn("t1", "2026-04-20", -10),
    ]
    snapshot = json.dumps(txns, sort_keys=True)
    assign_pay_cycles_from_salary(txns)
    assert json.dumps(txns, sort_keys=True) == snapshot


# ---------------------------------------------------------------------------
# assign_pay_cycles_from_salary — no salary fallback
# ---------------------------------------------------------------------------


def test_no_salary_returns_input_unchanged():
    txns = [
        _make_txn("t1", "2026-04-01", -10, category="Groceries"),
        _make_txn("t2", "2026-04-15", -20, category="Transport > Petrol"),
    ]
    # Pre-assign a pay_cycle from some earlier step
    for t in txns:
        t["pay_cycle"] = "2026-04"

    out = assign_pay_cycles_from_salary(txns)
    # No salary → returned as-is (same objects, unchanged values)
    assert out is txns
    assert all(t["pay_cycle"] == "2026-04" for t in out)


def test_no_salary_preserves_existing_pay_cycle_field():
    txns = [_make_txn("t1", "2026-04-01", -10)]
    txns[0]["pay_cycle"] = "2026-04"
    out = assign_pay_cycles_from_salary(txns)
    assert out[0]["pay_cycle"] == "2026-04"


# ---------------------------------------------------------------------------
# assign_pay_cycles_from_salary — multi-owner
# ---------------------------------------------------------------------------


def test_two_owners_independent_cycles():
    """Each owner's transactions are bucketed by their own salary dates."""
    txns = [
        _salary("edi_pay1", "2026-03-20", owner="edi"),
        _make_txn("edi_t1", "2026-03-22", -10, owner="edi"),
        _salary("edi_pay2", "2026-04-18", owner="edi"),
        _make_txn("edi_t2", "2026-04-20", -20, owner="edi"),
        # Tyla is paid on a different schedule
        _salary("tyla_pay1", "2026-04-01", owner="tyla"),
        _make_txn("tyla_t1", "2026-04-05", -15, owner="tyla"),
        _salary("tyla_pay2", "2026-04-29", owner="tyla"),
        _make_txn("tyla_t2", "2026-05-01", -25, owner="tyla"),
    ]
    out = {t["id"]: t for t in assign_pay_cycles_from_salary(txns)}

    # Edi's cycle boundaries come from Edi's salary dates
    assert out["edi_t1"]["pay_cycle"] == "2026-03"
    assert out["edi_t2"]["pay_cycle"] == "2026-04"

    # Tyla's cycle boundaries come from Tyla's salary dates
    assert out["tyla_t1"]["pay_cycle"] == "2026-04"
    assert out["tyla_t2"]["pay_cycle"] == "2026-04"


def test_owner_without_salary_is_not_restamped():
    """An owner with no salary transactions keeps whatever pay_cycle was set."""
    txns = [
        _salary("edi_pay1", "2026-04-18", owner="edi"),
        _make_txn("edi_t1", "2026-04-20", -10, owner="edi"),
        _make_txn("joint_t1", "2026-04-20", -50, owner="joint"),
    ]
    txns[-1]["pay_cycle"] = "2026-04-fixed"

    out = {t["id"]: t for t in assign_pay_cycles_from_salary(txns)}

    # Edi gets stamped normally
    assert out["edi_t1"]["pay_cycle"] == "2026-04"
    # Joint account retains its existing value because joint has no salary
    assert out["joint_t1"]["pay_cycle"] == "2026-04-fixed"


def test_two_owners_one_has_salary_other_passthrough():
    """Only owners with salary events are restamped; others pass through unchanged."""
    txns = [
        _salary("edi_pay1", "2026-03-20", owner="edi"),
        _make_txn("edi_t1", "2026-03-22", -10, owner="edi"),
        _make_txn("shared1", "2026-03-25", -5, owner="shared"),
    ]
    txns[-1]["pay_cycle"] = "original"
    out = {t["id"]: t for t in assign_pay_cycles_from_salary(txns)}

    assert out["edi_t1"]["pay_cycle"] == "2026-03"
    assert out["shared1"]["pay_cycle"] == "original"


# ---------------------------------------------------------------------------
# apply_rules × akahu_map — hit, ignore, miss
# ---------------------------------------------------------------------------


def _bare_txn(id: str, merchant: str, akahu_category: str = "") -> dict:
    """Minimal transaction with no existing rule-applied fields."""
    return {
        "id": id,
        "merchant": merchant,
        "description": merchant,
        "owner": "edi",
        "amount": -10.0,
        "akahu_category": akahu_category,
    }


def test_akahu_map_hit_maps_to_taxonomy():
    """An Akahu category in the map should resolve to our taxonomy path."""
    akahu_map = {"Food and Drink": "Groceries"}
    txn = _bare_txn("t1", "Unknown Shop", akahu_category="Food and Drink")
    out = apply_rules([txn], rules=[], akahu_map=akahu_map)
    assert out[0]["final_category"] == "Groceries"
    assert out[0]["category_source"] == "akahu_map"


def test_akahu_map_hit_prefers_rule_over_map():
    """A matching regex rule should win over the akahu_map entry."""
    rules = [Rule(pattern="countdown", category="Groceries", priority=50)]
    akahu_map = {"Food and Drink": "Eating Out"}   # would map to wrong cat if used
    txn = _bare_txn("t1", "Countdown", akahu_category="Food and Drink")
    out = apply_rules([txn], rules=rules, akahu_map=akahu_map)
    assert out[0]["final_category"] == "Groceries"
    assert out[0]["category_source"] == "rule"


def test_akahu_map_ignore_sets_ignored_label():
    """A None value in akahu_map means 'ignore this category'."""
    akahu_map = {"Transfers": None}
    txn = _bare_txn("t1", "Bank Transfer", akahu_category="Transfers")
    out = apply_rules([txn], rules=[], akahu_map=akahu_map)
    assert out[0]["final_category"] == IGNORED_LABEL
    assert out[0]["category_source"] == "ignore"


def test_akahu_map_miss_falls_back_to_raw_akahu_category():
    """An Akahu category not in the map falls back to the raw Akahu category string."""
    akahu_map = {"Food and Drink": "Groceries"}  # no entry for "Entertainment"
    txn = _bare_txn("t1", "Netflix", akahu_category="Entertainment")
    out = apply_rules([txn], rules=[], akahu_map=akahu_map)
    assert out[0]["final_category"] == "Entertainment"
    assert out[0]["category_source"] == "akahu"


def test_akahu_map_miss_no_akahu_category_falls_back_to_uncategorised():
    """No rule, no map hit, no Akahu category → Uncategorised."""
    txn = _bare_txn("t1", "Mystery Vendor", akahu_category="")
    out = apply_rules([txn], rules=[], akahu_map={})
    assert out[0]["final_category"] == "Uncategorised"
    assert out[0]["category_source"] == "default"


def test_akahu_map_empty_dict_skips_map_lookup():
    """Empty akahu_map: Akahu category falls through as raw source."""
    txn = _bare_txn("t1", "SomeShop", akahu_category="Retail")
    out = apply_rules([txn], rules=[], akahu_map={})
    assert out[0]["final_category"] == "Retail"
    assert out[0]["category_source"] == "akahu"
