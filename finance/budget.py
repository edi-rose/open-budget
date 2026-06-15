"""Budget tracking — actual spend vs target.

Reads `config/budgets.json` and the categorised transactions, then
returns a per-category status row. CLI rendering happens in `cli.py`.

Budget shape (config/budgets.json):
    {
        "_comment": "...",          # ignored
        "_period":  "calendar",     # or "cycle" — default for status views
        "Groceries":   800,
        "Eating Out":  300,
        ...
    }
"""

from __future__ import annotations

import calendar
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from .config import (
    BUDGETS_FILE,
    current_pay_cycle,
    read_json,
    to_calendar_month,
)
from .spending import (
    filter_by_calendar_month,
    filter_by_pay_cycle,
    is_net_category_offset,
    is_spend,
)


@dataclass
class BudgetStatus:
    category: str
    budget: float
    spent: float

    @property
    def remaining(self) -> float:
        return round(self.budget - self.spent, 2)

    @property
    def pct_used(self) -> float:
        return round(100.0 * self.spent / self.budget, 1) if self.budget else 0.0


# ---------------------------------------------------------------------------
# Budget loading
# ---------------------------------------------------------------------------


def load_budgets(path: Path = BUDGETS_FILE) -> tuple[dict[str, float], str, dict[str, str]]:
    """Return ({category: amount}, default_period, owner_periods).

    Supports per-owner budget keys of the form ``"Groceries:edi": 200``.
    These are included alongside the global keys and can be passed to
    ``status_for_period`` with an *owner* filter.  Global keys (no colon
    suffix) are preserved unchanged so callers that do not need per-owner
    breakdown continue to work without modification.

    Supports per-owner period overrides via ``"_period:owner"`` keys, e.g.
    ``"_period:tyla": "calendar"``.  The third return value maps owner names
    to their preferred period string; use :func:`period_for_owner` to resolve.
    """
    raw = read_json(path)
    if raw is None:
        return {}, "calendar", {}
    if not isinstance(raw, dict):
        raise RuntimeError(f"{path} must be a JSON object")

    period = raw.get("_period", "calendar")

    # Parse _period:owner overrides
    owner_periods: dict[str, str] = {}
    period_prefix = "_period:"
    for k, v in raw.items():
        if k.startswith(period_prefix) and isinstance(v, str):
            owner = k[len(period_prefix):]
            if owner:
                owner_periods[owner] = v

    budgets = {
        k: float(v)
        for k, v in raw.items()
        if not k.startswith("_") and isinstance(v, (int, float))
    }
    return budgets, period, owner_periods


def period_for_owner(owner: str | None, default_period: str, owner_periods: dict[str, str]) -> str:
    """Return the effective period string for *owner*, falling back to *default_period*."""
    if owner and owner in owner_periods:
        return owner_periods[owner]
    return default_period


def budgets_for_owner(budgets: dict[str, float], owner: str) -> dict[str, float]:
    """Return the effective budget amounts for a specific owner.

    Resolution order for each base category:

    1. ``"Category:owner"`` key — owner-specific override.
    2. ``"Category"`` key — global fallback.

    Only categories that have at least one entry (global or owner-specific)
    are included in the result.  The returned dict uses plain category names
    as keys (no owner suffix), making it a drop-in replacement for the raw
    ``budgets`` dict in ``status_for_period``.
    """
    # Collect all base categories (stripping any ":owner" suffix).
    base_cats: set[str] = set()
    for k in budgets:
        base_cats.add(k.split(":")[0])

    result: dict[str, float] = {}
    for cat in sorted(base_cats):
        owner_key = f"{cat}:{owner}"
        if owner_key in budgets:
            result[cat] = budgets[owner_key]
        elif cat in budgets:
            result[cat] = budgets[cat]
    return result


# ---------------------------------------------------------------------------
# Status computation
# ---------------------------------------------------------------------------


