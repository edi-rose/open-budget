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
from .spending import filter_by_calendar_month, filter_by_pay_cycle, is_spend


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


def load_budgets(path: Path = BUDGETS_FILE) -> tuple[dict[str, float], str]:
    """Return ({category: amount}, default_period).

    Supports per-owner budget keys of the form ``"Groceries:edi": 200``.
    These are included alongside the global keys and can be passed to
    ``status_for_period`` with an *owner* filter.  Global keys (no colon
    suffix) are preserved unchanged so callers that do not need per-owner
    breakdown continue to work without modification.
    """
    raw = read_json(path)
    if raw is None:
        return {}, "calendar"
    if not isinstance(raw, dict):
        raise RuntimeError(f"{path} must be a JSON object")

    period = raw.get("_period", "calendar")
    budgets = {
        k: float(v)
        for k, v in raw.items()
        if not k.startswith("_") and isinstance(v, (int, float))
    }
    return budgets, period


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
    owner: str | None = None,
) -> list[BudgetStatus]:
    """Compute spent per category for a single period (`calendar` or `cycle`).

    If *owner* is given, only transactions belonging to that owner are counted
    and the budget amounts are resolved via :func:`budgets_for_owner`.
    """
    txns_list = list(txns)
    if period == "cycle":
        slice_ = filter_by_pay_cycle(txns_list, period_value)
    else:
        slice_ = filter_by_calendar_month(txns_list, period_value)

    effective_budgets = budgets_for_owner(budgets, owner) if owner else {
        k: v for k, v in budgets.items() if ":" not in k
    }

    spent_by_cat: dict[str, float] = {cat: 0.0 for cat in effective_budgets}
    for t in slice_:
        if not is_spend(t):
            continue
        if owner and t.get("owner") != owner:
            continue
        top = t.get("final_category_top", "Uncategorised") or "Uncategorised"
        if top in spent_by_cat:
            spent_by_cat[top] += -float(t.get("amount", 0.0))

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
    """Pay cycle = 20th of (label_month - 1) → 19th of label_month.

    Kept as a documented fallback for callers that don't have access to actual
    pay-cycle start/end dates from transaction history.  Prefer
    ``cycle_period_progress_from_dates`` when real bounds are available.
    """
    today = today or date.today()
    year, month = (int(x) for x in yyyymm.split("-"))
    end = date(year, month, 19)
    # Start = 20th of previous month
    if month == 1:
        start = date(year - 1, 12, 20)
    else:
        start = date(year, month - 1, 20)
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
