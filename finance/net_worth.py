"""Net worth calculations.

A net-worth snapshot is a list of balance rows taken on a single date:

    [
        {
            "date":   "2026-05-09",
            "name":   "Co-operative Bank",
            "type":   "cash",          # cash | investments | kiwisaver | property | liability
            "owner":  "edi",
            "balance": 629.93,
            "source": "akahu"          # akahu | manual
        },
        ...
    ]

Snapshots are saved to data/raw/balances/YYYY-MM-DD.json (one file per date)
by store.save_balance_snapshot().  load_all_balance_snapshots() reads them all
back for trend analysis.

The `type` field drives the net-worth breakdown:
    - assets  = cash + investments + kiwisaver + property (balance > 0)
    - liabilities = liability type (balance treated as positive debt amount)
    - net_worth = total_assets - total_liabilities
"""

from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path
from typing import Any

from .config import CONFIG_DIR, CONTRIBUTIONS_MAP_FILE, MANUAL_CONTRIBUTIONS_FILE, read_json

logger = logging.getLogger(__name__)

MANUAL_BALANCES_FILE = CONFIG_DIR / "manual_balances.json"

ASSET_TYPES = {"cash", "investments", "kiwisaver", "property"}
LIABILITY_TYPES = {"liability"}

# Map Akahu account type hints to our taxonomy
_AKAHU_TYPE_MAP: dict[str, str] = {
    "CHECKING": "cash",
    "SAVINGS": "cash",
    "CREDITCARD": "liability",
    "LOAN": "liability",
    "KIWISAVER": "kiwisaver",
    "INVESTMENT": "investments",
    "FOREIGN": "cash",
    "TERMDEPOSIT": "cash",
}


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------


def load_manual_accounts(path: Path = MANUAL_BALANCES_FILE) -> list[dict[str, Any]]:
    """Return manually-tracked account definitions (skips _comment entries)."""
    raw = read_json(path)
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise RuntimeError(f"{path} must be a JSON array")
    return [r for r in raw if isinstance(r, dict) and "name" in r]


def update_manual_last_value(name: str, value: float,
                              path: Path = MANUAL_BALANCES_FILE) -> None:
    """Persist the last-known value for a manual account back to config."""
    raw = read_json(path)
    if not isinstance(raw, list):
        return
    for entry in raw:
        if isinstance(entry, dict) and entry.get("name") == name:
            entry["last_value"] = round(value, 2)
            break
    path.write_text(json.dumps(raw, indent=2))


# ---------------------------------------------------------------------------
# Contribution tracking
# ---------------------------------------------------------------------------


def load_contributions_map(path: Path = CONTRIBUTIONS_MAP_FILE) -> list[dict[str, Any]]:
    """Return contribution map entries (skips _comment entries).

    Each entry: {"account": str, "pattern": str}
    """
    raw = read_json(path)
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise RuntimeError(f"{path} must be a JSON array")
    return [r for r in raw if isinstance(r, dict) and "account" in r and "pattern" in r]


def load_manual_contributions(path: Path = MANUAL_CONTRIBUTIONS_FILE) -> list[dict[str, Any]]:
    """Return per-cycle contribution ledger entries (skips _comment entries).

    Each entry has at least "cycle_start" and "cycle_end" plus per-account amounts.
    """
    raw = read_json(path)
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise RuntimeError(f"{path} must be a JSON array")
    return [r for r in raw if isinstance(r, dict) and "cycle_start" in r]


def ledger_total_for(account: str, entries: list[dict[str, Any]]) -> float:
    """Sum all non-null contribution amounts for *account* across all ledger cycles."""
    total = 0.0
    for entry in entries:
        val = entry.get(account)
        if val is not None:
            try:
                total += float(val)
            except (TypeError, ValueError):
                pass
    return round(total, 2)


