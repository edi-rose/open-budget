"""Budget rollover — carry unused budget across pay cycles.

Overview
--------
Some categories (Gifts, Travel, …) have lumpy spend that doesn't fit a
fixed per-cycle allowance.  Rollover lets unspent budget accumulate across
quiet cycles so it's available when you need it.

Design choices
--------------
*Accumulation is unconditional.*  The rollover balance always grows when you
underspend in an enabled category — even if you blew the budget elsewhere.

*Access is conditional.*  The accumulated balance is only *applied* to your
effective budget for the current cycle if a configurable condition was met in
the most recently completed cycle.  If Eating Out went over last cycle, your
Gifts rollover is frozen for this cycle.  Once you're back on track, it
unlocks automatically.  You never lose the balance.

*No state file.*  Balances are computed on the fly from transaction history,
so every result is derived from the same JSON that powers every other command.
No extra file to sync, no `git diff` noise.

Configuration (``config/rollover.json``)
-----------------------------------------
::

    {
      "_comment": "Categories that accumulate unused budget across cycles.",
      "categories": {
        "Gifts & Donations": { "cap": 500 },
        "Travel":            { "cap": 2000 }
      },
      "condition": {
        "type": "no_overspend_in",
        "categories": ["Eating Out", "Groceries", "Housing", "Bills"]
      }
    }

``condition.type`` options:

* ``"none"``            — rollover always applies, no conditions.
* ``"no_overspend_in"`` — apply only if every listed category was under
  budget in the prior cycle.
* ``"overall_surplus"`` — apply only if total spend was under total budget
  in the prior cycle.

``categories.<name>.cap``
    Maximum balance that can accumulate (prevents unlimited hoarding).

``categories.<name>.allow_deficit`` (optional, default ``false``)
    If ``true``, overspend in this category carries forward as a negative
    balance (debt), reducing the next cycle's effective budget.
    If ``false`` (default), balance is floored at 0 — overspend is forgiven.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import CONFIG_DIR, read_json
from .spending import filter_by_pay_cycle, is_spend

ROLLOVER_CONFIG_FILE = CONFIG_DIR / "rollover.json"

# Sentinel returned when condition check finds a violation.
_NO_VIOLATION = ""


# ---------------------------------------------------------------------------
# Config dataclasses
# ---------------------------------------------------------------------------


@dataclass
class RolloverCategoryConfig:
    cap: float
    allow_deficit: bool = False


@dataclass
class ConditionConfig:
    type: str = "none"          # "none" | "no_overspend_in" | "overall_surplus"
    categories: list[str] = field(default_factory=list)


@dataclass
class RolloverConfig:
    categories: dict[str, RolloverCategoryConfig]   # cat name → config
    condition: ConditionConfig
    enabled_from: str | None = None  # YYYY-MM — only cycles >= this are counted


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------


def load_rollover_config(path: Path = ROLLOVER_CONFIG_FILE) -> RolloverConfig | None:
    """Return the rollover config, or ``None`` if ``rollover.json`` doesn't exist."""
    raw = read_json(path)
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise RuntimeError(f"{path} must be a JSON object")

    cats: dict[str, RolloverCategoryConfig] = {}
    for name, cfg in (raw.get("categories") or {}).items():
        if not isinstance(cfg, dict):
            raise RuntimeError(f"rollover.json: categories.{name!r} must be an object")
        cats[name] = RolloverCategoryConfig(
            cap=float(cfg.get("cap", 0)),
            allow_deficit=bool(cfg.get("allow_deficit", False)),
        )

    cond_raw = raw.get("condition") or {}
    condition = ConditionConfig(
        type=cond_raw.get("type", "none"),
        categories=list(cond_raw.get("categories") or []),
    )

    enabled_from: str | None = raw.get("enabled_from") or None

    return RolloverConfig(categories=cats, condition=condition, enabled_from=enabled_from)


# ---------------------------------------------------------------------------
# Balance computation (stateless — derived from full transaction history)
# ---------------------------------------------------------------------------


def _spent_in_cycle(
    txns: list[dict[str, Any]],
    cycle: str,
    category: str,
    owner: str | None = None,
) -> float:
    """Sum spend for *category* in *cycle* (positive = money out).

    If *owner* is given only that owner's transactions are counted, preventing
    one user's spend from inflating the other's rollover balances.
    """
    return sum(
        -float(t.get("amount", 0))
        for t in filter_by_pay_cycle(txns, cycle)
        if is_spend(t)
        and (t.get("final_category_top") or "") == category
        and (owner is None or t.get("owner") == owner)
    )


