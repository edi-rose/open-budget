"""Pure transformations: Akahu API dicts → our internal shape.

No I/O. No side effects. Trivially unit-testable.

Internal shapes (also documented as JSON in data/raw/):

    Account:
        {
          "id":            "acc_xxx",
          "owner":         "edi" | "tyla" | "joint",
          "display_name":  "Co-operative Bank — Spending",
          "bank":          "Co-operative Bank",
          "name":          "Spending",
          "balance":       1234.56,
          "currency":      "NZD"
        }

    Transaction:
        {
          "id":              "trans_xxx",      # akahu_id, primary key
          "date":            "2026-04-15",     # ISO calendar date
          "calendar_month":  "2026-04",
          "pay_cycle":       "2026-04",
          "owner":           "edi",
          "account_id":      "acc_xxx",
          "account":         "Co-op Spending", # display name
          "description":     "EFTPOS COUNTDOWN ...",
          "merchant":        "Countdown",
          "amount":          -45.20,           # negative = spend
          "akahu_category":  "Groceries",
          "fetched_at":      "2026-05-08T...", # UTC ISO timestamp

          # Transfer classification (schema v2) — see finance/transfers.py
          "transfer_role":       "spend",      # spend | income | internal
          "transfer_kind":       null,         # only when role == "internal"
          "counter_account_id":  null,         # other account / counterparty key
          "transfer_pair_id":    null,         # shared between both legs of a pair
          "transfer_confidence": "default"     # paired | rule | inferred | default
        }
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from .config import (
    _default_owner,
    display_name_for_account,
    owner_for_account,
    to_calendar_month,
    to_pay_cycle,
)

# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------


def normalise_accounts(
    raw_accounts: list[dict[str, Any]],
    account_map: dict[str, dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Reshape Akahu /accounts items into our internal account shape."""
    out: list[dict[str, Any]] = []
    for acc in raw_accounts:
        acc_id = acc.get("_id", "")
        connection = acc.get("connection") or {}
        bank = connection.get("name", "") if isinstance(connection, dict) else ""
        name = acc.get("name", "")
        display_fallback = f"{bank} — {name}" if bank and name else (name or bank or "")
        balance_obj = acc.get("balance") or {}

        meta = acc.get("meta") or {}
        breakdown = meta.get("breakdown") or None
        portfolio = meta.get("portfolio") or None

        out.append({
            "id": acc_id,
            "owner": owner_for_account(acc_id, account_map),
            "display_name": display_name_for_account(acc_id, display_fallback, account_map),
            "bank": bank,
            "name": name,
            "type": acc.get("type", ""),
            "balance": float(balance_obj.get("current", 0.0) or 0.0),
            "currency": balance_obj.get("currency", "NZD"),
            "breakdown": breakdown,
            "portfolio": portfolio,
            "refreshed": acc.get("refreshed", {}).get("balance"),
        })
    out.sort(key=lambda a: (a["owner"], a["display_name"]))
    return out


# ---------------------------------------------------------------------------
# Transactions
# ---------------------------------------------------------------------------


def normalise_transactions(
    raw_transactions: list[dict[str, Any]],
    accounts: list[dict[str, Any]],
    *,
    fetched_at: str | None = None,
) -> list[dict[str, Any]]:
    """Reshape Akahu /transactions items into our internal transaction shape.

    `accounts` should be the *normalised* account list (from
    `normalise_accounts`) so we can look up owner + display name without
    hitting the file system again.
    """
    if fetched_at is None:
        fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    accounts_by_id = {a["id"]: a for a in accounts}
    out: list[dict[str, Any]] = []

    for txn in raw_transactions:
        acc_id = txn.get("_account", "")
        acc = accounts_by_id.get(acc_id, {})
        txn_date = _parse_iso_date(txn.get("date", ""))
        merchant_obj = txn.get("merchant") or {}
        category_obj = txn.get("category") or {}

        amount = round(float(txn.get("amount", 0.0) or 0.0), 2)
        out.append({
            "id": txn.get("_id", ""),
            "date": txn_date.isoformat() if txn_date else "",
            "calendar_month": to_calendar_month(txn_date) if txn_date else "",
            "pay_cycle": to_pay_cycle(txn_date) if txn_date else "",
            "owner": acc.get("owner", _default_owner()),
            "account_id": acc_id,
            "account": acc.get("display_name", ""),
            "description": txn.get("description", "") or "",
            "merchant": (
                merchant_obj.get("name", "") if isinstance(merchant_obj, dict) else ""
            ) or "",
            "amount": amount,
            "akahu_category": _category_name(category_obj),
            "fetched_at": fetched_at,
            # Transfer classification (schema v2) — defaults; overwritten by
            # transfers.classify() after this function returns.
            "transfer_role": "income" if amount > 0 else "spend",
            "transfer_kind": None,
            "counter_account_id": None,
            "transfer_pair_id": None,
            "transfer_confidence": "default",
        })

    # Stable ordering for clean diffs: oldest first, then by id.
    out.sort(key=lambda t: (t["date"], t["id"]))
    return out


def group_transactions_by_month(
    transactions: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Bucket transactions into {YYYY-MM: [...]} by calendar_month."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for t in transactions:
        m = t.get("calendar_month") or "unknown"
        buckets.setdefault(m, []).append(t)
    return buckets


# ---------------------------------------------------------------------------
# Balances (Phase 2 placeholder — kept here for symmetry)
# ---------------------------------------------------------------------------


def balance_snapshot(
    accounts: list[dict[str, Any]],
    *,
    snapshot_date: date | None = None,
) -> list[dict[str, Any]]:
    snapshot_date = snapshot_date or date.today()
    return [
        {
            "date": snapshot_date.isoformat(),
            "calendar_month": to_calendar_month(snapshot_date),
            "pay_cycle": to_pay_cycle(snapshot_date),
            "owner": a["owner"],
            "account_id": a["id"],
            "account": a["display_name"],
            "balance": a["balance"],
            "currency": a.get("currency", "NZD"),
            "source": "akahu",
        }
        for a in accounts
    ]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _category_name(category: Any) -> str:
    if not category:
        return ""
    if isinstance(category, str):
        return category
    if isinstance(category, dict):
        if "name" in category:
            return str(category["name"])
        groups = category.get("groups") or {}
        pf = groups.get("personal_finance") or {}
        return str(pf.get("name", ""))
    return ""


def _parse_iso_date(value: str) -> date | None:
    if not value:
        return None
    try:
        cleaned = value.replace("Z", "+00:00")
        return datetime.fromisoformat(cleaned).date()
    except ValueError:
        return None
