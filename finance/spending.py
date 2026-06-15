"""Spending analyses.

All functions consume a list of categorised transactions (the output of
`finance categorize`) and return plain Python data structures. CLI
rendering happens in `cli.py` via `reporters.py` — keeping this module
free of Rich/Tabulate keeps it trivially testable.

Sign convention: spend amounts are negative in raw data. We invert here
so reports show spending as positive numbers (more intuitive). Income
is filtered out by default in spend rollups.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import date, timedelta
from typing import Any

INCOME_TOP = "Income"

# Categories where both outgoing and incoming flows are tracked and shown as a
# net figure. Outgoing (negative) transactions count as spending; incoming
# (positive) transactions offset that spending rather than being treated as
# income. Defined here so budget.py and other modules can import the same set.
NET_SPENDING_CATEGORIES: frozenset[str] = frozenset({"Friend/Partner Transfers"})


# ---------------------------------------------------------------------------
# Pay cycle helpers
# ---------------------------------------------------------------------------


def pay_date_for_cycle(
    txns: list[dict[str, Any]],
    cycle_label: str,
    owner: str | None = None,
) -> str | None:
    """Return the actual salary date (YYYY-MM-DD) that started a given cycle.

    Used for display purposes so the CLI can show "paid 2026-04-18" rather than
    a hardcoded day-of-month approximation.

    If *owner* is given only that owner's salary transactions are considered,
    so one user's pay date cannot be mistaken for another's.
    """
    from .categorise import SALARY_CATEGORY
    for t in sorted(txns, key=lambda t: t.get("date", "")):
        if (t.get("pay_cycle") == cycle_label
                and t.get("final_category") == SALARY_CATEGORY
                and (owner is None or t.get("owner") == owner)):
            return (t.get("date") or "")[:10] or None
    return None


def pay_cycle_bounds(
    txns: list[dict[str, Any]],
    cycle_label: str,
    owner: str | None = None,
) -> tuple[date, date]:
    """Return (start, end) dates for a pay cycle derived from salary transactions.

    start = the actual salary date that opened this cycle.
    end   = one day before the next salary date (open cycle: start + 30 days).

    If *owner* is given only that owner's salary transactions are used, so two
    users with different pay schedules don't bleed into each other's windows.

    Falls back to the hardcoded 19th-of-month formula if no salary data exists.
    """
    from .categorise import SALARY_CATEGORY

    # Collect one representative salary date per cycle label for this owner.
    cycle_start: dict[str, str] = {}
    for t in sorted(txns, key=lambda t: t.get("date", "")):
        cyc = t.get("pay_cycle")
        if (cyc
                and t.get("final_category") == SALARY_CATEGORY
                and (owner is None or t.get("owner") == owner)
                and cyc not in cycle_start):
            cycle_start[cyc] = (t.get("date") or "")[:10]

    if cycle_label not in cycle_start:
        # Fallback: hardcoded 19th-of-month formula
        year, month = (int(x) for x in cycle_label.split("-"))
        end = date(year, month, 18)
        start = date(year - 1 if month == 1 else year,
                     12 if month == 1 else month - 1, 19)
        return start, end

    start = date.fromisoformat(cycle_start[cycle_label])

    # Find the next cycle's salary date to derive this cycle's end
    sorted_cycles = sorted(cycle_start.items())  # [(label, date_str), ...]
    idx = next((i for i, (lbl, _) in enumerate(sorted_cycles) if lbl == cycle_label), None)
    if idx is not None and idx + 1 < len(sorted_cycles):
        next_salary = date.fromisoformat(sorted_cycles[idx + 1][1])
        end = next_salary - timedelta(days=1)
    else:
        # Current open cycle — estimate end as start + 30 days
        end = start + timedelta(days=30)

    return start, end


def cycle_for_owner_at(
    date_str: str,
    owner: str,
    txns: list[dict[str, Any]],
) -> str:
    """Return the pay-cycle label that contains *date_str* for *owner*.

    Uses the same salary-driven cycle inference as ``pay_cycle_bounds`` but
    answers the inverse question: "which cycle does this date fall in?" rather
    than "what are the bounds of this cycle?".

    Algorithm:
        1. Collect all cycle-start dates for *owner* from salary transactions.
        2. Find the latest cycle-start date that is ≤ date_str.
        3. The cycle label for that start date is the answer.
        4. If no salary data exists for *owner* (or *date_str* is before the
           first pay), fall back to ``config.to_pay_cycle``.

    Args:
        date_str: ISO date string (YYYY-MM-DD).
        owner:    Owner name (e.g. "edi", "tyla").
        txns:     Categorised transaction list.

    Returns:
        A pay-cycle label in YYYY-MM format.
    """
    from datetime import date as _date

    from .categorise import SALARY_CATEGORY
    from .config import to_pay_cycle

    # Build {cycle_label: salary_date_str} for this owner
    cycle_start: dict[str, str] = {}
    for t in sorted(txns, key=lambda t: t.get("date", "")):
        cyc = t.get("pay_cycle")
        if (
            cyc
            and t.get("final_category") == SALARY_CATEGORY
            and t.get("owner") == owner
            and cyc not in cycle_start
        ):
            cycle_start[cyc] = (t.get("date") or "")[:10]

    if not cycle_start:
        # No salary data — fall back to hardcoded formula
        try:
            d = _date.fromisoformat(date_str[:10])
        except ValueError:
            return to_pay_cycle(_date.today())
        return to_pay_cycle(d)

    # Find the latest pay-start date that is ≤ date_str
    target = date_str[:10]
    # Sort by salary date (value), not cycle label
    starts_by_date = sorted(cycle_start.items(), key=lambda kv: kv[1])

    best_label: str | None = None
    for label, start_date in starts_by_date:
        if start_date <= target:
            best_label = label
        else:
            break

    if best_label is None:
        # date_str is before the first ever salary — use fallback
        try:
            d = _date.fromisoformat(date_str[:10])
        except ValueError:
            return to_pay_cycle(_date.today())
        return to_pay_cycle(d)

    return best_label


def current_pay_cycle_from_data(
    txns: list[dict[str, Any]],
    owner: str | None = None,
) -> str | None:
    """Return the most recent pay_cycle label present in categorised transactions.

    This is the data-driven replacement for config.current_pay_cycle() — rather
    than computing the cycle from today's date and a hardcoded day-of-month, it
    finds the latest cycle that actually has salary data, which stays correct
    regardless of what day pay lands.

    If *owner* is given only that owner's transactions are considered, which is
    essential when two users have different pay schedules (e.g. Edi paid Apr 18
    → cycle "2026-04", Tyla on calendar month already has "2026-05" transactions
    — without owner filtering Edi would receive Tyla's later label).

    Returns None if no pay_cycle labels exist in the data (caller should fall
    back to config.current_pay_cycle()).
    """
    subset = txns if owner is None else [t for t in txns if t.get("owner") == owner]
    labels: set[str] = {str(t["pay_cycle"]) for t in subset if t.get("pay_cycle")}
    return max(labels) if labels else None


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------


def is_internal(txn: dict[str, Any]) -> bool:
    """True if this transaction is an internal household transfer.

    Consults transfer_role (schema v2) first.  Falls back to the legacy
    'Ignored' label for transactions that pre-date the v2 schema.
    """
    role = txn.get("transfer_role")
    if role is not None:
        return role == "internal"
    # Legacy fallback: category_source == "ignore"
    return txn.get("category_source") == "ignore"


def is_ignored(txn: dict[str, Any]) -> bool:
    """Alias for is_internal — kept for backwards compatibility with callers
    that use the old 'Ignored' label concept."""
    return is_internal(txn)


def is_net_category_offset(txn: dict[str, Any]) -> bool:
    """True if this is a positive (incoming) transaction in a NET_SPENDING_CATEGORIES
    category — e.g. a friend paying you back under 'Friend/Partner Transfers'.

    These should reduce the category's spend total rather than being counted
    as income or ignored entirely.
    """
    if is_internal(txn):
        return False
    top = txn.get("final_category_top", "") or ""
    if top not in NET_SPENDING_CATEGORIES:
        return False
    return float(txn.get("amount", 0.0)) > 0


def is_spend(txn: dict[str, Any]) -> bool:
    """True if this transaction counts as spending.

    Must be: negative amount, not internal, not categorised as Income.
    The transfer_role field (schema v2) is the primary signal; the legacy
    category_source / final_category_top are the fallback.
    """
    if is_internal(txn):
        return False
    if txn.get("final_category_top") == INCOME_TOP:
        return False
    return float(txn.get("amount", 0.0)) < 0


def is_income(txn: dict[str, Any]) -> bool:
    """True if this transaction is income (categorised under Income top-level)."""
    if is_internal(txn):
        return False
    return txn.get("final_category_top") == INCOME_TOP


def filter_by_calendar_month(txns: Iterable[dict[str, Any]], yyyymm: str, owner: str | None = None) -> list[dict[str, Any]]:
    out = [t for t in txns if t.get("calendar_month") == yyyymm]
    if owner:
        out = [t for t in out if t.get("owner") == owner]
    return out


def filter_by_pay_cycle(txns: Iterable[dict[str, Any]], yyyymm: str, owner: str | None = None) -> list[dict[str, Any]]:
    out = [t for t in txns if t.get("pay_cycle") == yyyymm]
    if owner:
        out = [t for t in out if t.get("owner") == owner]
    return out


def filter_by_range(
    txns: Iterable[dict[str, Any]],
    *,
    from_: str | None = None,
    to: str | None = None,
    owner: str | None = None,
    category: str | None = None,
) -> list[dict[str, Any]]:
    out = list(txns)
    if from_:
        out = [t for t in out if t.get("date", "") >= from_]
    if to:
        out = [t for t in out if t.get("date", "") <= to]
    if owner:
        out = [t for t in out if t.get("owner") == owner]
    if category:
        out = [t for t in out
               if t.get("final_category") == category
               or t.get("final_category_top") == category]
    return out


# ---------------------------------------------------------------------------
# Rollups
# ---------------------------------------------------------------------------


def by_category(txns: Iterable[dict[str, Any]], *, top_level_only: bool = False) -> list[dict[str, Any]]:
    """Sum spending per category. Returns rows sorted by total descending.

    For NET_SPENDING_CATEGORIES (e.g. 'Friend/Partner Transfers'), positive incoming
    transactions are included as offsets so the row shows the net figure.
    """
    txns_list = list(txns)
    relevant = [t for t in txns_list if is_spend(t) or is_net_category_offset(t)]
    bucket: dict[str, dict[str, Any]] = defaultdict(lambda: {"total": 0.0, "count": 0})
    key_field = "final_category_top" if top_level_only else "final_category"
    for t in relevant:
        key = t.get(key_field, "Uncategorised") or "Uncategorised"
        bucket[key]["total"] += -float(t.get("amount", 0.0))  # invert: spend→positive, payback→negative
        bucket[key]["count"] += 1

    return sorted(
        ({"category": k, "count": v["count"], "total": round(v["total"], 2)}
         for k, v in bucket.items()),
        key=lambda r: -r["total"],
    )


def by_top_merchant(txns: Iterable[dict[str, Any]], *, n: int = 10) -> list[dict[str, Any]]:
    """Top-N merchants by spend total."""
    spend = [t for t in txns if is_spend(t)]
    bucket: dict[str, dict[str, Any]] = defaultdict(lambda: {"total": 0.0, "count": 0})
    for t in spend:
        key = t.get("merchant") or t.get("description") or "<blank>"
        bucket[key]["total"] += -float(t.get("amount", 0.0))
        bucket[key]["count"] += 1

    rows = sorted(
        ({"merchant": k, "count": v["count"], "total": round(v["total"], 2)}
         for k, v in bucket.items()),
        key=lambda r: -r["total"],
    )
    return rows[:n]


def totals(txns: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Headline numbers for a slice of transactions.

    Ignored transactions (investments, internal transfers, etc.) are excluded
    from both spend and income totals so they don't inflate the numbers.
    """
    spend_total = 0.0
    income_total = 0.0
    spend_count = 0
    income_count = 0
    for t in txns:
        if is_ignored(t):
            continue
        amt = float(t.get("amount", 0.0))
        if is_income(t):
            income_total += amt
            income_count += 1
        elif amt < 0:
            spend_total += -amt
            spend_count += 1
        elif is_net_category_offset(t):
            # Payback in a net spending category reduces total spend rather
            # than being counted as income.
            spend_total -= amt
    return {
        "spend_total": round(spend_total, 2),
        "spend_count": spend_count,
        "income_total": round(income_total, 2),
        "income_count": income_count,
        "net": round(income_total - spend_total, 2),
    }


def period_summary(slice_: list[dict[str, Any]]) -> dict[str, Any]:
    """Return a plain-dict summary of a transaction slice for one period.

    Decouples the "what happened this period?" question from rendering so the
    same data can be displayed as a rich table, JSON, or tested directly.

    Returns::

        {
            "totals": {spend_total, spend_count, income_total, income_count, net},
            "by_category": [{"category": str, "count": int, "total": float}, ...],
            "top_merchants": [{"merchant": str, "count": int, "total": float}, ...],
            "income_txns": [{"date", "source", "description", "amount"}, ...],
        }

    ``income_txns`` lists every income transaction sorted by date, with
    human-friendly ``source`` (subcategory label stripped of the "Income > "
    prefix) and ``description`` (merchant name falling back to raw description).
    """
    income_raw = sorted(
        [t for t in slice_ if is_income(t)],
        key=lambda t: t.get("date", ""),
    )
    income_txns = [
        {
            "date": (t.get("date") or "")[:10],
            "source": (t.get("final_category") or "Income").replace("Income > ", ""),
            "description": (t.get("merchant") or t.get("description") or "")[:50],
            "amount": float(t.get("amount", 0.0)),
        }
        for t in income_raw
    ]
    return {
        "totals": totals(slice_),
        "by_category": by_category(slice_, top_level_only=True),
        "top_merchants": by_top_merchant(slice_, n=10),
        "income_txns": income_txns,
    }


def trend_by_category(
    txns: Iterable[dict[str, Any]],
    *,
    months: int = 6,
    period: str = "calendar",
    top_level_only: bool = True,
    owner: str | None = None,
) -> dict[str, Any]:
    """Matrix of {category: {YYYY-MM: total}} for the last N periods.

    `period` is "calendar" or "cycle".
    """
    period_field = "calendar_month" if period == "calendar" else "pay_cycle"
    spend = [t for t in txns if is_spend(t)]
    if owner:
        spend = [t for t in spend if t.get("owner") == owner]

    # Find the last N period labels actually present.
    all_periods = sorted({t.get(period_field, "") for t in spend if t.get(period_field)})
    selected_periods = all_periods[-months:] if months > 0 else all_periods

    key_field = "final_category_top" if top_level_only else "final_category"
    matrix: dict[str, dict[str, float]] = defaultdict(lambda: {p: 0.0 for p in selected_periods})
    for t in spend:
        p = t.get(period_field, "")
        if p not in selected_periods:
            continue
        cat = t.get(key_field, "Uncategorised") or "Uncategorised"
        matrix[cat][p] += -float(t.get("amount", 0.0))

    # Rank categories by total spend across the window.
    ranked = sorted(matrix.items(),
                    key=lambda kv: -sum(kv[1].values()))
    return {
        "periods": selected_periods,
        "rows": [{"category": cat, **{p: round(v, 2) for p, v in row.items()}}
                 for cat, row in ranked],
    }
