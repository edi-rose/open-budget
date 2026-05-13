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


# ---------------------------------------------------------------------------
# Pay cycle helpers
# ---------------------------------------------------------------------------


def pay_date_for_cycle(txns: list[dict[str, Any]], cycle_label: str) -> str | None:
    """Return the actual salary date (YYYY-MM-DD) that started a given cycle.

    Used for display purposes so the CLI can show "paid 2026-04-18" rather than
    a hardcoded day-of-month approximation.
    """
    from .categorise import SALARY_CATEGORY
    for t in sorted(txns, key=lambda t: t.get("date", "")):
        if (t.get("pay_cycle") == cycle_label
                and t.get("final_category") == SALARY_CATEGORY):
            return (t.get("date") or "")[:10] or None
    return None


def pay_cycle_bounds(
    txns: list[dict[str, Any]], cycle_label: str
) -> tuple[date, date]:
    """Return (start, end) dates for a pay cycle derived from salary transactions.

    start = the actual salary date that opened this cycle.
    end   = one day before the next salary date (open cycle: start + 30 days).

    Falls back to the old hardcoded 20th-of-month formula if no salary data exists.
    """
    from .categorise import SALARY_CATEGORY

    # Collect one representative salary date per cycle label, sorted
    cycle_start: dict[str, str] = {}
    for t in sorted(txns, key=lambda t: t.get("date", "")):
        cyc = t.get("pay_cycle")
        if cyc and t.get("final_category") == SALARY_CATEGORY and cyc not in cycle_start:
            cycle_start[cyc] = (t.get("date") or "")[:10]

    if cycle_label not in cycle_start:
        # Fallback: hardcoded 20th formula
        year, month = (int(x) for x in cycle_label.split("-"))
        end = date(year, month, 19)
        start = date(year - 1 if month == 1 else year,
                     12 if month == 1 else month - 1, 20)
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


def current_pay_cycle_from_data(txns: list[dict[str, Any]]) -> str | None:
    """Return the most recent pay_cycle label present in categorised transactions.

    This is the data-driven replacement for config.current_pay_cycle() — rather
    than computing the cycle from today's date and a hardcoded day-of-month, it
    finds the latest cycle that actually has salary data, which stays correct
    regardless of what day pay lands.

    Returns None if no pay_cycle labels exist in the data (caller should fall
    back to config.current_pay_cycle()).
    """
    labels: set[str] = {str(t["pay_cycle"]) for t in txns if t.get("pay_cycle")}
    return max(labels) if labels else None


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------


def is_ignored(txn: dict[str, Any]) -> bool:
    return txn.get("category_source") == "ignore"


def is_spend(txn: dict[str, Any]) -> bool:
    """True if this transaction counts as spending (negative amount, not Income, not Ignored)."""
    if is_ignored(txn):
        return False
    if txn.get("final_category_top") == INCOME_TOP:
        return False
    return float(txn.get("amount", 0.0)) < 0


def is_income(txn: dict[str, Any]) -> bool:
    if is_ignored(txn):
        return False
    return txn.get("final_category_top") == INCOME_TOP


def filter_by_calendar_month(txns: Iterable[dict[str, Any]], yyyymm: str) -> list[dict[str, Any]]:
    return [t for t in txns if t.get("calendar_month") == yyyymm]


def filter_by_pay_cycle(txns: Iterable[dict[str, Any]], yyyymm: str) -> list[dict[str, Any]]:
    return [t for t in txns if t.get("pay_cycle") == yyyymm]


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
    """Sum spending per category. Returns rows sorted by total descending."""
    spend = [t for t in txns if is_spend(t)]
    bucket: dict[str, dict[str, Any]] = defaultdict(lambda: {"total": 0.0, "count": 0})
    key_field = "final_category_top" if top_level_only else "final_category"
    for t in spend:
        key = t.get(key_field, "Uncategorised") or "Uncategorised"
        bucket[key]["total"] += -float(t.get("amount", 0.0))  # invert for spend-positive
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
        }
    """
    return {
        "totals": totals(slice_),
        "by_category": by_category(slice_, top_level_only=True),
        "top_merchants": by_top_merchant(slice_, n=10),
    }


def trend_by_category(
    txns: Iterable[dict[str, Any]],
    *,
    months: int = 6,
    period: str = "calendar",
    top_level_only: bool = True,
) -> dict[str, Any]:
    """Matrix of {category: {YYYY-MM: total}} for the last N periods.

    `period` is "calendar" or "cycle".
    """
    period_field = "calendar_month" if period == "calendar" else "pay_cycle"
    spend = [t for t in txns if is_spend(t)]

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
