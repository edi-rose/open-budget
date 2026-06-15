"""Savings tracking — bucket-based inflow measurement and reconciliation.

This module is the single source of truth for "how much has gone into each
savings / investment bucket this cycle?" — replacing the patchwork of
contributions_map.json + goals.py + manual_contributions.json ad hoc logic.

Three-tier data model
---------------------
Every savings figure for a bucket × owner × cycle comes from one of three
sources (highest confidence listed first):

    Tier 1  Paired transactions  — both legs visible in Akahu data.
            `counter_account_id` resolves to an account whose `bucket` field
            matches a known bucket.  These are the most accurate.

    Tier 2  Single-leg rule matches  — only the outflow leg is visible (the
            destination is a manual account like Squirrel or Whai Rawa).
            `counter_account_id` is the display-name string from
            `transfer_rules.json`.  `build_account_to_bucket` resolves this
            to a bucket via a name → bucket_id map.

    Tier 3  Manual ledger entries  — from `config/manual_contributions.json`.
            Used when neither leg is connected to Akahu (e.g. employer
            KiwiSaver contributions, Simplicity contributions routed via
            payroll).  Only counted when Tier 1+2 produce zero inflow for
            that bucket × owner × cycle — no double-counting.

Classification rule (locked)
-----------------------------
A transaction is a savings inflow into bucket B when ALL of:
    - transfer_role == "internal"
    - counter_account_id is set (non-null, non-empty)
    - build_account_to_bucket resolves counter_account_id → B
    - amount < 0  (outflow from the spending account into savings;
                   the paired inflow leg is NOT counted again)

``transfer_kind`` is not used for classification here; it is used only
for downstream display.

Public API
----------
    build_account_to_bucket(buckets, account_map, manual_accounts)
        → dict[str, str]   # counter_account_id / display-name → bucket_id

    destination_bucket(txn, account_to_bucket)
        → str | None       # bucket_id or None

    bucket_inflows(txns, ledger, bucket, account_to_bucket, *, ...)
        → dict             # inflow totals + breakdown

    cycle_savings_breakdown(txns, ledger, buckets, account_to_bucket, cycle, *, owner)
        → dict             # per-bucket breakdown for one cycle

    savings_trend(txns, ledger, buckets, account_to_bucket, *, months, owner)
        → dict             # per-bucket × per-cycle matrix

    reconcile_with_snapshots(txns, ledger, bucket, snapshots, *, from_date, to_date)
        → dict             # snapshot delta vs tracked inflows + gap

    bucket_progress(bucket, snapshots)
        → dict             # target/deadline progress for a goal bucket
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date
from typing import Any

from .buckets import Bucket

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Account → bucket mapping
# ---------------------------------------------------------------------------


def build_account_to_bucket(
    buckets: list[Bucket],
    account_map: dict[str, dict[str, Any]],
    manual_accounts: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    """Return a unified lookup: any identifier → bucket_id.

    The returned dict maps:
    - Akahu account ids       (e.g. "acc_cmorxc2vp000302le2sgefuz7")
    - Account display_names   (e.g. "Edi's Sharesies")
    - Manual account names    (e.g. "Squirrel", "Whai Rawa")
    - Lower-cased versions of all of the above

    Both the raw form and the lower-cased form are inserted so callers can
    do a case-insensitive lookup without extra normalisation.

    When an account appears in multiple buckets, the bucket whose ``accounts``
    list comes first in the config wins.
    """
    result: dict[str, str] = {}

    # Build name → bucket_id from bucket account lists (lower-cased)
    name_to_bucket: dict[str, str] = {}
    for bucket in buckets:
        for acc_name in bucket.accounts:
            key = acc_name.lower()
            if key not in name_to_bucket:
                name_to_bucket[key] = bucket.id

    # Resolve Akahu account_ids via their display_name
    for acc_id, info in account_map.items():
        display = (info.get("display_name") or "").lower()
        bucket_id = info.get("bucket") or name_to_bucket.get(display)
        if bucket_id:
            result[acc_id] = bucket_id
            result[acc_id.lower()] = bucket_id
            if display:
                result[display] = bucket_id

    # Resolve manual account names
    if manual_accounts:
        for m in manual_accounts:
            name = m.get("name", "")
            if not name:
                continue
            bucket_id = m.get("bucket") or name_to_bucket.get(name.lower())
            if bucket_id:
                result[name] = bucket_id
                result[name.lower()] = bucket_id
                result[f"manual:{name}"] = bucket_id

    # Add display_names from account_map directly (handles free-form counter_account strings)
    for acc_id, info in account_map.items():
        display = info.get("display_name", "")
        if display and display not in result:
            lower = display.lower()
            bucket_id = name_to_bucket.get(lower)
            if bucket_id:
                result[display] = bucket_id
                result[lower] = bucket_id

    return result


# ---------------------------------------------------------------------------
# Transaction classification
# ---------------------------------------------------------------------------


def destination_bucket(
    txn: dict[str, Any],
    account_to_bucket: dict[str, str],
) -> str | None:
    """Return the bucket_id this transaction contributes to, or None.

    A transaction is a savings outflow (contribution) when:
    - transfer_role == "internal"
    - counter_account_id is set
    - the counter_account_id resolves to a known bucket
    - amount < 0  (money leaving the spending account into savings)

    Only the *outflow* leg is counted.  The paired inflow leg (positive
    amount on the savings account) has a different account_id and is
    not counted again.
    """
    if txn.get("transfer_role") != "internal":
        return None
    counter = txn.get("counter_account_id") or ""
    if not counter:
        return None
    amount = float(txn.get("amount", 0.0))
    if amount >= 0:
        # This is the inflow leg (money arriving into the savings account).
        # We count only the outflow leg to avoid double-counting paired pairs.
        return None

    # Try exact match first, then lower-cased
    bucket_id = account_to_bucket.get(counter) or account_to_bucket.get(counter.lower())
    return bucket_id


# ---------------------------------------------------------------------------
# Ledger helpers
# ---------------------------------------------------------------------------


def _ledger_total_for_bucket_owner_cycle(
    ledger: list[dict[str, Any]],
    bucket_id: str,
    owner: str,
    cycle: str,
) -> float:
    """Sum manual ledger entries for a specific bucket × owner × cycle.

    Supports both schema v2 ledger entries::

        {
            "cycle_start": "2026-04-20",
            "cycle_end":   "2026-05-19",
            "owner":       "edi",
            "buckets":     {"emergency_fund": 2000.0, "long_term_invest": 250.0}
        }

    and schema v1 (account-name-keyed, owner implicit from context —
    not supported here; callers using v1 must map themselves).
    """
    total = 0.0
    for entry in ledger:
        if entry.get("owner") != owner:
            continue
        # Match cycle by cycle_start/cycle_end span (inclusive on both ends)
        cycle_start = entry.get("cycle_start", "")
        cycle_end = entry.get("cycle_end", "")
        # The cycle label YYYY-MM represents the pay-cycle ending in that month.
        # We match if the entry's cycle label (derived from its start/end) equals cycle.
        entry_cycle = entry.get("cycle")
        if entry_cycle and entry_cycle != cycle:
            continue
        if not entry_cycle:
            # Derive cycle from cycle_start/cycle_end
            # The cycle is labelled by cycle_end's month (or cycle_start's next month)
            if cycle_end:
                entry_cycle_derived = cycle_end[:7]
            elif cycle_start:
                entry_cycle_derived = cycle_start[:7]
            else:
                continue
            if entry_cycle_derived != cycle:
                continue

        buckets_map = entry.get("buckets", {})
        val = buckets_map.get(bucket_id)
        if val is not None:
            try:
                total += float(val)
            except (TypeError, ValueError):
                pass

    return round(total, 2)


# ---------------------------------------------------------------------------
# Core: bucket_inflows
# ---------------------------------------------------------------------------


def bucket_inflows(
    txns: list[dict[str, Any]],
    ledger: list[dict[str, Any]],
    bucket: Bucket,
    account_to_bucket: dict[str, str],
    *,
    cycle: str | None = None,
    from_: str | None = None,
    to: str | None = None,
    owner: str | None = None,
) -> dict[str, Any]:
    """Compute savings inflows into *bucket* over the given period.

    Period selection (mutually exclusive):
        ``cycle`` — pay-cycle label (YYYY-MM).
        ``from_`` / ``to`` — ISO date range (inclusive).
        Neither — all history.

    Owner filtering:
        ``owner`` — count only transactions from this owner's accounts.
        None      — count all owners (returns combined total).

    Returns::

        {
            "total":        float,   # sum of all inflows (Tier 1 + 2 + 3)
            "txn_total":    float,   # Tier 1 + 2 only (from transactions)
            "ledger_total": float,   # Tier 3 (manual ledger, only when txn==0)
            "count":        int,     # number of matching transactions
            "by_owner":     {owner: float},   # breakdown by owner
            "by_cycle":     {cycle: float},   # breakdown by cycle (if no cycle filter)
            "txns":         list[dict],       # matching transaction ids + amounts
        }
    """
    # ── Filter transactions ──────────────────────────────────────────────────
    subset = list(txns)
    if cycle:
        subset = [t for t in subset if t.get("pay_cycle") == cycle]
    if from_:
        subset = [t for t in subset if (t.get("date") or "") >= from_]
    if to:
        subset = [t for t in subset if (t.get("date") or "") <= to]
    if owner:
        subset = [t for t in subset if t.get("owner") == owner]

    # ── Collect Tier 1+2 inflows ─────────────────────────────────────────────
    matching: list[dict[str, Any]] = []
    by_owner_txn: dict[str, float] = defaultdict(float)
    by_cycle_txn: dict[str, float] = defaultdict(float)

    for t in subset:
        bkt = destination_bucket(t, account_to_bucket)
        if bkt != bucket.id:
            continue
        amt = abs(float(t.get("amount", 0.0)))   # store as positive contribution
        txn_owner = t.get("owner", "")
        txn_cycle = t.get("pay_cycle", "")
        matching.append({"id": t.get("id"), "date": t.get("date"), "amount": amt,
                         "owner": txn_owner, "cycle": txn_cycle})
        by_owner_txn[txn_owner] += amt
        if txn_cycle:
            by_cycle_txn[txn_cycle] += amt

    txn_total = round(sum(m["amount"] for m in matching), 2)

    # ── Tier 3 ledger ────────────────────────────────────────────────────────
    # Only add ledger when no transaction data exists for this bucket × owner × cycle.
    # Prevents double-counting when both the Akahu feed and the ledger record the same contribution.
    ledger_total = 0.0
    ledger_by_owner: dict[str, float] = {}
    if ledger:
        owners_to_check: list[str] = (
            [owner] if owner
            else [str(o) for e in ledger if (o := e.get("owner"))]
        )
        for o in owners_to_check:
            # Check if we have txn data for this owner × bucket (for the requested cycle)
            if cycle:
                txn_for_owner_cycle = by_owner_txn.get(o, 0.0)
                if txn_for_owner_cycle == 0.0:
                    ledger_amt = _ledger_total_for_bucket_owner_cycle(ledger, bucket.id, o, cycle)
                    if ledger_amt:
                        ledger_by_owner[o] = ledger_amt
                        ledger_total += ledger_amt
            # No ledger summation when not filtering by cycle (avoid mixing periods)

    # Merge ledger into by_owner
    by_owner: dict[str, float] = dict(by_owner_txn)
    for o, amt in ledger_by_owner.items():
        by_owner[o] = round(by_owner.get(o, 0.0) + amt, 2)

    total = round(txn_total + ledger_total, 2)

    return {
        "total":        total,
        "txn_total":    txn_total,
        "ledger_total": round(ledger_total, 2),
        "count":        len(matching),
        "by_owner":     {k: round(v, 2) for k, v in by_owner.items()},
        "by_cycle":     {k: round(v, 2) for k, v in by_cycle_txn.items()},
        "txns":         matching,
    }


# ---------------------------------------------------------------------------
# cycle_savings_breakdown
# ---------------------------------------------------------------------------


def cycle_savings_breakdown(
    txns: list[dict[str, Any]],
    ledger: list[dict[str, Any]],
    buckets: list[Bucket],
    account_to_bucket: dict[str, str],
    cycle: str,
    *,
    owner: str | None = None,
) -> dict[str, Any]:
    """Return per-bucket inflow breakdown for a single pay cycle.

    Returns::

        {
            "cycle":    "YYYY-MM",
            "owner":    owner | None,
            "buckets":  {
                bucket_id: {
                    "name":   str,
                    "total":  float,
                    "ledger": float,
                    "count":  int,
                    "by_owner": {owner: float},
                }
            },
            "grand_total": float,
        }
    """
    result: dict[str, Any] = {}
    grand = 0.0
    for bucket in buckets:
        inflows = bucket_inflows(
            txns, ledger, bucket, account_to_bucket,
            cycle=cycle, owner=owner,
        )
        result[bucket.id] = {
            "name":     bucket.name,
            "total":    inflows["total"],
            "ledger":   inflows["ledger_total"],
            "count":    inflows["count"],
            "by_owner": inflows["by_owner"],
        }
        grand += inflows["total"]

    return {
        "cycle":       cycle,
        "owner":       owner,
        "buckets":     result,
        "grand_total": round(grand, 2),
    }


# ---------------------------------------------------------------------------
# savings_trend
# ---------------------------------------------------------------------------


def savings_trend(
    txns: list[dict[str, Any]],
    ledger: list[dict[str, Any]],
    buckets: list[Bucket],
    account_to_bucket: dict[str, str],
    *,
    months: int = 6,
    owner: str | None = None,
) -> dict[str, Any]:
    """Return a per-bucket × per-cycle inflow matrix for the last N cycles.

    Cycles are determined from the transactions present in ``txns``.

    Returns::

        {
            "cycles":   ["YYYY-MM", ...],   # ascending
            "owner":    owner | None,
            "rows": [
                {
                    "bucket_id":   str,
                    "bucket_name": str,
                    YYYY-MM:       float,   # one key per cycle
                    "total":       float,   # sum across all cycles
                }
            ]
        }
    """
    # Determine the most recent N cycles from transaction data
    subset = txns if owner is None else [t for t in txns if t.get("owner") == owner]
    all_cycles = sorted({t.get("pay_cycle", "") for t in subset if t.get("pay_cycle")})
    selected = all_cycles[-months:] if months > 0 else all_cycles

    rows = []
    for bucket in buckets:
        row: dict[str, Any] = {"bucket_id": bucket.id, "bucket_name": bucket.name}
        row_total = 0.0
        for cycle in selected:
            inflows = bucket_inflows(
                txns, ledger, bucket, account_to_bucket,
                cycle=cycle, owner=owner,
            )
            row[cycle] = inflows["total"]
            row_total += inflows["total"]
        row["total"] = round(row_total, 2)
        rows.append(row)

    return {
        "cycles": selected,
        "owner":  owner,
        "rows":   rows,
    }


# ---------------------------------------------------------------------------
# reconcile_with_snapshots
# ---------------------------------------------------------------------------


def reconcile_with_snapshots(
    txns: list[dict[str, Any]],
    ledger: list[dict[str, Any]],
    bucket: Bucket,
    snapshots: list[dict[str, Any]],
    *,
    from_date: str,
    to_date: str,
    owner: str | None = None,
    account_to_bucket: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compare tracked inflows against snapshot balance delta for a bucket.

    ``snapshots`` — flat list of balance rows from ``store.load_all_balance_snapshots()``.

    Returns::

        {
            "bucket_id":         str,
            "from_date":         str,
            "to_date":           str,
            "snapshot_start":    float | None,
            "snapshot_end":      float | None,
            "snapshot_delta":    float | None,   # end - start (market moves + contributions)
            "tracked_inflows":   float,          # sum of contributions we tracked
            "gap":               float | None,   # snapshot_delta - tracked_inflows
            "gap_pct":           float | None,   # 100 * gap / snapshot_delta (if delta > 0)
            "gap_note":          str,            # human-readable explanation
        }
    """
    # Sum tracked inflows over the date range
    inflows = bucket_inflows(
        txns, ledger, bucket, account_to_bucket or {},
        from_=from_date, to=to_date, owner=owner,
    )
    tracked = inflows["total"]

    # Find the nearest snapshot balance before from_date and on/after to_date
    def _sum_balance(snap_date: str, before: bool) -> float | None:
        """Sum snapshot balances for bucket accounts nearest to snap_date."""
        matching = [
            r for r in snapshots
            if any(acc.lower() in (r.get("name") or "").lower()
                   for acc in bucket.accounts)
               and (r.get("owner") in bucket.owners if owner is None else r.get("owner") == owner)
        ]
        if not matching:
            return None
        if before:
            candidates = [r for r in matching if r["date"] <= snap_date]
        else:
            candidates = [r for r in matching if r["date"] >= snap_date]
        if not candidates:
            return None
        best_date = max(r["date"] for r in candidates) if before else min(r["date"] for r in candidates)
        return round(sum(float(r["balance"]) for r in candidates if r["date"] == best_date), 2)

    snap_start = _sum_balance(from_date, before=True)
    snap_end = _sum_balance(to_date, before=False)

    snapshot_delta: float | None = None
    gap: float | None = None
    gap_pct: float | None = None
    gap_note = ""

    if snap_start is not None and snap_end is not None:
        snapshot_delta = round(snap_end - snap_start, 2)
        gap = round(snapshot_delta - tracked, 2)
        if abs(snapshot_delta) > 0.01:
            gap_pct = round(100.0 * gap / abs(snapshot_delta), 1)
        if abs(gap) < 0.01:
            gap_note = "Clean match — tracked inflows equal snapshot delta."
        elif gap > 0:
            gap_note = f"${gap:,.2f} untracked gain (market growth or unrecorded contribution)."
        else:
            gap_note = f"${abs(gap):,.2f} untracked withdrawal or classification gap."
    else:
        gap_note = "Insufficient snapshot data for reconciliation."

    return {
        "bucket_id":       bucket.id,
        "from_date":       from_date,
        "to_date":         to_date,
        "snapshot_start":  snap_start,
        "snapshot_end":    snap_end,
        "snapshot_delta":  snapshot_delta,
        "tracked_inflows": tracked,
        "gap":             gap,
        "gap_pct":         gap_pct,
        "gap_note":        gap_note,
    }