def first_snapshot_by_account(all_rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Return the earliest balance snapshot row for each account name.

    Returns {name: {"date": str, "balance": float}}.
    """
    by_name: dict[str, dict[str, Any]] = {}
    for row in all_rows:
        name = row.get("name", "")
        d = row.get("date", "")
        if not name or not d:
            continue
        if name not in by_name or d < by_name[name]["date"]:
            by_name[name] = {"date": d, "balance": float(row.get("balance", 0.0))}
    return by_name


def find_snapshot_anchor(
    account_names: list[str],
    first_snapshots: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Find the earliest-dated snapshot that matches any of the candidate names.

    Collects all matches (exact, then substring) and returns the one with the
    smallest date — so "Sharesies" (March) beats "Sharesies — Edi's Investments"
    (May) even though the latter is an exact match.
    """
    matches: list[dict[str, Any]] = []

    # Exact matches
    for name in account_names:
        if name in first_snapshots:
            matches.append(first_snapshots[name])

    # Substring: snapshot name contained in any candidate name
    for snap_name, snap in first_snapshots.items():
        if not snap_name:
            continue
        for name in account_names:
            if snap_name.lower() in name.lower() and snap not in matches:
                matches.append(snap)

    return min(matches, key=lambda s: s["date"]) if matches else None


def contributions_by_account(
    txns: list[dict[str, Any]],
    contrib_map: list[dict[str, Any]],
    anchors: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Scan transactions and compute contribution stats per investment account.

    If `anchors` is provided ({account_name: {"date": str, "balance": float}}),
    only transactions strictly after the anchor date are counted. The result
    includes anchor fields so the caller can compute return-since-anchor.

    Returns a dict keyed by account name:
        {
            "contributed":    float,   # total sent in after anchor (positive)
            "withdrawn":      float,   # total returned to bank after anchor
            "net_since":      float,   # contributed - withdrawn after anchor
            "anchor_date":    str | None,
            "anchor_balance": float | None,
            "txn_count":      int,     # transactions matched (after anchor)
            "first_date":     str,
            "last_date":      str,
        }
    """
    import re

    result: dict[str, dict[str, Any]] = {}

    for entry in contrib_map:
        account = entry["account"]
        try:
            pat = re.compile(entry["pattern"], re.IGNORECASE)
        except re.error:
            logger.warning("Invalid pattern in contributions_map for %r: %r", account, entry["pattern"])
            continue

        anchor = (anchors or {}).get(account)
        anchor_date = anchor["date"] if anchor else None
        anchor_balance = anchor["balance"] if anchor else None

        contributed = 0.0
        withdrawn = 0.0
        count = 0
        dates: list[str] = []

        for t in txns:
            desc = t.get("description") or ""
            merchant = t.get("merchant") or ""
            if not pat.search(desc) and not pat.search(merchant):
                continue
            txn_date = (t.get("date") or "")[:10]
            # Skip transactions on or before the anchor date
            if anchor_date and txn_date <= anchor_date:
                continue
            amt = float(t.get("amount", 0.0))
            count += 1
            if txn_date:
                dates.append(txn_date)
            if amt < 0:
                contributed += -amt   # store as positive
            else:
                withdrawn += amt

        result[account] = {
            "contributed":    round(contributed, 2),
            "withdrawn":      round(withdrawn, 2),
            "net_since":      round(contributed - withdrawn, 2),
            "anchor_date":    anchor_date,
            "anchor_balance": anchor_balance,
            "txn_count":      count,
            "first_date":     min(dates) if dates else "",
            "last_date":      max(dates) if dates else "",
        }

    return result


# ---------------------------------------------------------------------------
# Snapshot building
# ---------------------------------------------------------------------------


def _account_type_from_akahu(account: dict[str, Any]) -> str:
    """Guess asset type from an Akahu account record."""
    raw_type = (account.get("type") or "").upper()
    name = (account.get("display_name") or account.get("name") or "").lower()
    # Name-based overrides first (more reliable for NZ providers)
    if "kiwisaver" in name or "simplicity" in name:
        return "kiwisaver"
    if "sharesies" in name or "invest" in name or "hatch" in name:
        return "investments"
    return _AKAHU_TYPE_MAP.get(raw_type, "cash")


def build_snapshot(
    akahu_accounts: list[dict[str, Any]],
    manual_values: dict[str, float],
    manual_accounts: list[dict[str, Any]],
    snapshot_date: date | None = None,
) -> list[dict[str, Any]]:
    """Combine Akahu account balances with manually-entered values into a snapshot.

    Args:
        akahu_accounts:  Normalised accounts from data/raw/accounts.json.
        manual_values:   {name: balance} entered by the user this session.
        manual_accounts: Account definitions from config/manual_balances.json.
        snapshot_date:   Date to stamp on the snapshot (defaults to today).

    Returns a list of balance rows ready for store.save_balance_snapshot().
    """
    today = (snapshot_date or date.today()).isoformat()
    rows: list[dict[str, Any]] = []

    for acc in akahu_accounts:
        rows.append({
            "date":    today,
            "name":    acc.get("display_name") or acc.get("id"),
            "type":    _account_type_from_akahu(acc),
            "owner":   acc.get("owner", ""),
            "balance": round(float(acc.get("balance", 0.0)), 2),
            "source":  "akahu",
        })

    for acc in manual_accounts:
        name = acc["name"]
        if name not in manual_values:
            continue
        rows.append({
            "date":    today,
            "name":    name,
            "type":    acc.get("type", "investments"),
            "owner":   acc.get("owner", ""),
            "balance": round(float(manual_values[name]), 2),
            "source":  "manual",
        })

    return rows


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


def net_worth_totals(snapshot: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute net worth headline figures from a snapshot.

    Returns:
        {
            "total_assets":      float,
            "total_liabilities": float,
            "net_worth":         float,
            "by_type":           {"cash": float, "investments": float, ...},
            "date":              "YYYY-MM-DD",
        }
    """
    by_type: dict[str, float] = {}
    total_assets = 0.0
    total_liabilities = 0.0
    snapshot_date = ""

    for row in snapshot:
        t = row.get("type", "cash")
        b = float(row.get("balance", 0.0))
        by_type[t] = round(by_type.get(t, 0.0) + b, 2)
        if t in LIABILITY_TYPES:
            total_liabilities += abs(b)
        else:
            total_assets += b
        if row.get("date") and row["date"] > snapshot_date:
            snapshot_date = row["date"]

    return {
        "date":              snapshot_date,
        "total_assets":      round(total_assets, 2),
        "total_liabilities": round(total_liabilities, 2),
        "net_worth":         round(total_assets - total_liabilities, 2),
        "by_type":           {k: round(v, 2) for k, v in sorted(by_type.items())},
    }


# ---------------------------------------------------------------------------
# Trend series
# ---------------------------------------------------------------------------


def load_snapshot_series(all_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse all balance rows into one summary row per snapshot date.

    Input is the output of store.load_all_balance_snapshots() — a flat list
    of individual account balance rows from multiple dates.

    Returns a list of net_worth_totals dicts, sorted by date ascending.
    """
    # Group by date
    by_date: dict[str, list[dict[str, Any]]] = {}
    for row in all_rows:
        d = row.get("date", "")
        if d:
            by_date.setdefault(d, []).append(row)

    series = [net_worth_totals(rows) for rows in by_date.values()]
    series.sort(key=lambda s: s["date"])
    return series