def status_for_period(
    txns: Iterable[dict[str, Any]],
    budgets: dict[str, float],
    *,
    period: str,
    period_value: str,
    owner: str,
) -> list[BudgetStatus]:
    """Compute spent per category for a single period (`calendar` or `cycle`).

    *owner* is required — always pass the specific user whose budget you are
    computing.  Budget amounts are resolved via :func:`budgets_for_owner` which
    prefers ``"Category:owner"`` keys and falls back to global ``"Category"``
    keys.  Only that owner's transactions are counted.

    The ``budgets`` dict passed in should already be the effective (post-rollover)
    amounts using plain category-name keys (no ``:owner`` suffix) — i.e. the
    output of :func:`budgets_for_owner` potentially merged with rollover via
    :func:`~.rollover.effective_budgets_with_rollover`.
    """
    txns_list = list(txns)
    if period == "cycle":
        slice_ = filter_by_pay_cycle(txns_list, period_value)
    else:
        slice_ = filter_by_calendar_month(txns_list, period_value)

    # budgets is already resolved to plain keys — use it directly.
    # (Callers that pass the raw dict with ":owner" suffixes still work because
    #  budgets_for_owner is called by the CLI before reaching here.)
    effective_budgets = {k: v for k, v in budgets.items() if ":" not in k}

    spent_by_cat: dict[str, float] = {cat: 0.0 for cat in effective_budgets}
    for t in slice_:
        if t.get("owner") != owner:
            continue
        top = t.get("final_category_top", "Uncategorised") or "Uncategorised"
        if top not in spent_by_cat:
            continue
        if is_spend(t):
            spent_by_cat[top] += -float(t.get("amount", 0.0))
        elif is_net_category_offset(t):
            # Payback in a net spending category (e.g. Friend Transfers) offsets
            # the spend total so the budget row shows the net figure.
            spent_by_cat[top] -= float(t.get("amount", 0.0))

    rows = [
        BudgetStatus(category=cat, budget=effective_budgets[cat], spent=round(spent_by_cat[cat], 2))
        for cat in effective_budgets
    ]
    rows.sort(key=lambda r: -r.pct_used)
    return rows


# ---------------------------------------------------------------------------
# Period-progress helpers (so the CLI can show "you're 60% through the period")
# ---------------------------------------------------------------------------


def calendar_period_progress(yyyymm: str, today: date | None = None) -> dict[str, Any]:
    today = today or date.today()
    year, month = (int(x) for x in yyyymm.split("-"))
    days_in_month = calendar.monthrange(year, month)[1]
    start = date(year, month, 1)
    end = date(year, month, days_in_month)
    if today < start:
        elapsed_days = 0
    elif today > end:
        elapsed_days = days_in_month
    else:
        elapsed_days = (today - start).days + 1
    return {
        "label": yyyymm,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days_in_period": days_in_month,
        "days_elapsed": elapsed_days,
        "pct_elapsed": round(100.0 * elapsed_days / days_in_month, 1),
    }


def cycle_period_progress(yyyymm: str, today: date | None = None) -> dict[str, Any]:
    """Pay cycle = 19th of (label_month - 1) → 18th of label_month.

    Kept as a documented fallback for callers that don't have access to actual
    pay-cycle start/end dates from transaction history.  Prefer
    ``cycle_period_progress_from_dates`` when real bounds are available.
    """
    today = today or date.today()
    year, month = (int(x) for x in yyyymm.split("-"))
    end = date(year, month, 18)
    # Start = 19th of previous month
    if month == 1:
        start = date(year - 1, 12, 19)
    else:
        start = date(year, month - 1, 19)
    days_in_period = (end - start).days + 1
    if today < start:
        elapsed_days = 0
    elif today > end:
        elapsed_days = days_in_period
    else:
        elapsed_days = (today - start).days + 1
    return {
        "label": yyyymm,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days_in_period": days_in_period,
        "days_elapsed": elapsed_days,
        "pct_elapsed": round(100.0 * elapsed_days / days_in_period, 1),
    }


def cycle_period_progress_from_dates(
    start: date, end: date, label: str, today: date | None = None
) -> dict[str, Any]:
    """Like cycle_period_progress but uses actual start/end dates instead of hardcoded formula."""
    today = today or date.today()
    days_in_period = (end - start).days + 1
    if today < start:
        elapsed_days = 0
    elif today > end:
        elapsed_days = days_in_period
    else:
        elapsed_days = (today - start).days + 1
    return {
        "label": label,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days_in_period": days_in_period,
        "days_elapsed": elapsed_days,
        "pct_elapsed": round(100.0 * elapsed_days / days_in_period, 1),
    }


def default_period_value(period: str) -> str:
    today = date.today()
    return current_pay_cycle() if period == "cycle" else to_calendar_month(today)
