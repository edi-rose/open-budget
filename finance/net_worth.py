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

    .. deprecated::
        Phase 3.2 — ``contributions_map.json`` is no longer used.  Contribution
        totals are now derived from ``savings.bucket_inflows`` (bucket membership
        is the authoritative savings signal).  This function is kept only for
        backward compatibility with external callers; it will be removed in a
        future cleanup pass.

    Each entry: {"account": str, "pattern": str}
    """
    import warnings
    warnings.warn(
        "load_contributions_map is deprecated and will be removed. "
        "Use savings.bucket_inflows instead.",
        DeprecationWarning,
        stacklevel=2,
    )
    raw = read_json(path)
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise RuntimeError(f"{path} must be a JSON array")
    return [r for r in raw if isinstance(r, dict) and "account" in r and "pattern" in r]


def load_manual_contributions(path: Path = MANUAL_CONTRIBUTIONS_FILE) -> list[dict[str, Any]]:
    """Return per-cycle contribution ledger entries (skips _comment entries).

    Supports both schema versions:
    - v1 (legacy): a JSON array where each element has flat account-name keys.
    - v2 (current): a JSON object with ``"_schema": 2`` and an ``"entries"``
      list.  Each entry has ``cycle``, ``owner``, and a ``"buckets"`` sub-dict.

    Returns the list of entries in whichever format is found; callers that
    consume v1 keys continue to work because v1 entries don't have a
    ``"buckets"`` key (they're skipped by the savings module which checks for
    that key).  New callers should branch on ``"buckets" in entry``.
    """
    raw = read_json(path)
    if raw is None:
        return []

    # v2: dict with "_schema" key and "entries" list
    if isinstance(raw, dict):
        if raw.get("_schema") == 2:
            entries = raw.get("entries", [])
            return [e for e in entries if isinstance(e, dict) and "cycle_start" in e]
        raise RuntimeError(
            f"{path} is a JSON object but not schema v2. "
            "Run scripts/migrate_contributions_v2.py to migrate."
        )

    # v1: plain array
    if isinstance(raw, list):
        return [r for r in raw if isinstance(r, dict) and "cycle_start" in r]

    raise RuntimeError(f"{path}: unexpected JSON shape (expected list or object)")


def ledger_total_for(account: str, entries: list[dict[str, Any]]) -> float:
    """Sum all non-null contribution amounts for *account* across all ledger cycles.

    .. deprecated::
        Phase 3.2 — ``manual_contributions.json`` now uses schema v2 with
        bucket-keyed entries.  Per-account totals should be computed via
        ``savings.bucket_inflows`` instead.  This function is kept only for
        backward compatibility and will be removed in a future cleanup pass.
    """
    import warnings
    warnings.warn(
        "ledger_total_for is deprecated and will be removed. "
        "Use savings.bucket_inflows instead.",
        DeprecationWarning,
        stacklevel=2,
    )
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

    .. deprecated::
        Phase 3.2 — ``finance/cli/investments.py`` now derives contribution
        totals from ``savings.bucket_inflows`` (bucket membership is the
        authoritative savings signal).  This function is no longer called by
        any production code.  It is kept only for backward compatibility with
        external callers and will be removed in a future cleanup pass.

    Schema v2 path (preferred): reads transfer_role == "internal" and
    transfer_kind == "investment_contrib" / "investment_withdraw" plus
    counter_account_id to find contributions without regex matching.

    Legacy path (fallback): when a transaction has no transfer_role field
    (pre-v2 data), falls back to regex matching via contrib_map patterns.
    A deprecation warning is emitted once per session when the legacy path
    is used.

    If `anchors` is provided ({account_name: {"date": str, "balance": float}}),
    only transactions strictly after the anchor date are counted.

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
    import warnings
    warnings.warn(
        "contributions_by_account is deprecated and will be removed. "
        "Use savings.bucket_inflows instead.",
        DeprecationWarning,
        stacklevel=2,
    )
    import re

    result: dict[str, dict[str, Any]] = {}
    _legacy_warned: set[str] = set()

    for entry in contrib_map:
        account = entry["account"]

        anchor = (anchors or {}).get(account)
        anchor_date = anchor["date"] if anchor else None
        anchor_balance = anchor["balance"] if anchor else None

        contributed = 0.0
        withdrawn = 0.0
        count = 0
        dates: list[str] = []

        # Try to compile regex for legacy fallback
        legacy_pat: re.Pattern[str] | None = None
        try:
            legacy_pat = re.compile(entry["pattern"], re.IGNORECASE)
        except re.error:
            logger.warning("Invalid pattern in contributions_map for %r: %r", account, entry["pattern"])

        for t in txns:
            txn_date = (t.get("date") or "")[:10]
            if anchor_date and txn_date <= anchor_date:
                continue

            matched = False

            # --- Schema v2 path ---
            if t.get("transfer_role") is not None:
                role = t.get("transfer_role")
                kind = t.get("transfer_kind")
                counter = t.get("counter_account_id") or ""
                if role == "internal" and kind in ("investment_contrib", "investment_withdraw"):
                    # Match if counter_account_id contains the account name
                    # (or the account name contains the counter_account_id)
                    if (counter and account and (
                        account.lower() in counter.lower()
                        or counter.lower() in account.lower()
                    )):
                        matched = True

            # --- Legacy fallback path ---
            else:
                if legacy_pat is not None:
                    desc = t.get("description") or ""
                    merchant = t.get("merchant") or ""
                    if legacy_pat.search(desc) or legacy_pat.search(merchant):
                        matched = True
                        if account not in _legacy_warned:
                            logger.warning(
                                "contributions_by_account: using legacy regex fallback for %r "
                                "(transaction has no transfer_role — re-run `finance categorize` "
                                "to upgrade to schema v2)",
                                account,
                            )
                            _legacy_warned.add(account)

            if not matched:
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
    debts: list[Any] | None = None,
) -> list[dict[str, Any]]:
    """Combine Akahu account balances with manually-entered values into a snapshot.

    Args:
        akahu_accounts:  Normalised accounts from data/raw/accounts.json.
        manual_values:   {name: balance} entered by the user this session.
        manual_accounts: Account definitions from config/manual_balances.json.
        snapshot_date:   Date to stamp on the snapshot (defaults to today).
        debts:           Optional list of Debt objects from config/debts.json.
                         Debts without an ``akahu_account_id`` are emitted as
                         synthetic liability rows so they appear in net-worth
                         totals.  Debts *with* an ``akahu_account_id`` are
                         already captured from Akahu, so we skip them here.
                         Passing None (the default) preserves existing
                         behaviour — no debts.json rows are added.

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

    # Synthetic liability rows from debts.json (only for debts without an
    # Akahu account ID — those are already captured above from the live feed).
    if debts:
        for debt in debts:
            if debt.akahu_account_id:
                continue  # live balance already appears in akahu_accounts
            rows.append({
                "date":    today,
                "name":    debt.name,
                "type":    "liability",
                "owner":   debt.owner,
                "balance": round(abs(debt.balance), 2),
                "source":  "debts",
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


def investment_return_summary(
    current_balance: float,
    stats: dict[str, Any] | None,
    ledger_total: float,
    anchor_bal: float | None,
    anchor_date: str | None,
) -> dict[str, Any] | None:
    """Compute gain/loss for a single investment account — pure, no rendering.

    Selects the best available basis in order of preference:

    1. **Ledger beats snapshot** — if a ledger total exists *and* the snapshot
       anchor balance looks like it predates significant contributions
       (anchor_bal ≤ 1.5 × ledger_total), treat the ledger total as the full
       cost basis.
    2. **Snapshot + post-anchor ledger** — if there's an anchor snapshot *and*
       post-anchor transactions, combine them.
    3. **Transaction history only** — no anchor but transaction stats exist.
    4. Returns ``None`` when there is insufficient data to compute a return.

    Return dict keys::

        method          "ledger" | "snapshot_ledger" | "history"
        title           human-readable table title string
        basis           float  cost basis used
        current         float  current_balance (passed through)
        gain            float  current - basis
        gain_pct        float  100 * gain / basis  (0.0 if basis == 0)
        rows            list[tuple[str, float | str]]  (label, raw-value) pairs
                        where raw-value is a float for money amounts or a str
                        for meta info like a date-range note
    """
    if anchor_bal is not None:
        if ledger_total > 0 and anchor_bal <= ledger_total * 1.5:
            # Branch 1: full ledger basis
            basis = ledger_total
            gain = round(current_balance - basis, 2)
            gain_pct = round(100 * gain / basis, 1) if basis else 0.0
            return {
                "method": "ledger",
                "title": "Contributions (from ledger)",
                "basis": basis,
                "current": current_balance,
                "gain": gain,
                "gain_pct": gain_pct,
                "rows": [
                    ("Total contributed (ledger)", ledger_total),
                    ("Current value", current_balance),
                    ("Gain / loss", gain),
                ],
            }
        else:
            # Branch 2: snapshot anchor + post-anchor ledger contributions
            post_snap_ledger = (stats["net_since"] if (ledger_total > 0 and stats) else 0.0)
            basis = anchor_bal + (post_snap_ledger if stats else 0.0)
            gain = round(current_balance - basis, 2)
            gain_pct = round(100 * gain / basis, 1) if basis else 0.0
            rows: list[tuple[str, float | str]] = [
                ("Value at anchor", anchor_bal),
                ("Contributed since", stats["contributed"] if stats else 0.0),
                ("Withdrawn since", stats["withdrawn"] if stats else 0.0),
                ("Current value", current_balance),
                (f"Return since {anchor_date}", gain),
            ]
            if stats and stats["txn_count"]:
                date_range = f"{stats['first_date']} → {stats['last_date']}"
                rows.append(("Transactions", f"{stats['txn_count']}  ({date_range})"))
            return {
                "method": "snapshot_ledger",
                "title": f"Contributions (since {anchor_date})",
                "basis": basis,
                "current": current_balance,
                "gain": gain,
                "gain_pct": gain_pct,
                "rows": rows,
            }

    if ledger_total > 0:
        # Branch 1 (no snapshot): full ledger basis
        basis = ledger_total
        gain = round(current_balance - basis, 2)
        gain_pct = round(100 * gain / basis, 1) if basis else 0.0
        return {
            "method": "ledger",
            "title": "Contributions (from ledger)",
            "basis": basis,
            "current": current_balance,
            "gain": gain,
            "gain_pct": gain_pct,
            "rows": [
                ("Total contributed (ledger)", ledger_total),
                ("Current value", current_balance),
                ("Gain / loss", gain),
            ],
        }

    if stats and stats.get("txn_count", 0) > 0:
        # Branch 3: transaction history only
        net = stats["net_since"]
        gain = round(current_balance - net, 2)
        gain_pct = round(100 * gain / net, 1) if net else 0.0
        date_range = f"{stats['first_date']} → {stats['last_date']}"
        return {
            "method": "history",
            "title": "Contributions (from bank history)",
            "basis": net,
            "current": current_balance,
            "gain": gain,
            "gain_pct": gain_pct,
            "rows": [
                ("Contributed in", stats["contributed"]),
                ("Withdrawn out", stats["withdrawn"]),
                ("Net deposited", net),
                ("Current value", current_balance),
                ("Gain / loss", gain),
                ("Transactions", f"{stats['txn_count']}  ({date_range})"),
            ],
        }

    return None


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