# ---------------------------------------------------------------------------
# bucket_progress (goal lens)
# ---------------------------------------------------------------------------


def bucket_progress(
    bucket: Bucket,
    snapshots: list[dict[str, Any]],
    *,
    owner: str | None = None,
) -> dict[str, Any]:
    """Return goal progress for a bucket that has a target.

    ``snapshots`` — flat list of balance rows.

    Returns::

        {
            "bucket_id":  str,
            "name":       str,
            "target":     float | None,
            "deadline":   str | None,
            "current":    float,       # sum of most-recent snapshot balances
            "as_of":      str | None,  # most recent snapshot date
            "pct":        float,       # 0–100
            "remaining":  float,
            "complete":   bool,
            "cadence":    float | None,
            "projected_completion": str | None,   # YYYY-MM-DD or None
        }
    """
    # Compute current balance from snapshots
    account_names = bucket.accounts
    owners_filter = [owner] if owner else bucket.owners if bucket.owners else None

    # Collect per-account latest balances
    total_balance = 0.0
    latest_date: str | None = None

    for acc_name in account_names:
        needle = acc_name.lower()
        matches = [
            r for r in snapshots
            if needle in (r.get("name") or "").lower()
            and (owners_filter is None or r.get("owner") in owners_filter)
        ]
        if not matches:
            continue
        best = max(matches, key=lambda r: r["date"])
        total_balance += float(best["balance"])
        if latest_date is None or best["date"] > latest_date:
            latest_date = best["date"]

    current = round(total_balance, 2)
    target = bucket.target

    pct = 0.0
    remaining = 0.0
    complete = False
    if target is not None and target > 0:
        pct = round(min(100.0, 100.0 * current / target), 1)
        remaining = round(max(0.0, target - current), 2)
        complete = current >= target

    # Project completion from trailing monthly growth (simple linear)
    projected: str | None = None
    if target and remaining > 0 and bucket.cadence_per_cycle and bucket.cadence_per_cycle > 0:
        cycles_needed = remaining / bucket.cadence_per_cycle
        # Approximate: 1 cycle ≈ 1 month
        today = date.today()
        months_needed = int(cycles_needed) + (1 if cycles_needed % 1 else 0)
        proj_year = today.year + (today.month - 1 + months_needed) // 12
        proj_month = (today.month - 1 + months_needed) % 12 + 1
        projected = date(proj_year, proj_month, 1).isoformat()

    return {
        "bucket_id":             bucket.id,
        "name":                  bucket.name,
        "target":                target,
        "deadline":              bucket.deadline.isoformat() if bucket.deadline else None,
        "current":               current,
        "as_of":                 latest_date,
        "pct":                   pct,
        "remaining":             remaining,
        "complete":              complete,
        "cadence":               bucket.cadence_per_cycle,
        "projected_completion":  projected,
    }
