"""Transfer classifier — the single source of truth for transfer_role / transfer_kind.

Three-layer cascade (highest confidence wins):

    Layer A — pair matching
        Two legs in connected household accounts that offset each other within
        2 days.  Requires both account_ids to appear in config/accounts.json.
        Confidence: "paired".

    Layer B — single-leg rule matching
        A transaction whose merchant/description matches an entry in
        config/transfer_rules.json.  Used when only one side is visible
        (manual account, unconnected feed).
        Confidence: "rule".

    Layer C — default
        Everything else.  transfer_role derived from sign (income / spend).
        Confidence: "default".

Public API
----------
    classify(transactions, accounts_config, transfer_rules) -> list[dict]

The function is pure (no I/O once configs are loaded) and deterministic.

transfer_role values:
    "spend"    — money leaves the household (groceries, rent, …)
    "income"   — money enters the household under an Income category
    "internal" — moves between household-owned accounts; netted to zero

transfer_kind values (only when transfer_role == "internal"):
    "investment_contrib" — contribution to Sharesies / Whai Rawa / KiwiSaver / Hatch
    "investment_withdraw"— withdrawal from investment account back to bank
    "debt_payment"       — payment towards a tracked debt
    "cc_purchase_clearing" — credit-card direct-debit (specialised debt_payment)
    "fx_self"            — to/from own foreign-currency account
    "spousal_settle"     — Edi ↔ Tyla settlement inside the household
    "other_internal"     — fallback internal (includes cash-to-cash savings moves;
                           whether they are "savings" is determined by bucket membership)

    Retired (no longer emitted; bucket membership is the savings signal):
    "savings_in"         — retired; use bucket_inflows() instead
    "savings_out"        — retired; kept temporarily in transfer_rules.json for
                           one release, then converted to other_internal in Phase 4.3

transfer_confidence values:
    "paired"   — matched as a pair (Layer A)
    "rule"     — matched by transfer_rules.json (Layer B)
    "default"  — derived from sign (Layer C)
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import date
from pathlib import Path
from typing import Any

from .config import ACCOUNTS_CONFIG_FILE, TRANSFER_RULES_FILE, read_json

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Account-type → transfer_kind mapping
# Used by pair-matcher to infer kind from the destination account's type.
# ---------------------------------------------------------------------------

# Akahu sends type as uppercase strings; our internal model uses lowercase.
# This map normalises both forms so pair-matching works whether the accounts
# list came straight from normalise_accounts() (preserves Akahu uppercase) or
# from a config dict (uses our lowercase taxonomy).
_AKAHU_TYPE_NORM: dict[str, str] = {
    "CHECKING":   "cash",
    "SAVINGS":    "cash",
    "CREDITCARD": "liability",
    "LOAN":       "liability",
    "KIWISAVER":  "kiwisaver",
    "INVESTMENT": "investments",
    "FOREIGN":    "cash",
    "TERMDEPOSIT": "cash",
}


def _normalise_account_type(raw: str) -> str:
    """Normalise Akahu type strings (LOAN, CREDITCARD…) to internal taxonomy (liability…)."""
    return _AKAHU_TYPE_NORM.get(raw.upper(), raw.lower())


_DEST_KIND_MAP: dict[str, tuple[str, str]] = {
    # internal taxonomy type → (inflow kind, outflow kind)
    "cash":        ("savings_in",          "savings_out"),
    "investments": ("investment_contrib",  "investment_withdraw"),
    "kiwisaver":   ("investment_contrib",  "investment_withdraw"),
    "liability":   ("debt_payment",        "debt_payment"),
}


def _kind_from_account_type(account_type: str, amount: float) -> str:
    """Return transfer_kind for an internal transaction given the account type it belongs to."""
    kind_pair = _DEST_KIND_MAP.get(_normalise_account_type(account_type))
    if kind_pair is None:
        return "other_internal"
    # amount is the signed amount on *this* leg (negative = outflow from this account)
    inflow_kind, outflow_kind = kind_pair
    return inflow_kind if amount > 0 else outflow_kind


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------


def load_accounts_config(path: Path = ACCOUNTS_CONFIG_FILE) -> dict[str, dict[str, Any]]:
    """Return {account_id: {owner, display_name}} from config/accounts.json."""
    raw = read_json(path)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if not k.startswith("_") and isinstance(v, dict)}


def load_transfer_rules(path: Path = TRANSFER_RULES_FILE) -> list[dict[str, Any]]:
    """Return validated transfer rule entries from config/transfer_rules.json."""
    raw = read_json(path)
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise RuntimeError(f"{path} must be a JSON array")
    rules: list[dict[str, Any]] = []
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            continue
        if set(entry.keys()) <= {"_comment"}:
            continue
        if "pattern" not in entry:
            logger.warning("transfer_rules.json entry #%d missing 'pattern', skipping", i)
            continue
        try:
            re.compile(entry["pattern"], re.IGNORECASE)
        except re.error as exc:
            logger.warning("transfer_rules.json entry #%d invalid regex %r: %s", i, entry["pattern"], exc)
            continue
        rules.append(entry)
    return sorted(rules, key=lambda r: -int(r.get("priority", 0)))


# ---------------------------------------------------------------------------
# Layer A — pair matching
# ---------------------------------------------------------------------------


def _pair_id(a: dict[str, Any], b: dict[str, Any]) -> str:
    """Generate a stable pair identifier from two paired transaction ids."""
    ids = sorted([a["id"], b["id"]])
    h = hashlib.sha1("|".join(ids).encode()).hexdigest()[:8]
    return f"pair_{a['date']}_{h}"


def classify_pairs(
    transactions: list[dict[str, Any]],
    account_types: dict[str, str],
) -> list[dict[str, Any]]:
    """Layer A: match two-legged internal transfers between household accounts.

    Mutates a copy of each transaction in-place and returns the updated list.
    Already-paired transactions (transfer_confidence == "paired") are skipped.

    Matching criteria:
        - Both account_ids appear in account_types (i.e. in config/accounts.json)
        - Different account_ids
        - Amounts sum to 0 (exact)
        - Dates within 2 days of each other
        - Neither transaction already has a pair_id
    """
    txns = [dict(t) for t in transactions]   # shallow copy

    # Only consider transactions from known accounts
    candidates = [t for t in txns if t.get("account_id") in account_types]

    # Index by amount for O(n) matching
    from collections import defaultdict
    by_amount: dict[float, list[dict[str, Any]]] = defaultdict(list)
    for t in candidates:
        if not t.get("transfer_pair_id"):
            by_amount[float(t.get("amount", 0.0))].append(t)

    paired_ids: set[str] = set()

    for t in candidates:
        if t["id"] in paired_ids:
            continue
        if t.get("transfer_pair_id"):
            continue
        amt = float(t.get("amount", 0.0))
        if amt == 0:
            continue
        opposite_amount = -amt
        candidates_opposite = by_amount.get(opposite_amount, [])

        t_date = t.get("date", "")

        for other in candidates_opposite:
            if other["id"] == t["id"]:
                continue
            if other["id"] in paired_ids:
                continue
            if other.get("transfer_pair_id"):
                continue
            if other.get("account_id") == t.get("account_id"):
                continue  # must be different accounts

            other_date = other.get("date", "")
            if not _within_n_days(t_date, other_date, 2):
                continue

            # Match!
            pair_id = _pair_id(t, other)
            paired_ids.add(t["id"])
            paired_ids.add(other["id"])

            t_acc_type = account_types.get(t["account_id"], "cash")
            other_acc_type = account_types.get(other["account_id"], "cash")

            t_kind = _kind_from_account_type(other_acc_type, amt)
            other_kind = _kind_from_account_type(t_acc_type, opposite_amount)

            t["transfer_role"] = "internal"
            t["transfer_kind"] = t_kind
            t["counter_account_id"] = other["account_id"]
            t["transfer_pair_id"] = pair_id
            t["transfer_confidence"] = "paired"

            other["transfer_role"] = "internal"
            other["transfer_kind"] = other_kind
            other["counter_account_id"] = t["account_id"]
            other["transfer_pair_id"] = pair_id
            other["transfer_confidence"] = "paired"

            break   # each transaction only pairs once

    return txns


def _within_n_days(d1: str, d2: str, n: int) -> bool:
    """Return True if ISO date strings d1 and d2 are within n days of each other."""
    try:
        a = date.fromisoformat(d1)
        b = date.fromisoformat(d2)
        return abs((a - b).days) <= n
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# Layer B — single-leg rule matching
# ---------------------------------------------------------------------------


def classify_via_rules(
    transactions: list[dict[str, Any]],
    rules: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Layer B: apply transfer_rules.json patterns to unclassified transactions.

    Skips transactions already promoted to "paired" or "rule" confidence.

    Rules may carry two optional scoping fields that narrow when the rule fires:

    - ``account_id``: if present, only transactions whose ``account_id`` matches
      this value are considered.  Use this when the same pattern appears in both
      directions (e.g. "Eftpos INTERNET XFR" fires on both legs of a bank-to-
      savings transfer, but should only classify the outflow from the spending
      account).

    - ``owner``: if present, only transactions whose ``owner`` matches this value
      are considered.  Use this when a personal naming convention only applies to
      one household member.

    Both fields are optional and independent; a rule with neither fires on every
    unclassified transaction that matches the pattern.
    """
    compiled: list[tuple[re.Pattern[str], dict[str, Any]]] = []
    for rule in rules:
        try:
            compiled.append((re.compile(rule["pattern"], re.IGNORECASE), rule))
        except re.error:
            continue

    txns = [dict(t) for t in transactions]
    for t in txns:
        if t.get("transfer_confidence") in ("paired", "rule"):
            continue
        merchant = t.get("merchant", "") or ""
        description = t.get("description", "") or ""
        for pat, rule in compiled:
            # --- account_id scoping ---
            rule_account_id = rule.get("account_id")
            if rule_account_id and t.get("account_id") != rule_account_id:
                continue
            # --- owner scoping ---
            rule_owner = rule.get("owner")
            if rule_owner and t.get("owner") != rule_owner:
                continue
            if pat.search(merchant) or pat.search(description):
                t["transfer_role"] = "internal"
                t["transfer_kind"] = rule.get("transfer_kind", "other_internal")
                t["counter_account_id"] = rule.get("counter_account")
                t["transfer_confidence"] = "rule"
                break

    return txns


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def classify(
    transactions: list[dict[str, Any]],
    accounts_config: dict[str, dict[str, Any]] | None = None,
    transfer_rules: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Run the full three-layer classification cascade.

    Args:
        transactions:    normalised transaction list (from transform.py)
        accounts_config: {account_id: {owner, display_name, ...}} — from
                         load_accounts_config() or config/accounts.json.
                         Defaults to loading from disk.
        transfer_rules:  list of rule dicts from transfer_rules.json.
                         Defaults to loading from disk.

    Returns a new list; input is not mutated.
    """
    if accounts_config is None:
        accounts_config = load_accounts_config()
    if transfer_rules is None:
        transfer_rules = load_transfer_rules()

    # Build account_id → type map from accounts_config.
    # The config/accounts.json file doesn't store type, so we accept it as
    # unknown ("cash") unless the caller enriches it with the actual account
    # type from data/raw/accounts.json.  Pair-matching still works; kind
    # inference may be "other_internal" for unknown types.
    account_types: dict[str, str] = {
        acc_id: info.get("type", "cash")
        for acc_id, info in accounts_config.items()
    }

    # Layer A
    txns = classify_pairs(transactions, account_types)

    # Layer B
    txns = classify_via_rules(txns, transfer_rules)

    # Layer C — already set to default values in transform.normalise_transactions
    return txns


# ---------------------------------------------------------------------------
# Enriched entry point: merge account types from normalised accounts list
# ---------------------------------------------------------------------------


def classify_with_accounts(
    transactions: list[dict[str, Any]],
    accounts: list[dict[str, Any]],
    transfer_rules: list[dict[str, Any]] | None = None,
    accounts_config: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Classify using the full normalised accounts list (includes account type).

    `accounts` is the output of transform.normalise_accounts() — it carries
    both account_id and type so pair-matching can infer the right transfer_kind.

    `accounts_config` may be passed explicitly (useful in tests); otherwise it
    is loaded from config/accounts.json.  Only account IDs present in
    accounts_config are considered household accounts for pair-matching.

    This is the preferred entry point from the ingestion pipeline.
    """
    if accounts_config is None:
        accounts_config = load_accounts_config()

    # Build account_types from both config (to know which accounts are "ours")
    # and the normalised accounts list (to know their type).
    account_type_from_data: dict[str, str] = {a["id"]: a.get("type", "cash") for a in accounts}

    account_types: dict[str, str] = {
        acc_id: account_type_from_data.get(acc_id, "cash")
        for acc_id in accounts_config
    }

    if transfer_rules is None:
        transfer_rules = load_transfer_rules()

    txns = classify_pairs(transactions, account_types)
    txns = classify_via_rules(txns, transfer_rules)
    return txns