def compute_rollover_balances(
    txns: list[dict[str, Any]],
    budgets: dict[str, float],
    config: RolloverConfig,
    current_cycle: str,
    owner: str | None = None,
) -> dict[str, float]:
    """Compute accumulated rollover balances for all configured categories.

    Iterates every completed cycle (``pay_cycle < current_cycle``) in
    chronological order, adding each cycle's surplus/deficit to each
    category's running balance, clamped by the category's cap (and
    optionally floored at 0 when ``allow_deficit=False``).

    Parameters
    ----------
    txns:
        Full categorised transaction list.
    budgets:
        Base budget amounts (``{category: amount}``).
    config:
        Loaded :class:`RolloverConfig`.
    current_cycle:
        The ``YYYY-MM`` label for the cycle we are reporting on — its
        transactions are *excluded* from the balance calculation.
    owner:
        When set, only this owner's transactions contribute to spent totals.
        Prevents one user's spend from distorting the other's rollover balance.

    Returns
    -------
    ``{category: balance}`` for each rollover-enabled category.
    """
    # All completed pay cycles, in order.  Exclude any cycle before
    # enabled_from so historical budget headroom doesn't become phantom savings.
    past_cycles = sorted({
        str(t["pay_cycle"])
        for t in txns
        if t.get("pay_cycle")
        and str(t["pay_cycle"]) < current_cycle
        and (config.enabled_from is None or str(t["pay_cycle"]) >= config.enabled_from)
    })

    balances: dict[str, float] = {cat: 0.0 for cat in config.categories}

    for cycle in past_cycles:
        for cat, cat_cfg in config.categories.items():
            base = budgets.get(cat, 0.0)
            spent = _spent_in_cycle(txns, cycle, cat, owner=owner)
            delta = base - spent                        # positive = saved, negative = overspent
            new_balance = balances[cat] + delta

            # Apply deficit floor and cap.
            if not cat_cfg.allow_deficit:
                new_balance = max(0.0, new_balance)
            if cat_cfg.cap > 0:
                new_balance = min(cat_cfg.cap, new_balance)

            balances[cat] = round(new_balance, 2)

    return balances


# ---------------------------------------------------------------------------
# Condition checking
# ---------------------------------------------------------------------------


def check_condition(
    txns: list[dict[str, Any]],
    budgets: dict[str, float],
    prior_cycle: str | None,
    config: RolloverConfig,
    owner: str | None = None,
) -> tuple[bool, str]:
    """Evaluate whether rollover should be applied to the current cycle.

    Checks the condition against *prior_cycle* (the last completed cycle).
    Returns ``(True, "")`` when the condition is met, or
    ``(False, reason_string)`` when it isn't.

    If *prior_cycle* is ``None`` (no history yet), the condition is
    considered met so the feature doesn't block users on first use.

    If *owner* is given, only that owner's transactions are checked — so one
    user's overspend doesn't freeze the other's rollover.
    """
    cond = config.condition

    if cond.type == "none" or prior_cycle is None:
        return True, _NO_VIOLATION

    if cond.type == "no_overspend_in":
        for cat in cond.categories:
            base = budgets.get(cat, 0.0)
            spent = _spent_in_cycle(txns, prior_cycle, cat, owner=owner)
            if spent > base:
                over_by = round(spent - base, 2)
                return False, (
                    f"{cat} was over budget last cycle "
                    f"(spent ${spent:,.2f} vs ${base:,.2f} budget, +${over_by:,.2f})"
                )
        return True, _NO_VIOLATION

    if cond.type == "overall_surplus":
        # Only count categories that have a budget defined.
        total_budget = sum(budgets.values())
        cycle_txns = filter_by_pay_cycle(txns, prior_cycle)
        total_spent = sum(
            -float(t.get("amount", 0))
            for t in cycle_txns
            if is_spend(t) and (owner is None or t.get("owner") == owner)
        )
        if total_spent > total_budget:
            over_by = round(total_spent - total_budget, 2)
            return False, (
                f"total spend exceeded budget last cycle "
                f"(${total_spent:,.2f} vs ${total_budget:,.2f}, +${over_by:,.2f})"
            )
        return True, _NO_VIOLATION

    # Unknown condition type — fail open so new config values don't silently block.
    return True, _NO_VIOLATION


# ---------------------------------------------------------------------------
# Effective budget computation
# ---------------------------------------------------------------------------


def effective_budgets_with_rollover(
    base_budgets: dict[str, float],
    rollover_balances: dict[str, float],
    condition_met: bool,
) -> dict[str, float]:
    """Return budgets with rollover balances added when the condition is met.

    If *condition_met* is ``False`` the balances are preserved internally
    (they will be used next cycle) but are not added to the effective budget.
    Categories without a rollover balance are returned unchanged.
    """
    result = dict(base_budgets)
    if condition_met:
        for cat, balance in rollover_balances.items():
            if cat in result and balance > 0:
                result[cat] = round(result[cat] + balance, 2)
    return result


# ---------------------------------------------------------------------------
# Convenience: prior-cycle lookup
# ---------------------------------------------------------------------------


def prior_completed_cycle(
    txns: list[dict[str, Any]], current_cycle: str
) -> str | None:
    """Return the most recent ``pay_cycle`` label that precedes *current_cycle*.

    Used to determine which cycle to evaluate the condition against.
    """
    candidates = sorted({
        str(t["pay_cycle"])
        for t in txns
        if t.get("pay_cycle") and str(t["pay_cycle"]) < current_cycle
    })
    return candidates[-1] if candidates else None
