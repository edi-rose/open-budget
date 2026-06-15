"""CLI commands: budget."""

from __future__ import annotations

import argparse

from ..config import Config, get_all_owners
from ..reporters import console, fmt_money, info, print_kv, render_table, warn
from .spend import _load_categorised_or_warn


def _render_budget_for_owner(
    txns: list,
    budgets_raw: dict,
    owner_periods: dict,
    default_period: str,
    rollover_cfg,
    owner: str,
    *,
    force_cycle: bool = False,
) -> int:
    """Render budget status for a single owner.

    Parameters
    ----------
    txns:
        Full categorised transaction list.
    budgets_raw:
        Raw budgets dict as returned by ``load_budgets()`` — may contain
        ``"Category:owner"`` keys.  This function resolves them via
        ``budgets_for_owner``.
    owner_periods:
        Per-owner period overrides from ``budgets.json``.
    default_period:
        Default period string (``"cycle"`` or ``"calendar"``) from the top
        of ``budgets.json``.
    rollover_cfg:
        Loaded :class:`~.rollover.RolloverConfig`, or ``None`` if not configured.
        Rollover is only applied for ``cycle``-period owners — calendar-month
        users skip it (rollover is a pay-cycle concept).
    owner:
        The specific owner to render.
    force_cycle:
        When ``True`` (``--cycle`` flag), override the owner's preferred period
        and use pay-cycle regardless.
    """
    from ..budget import (
        budgets_for_owner,
        calendar_period_progress,
        cycle_period_progress_from_dates,
        default_period_value,
        period_for_owner,
        status_for_period,
    )
    from ..rollover import (
        check_condition,
        compute_rollover_balances,
        effective_budgets_with_rollover,
        prior_completed_cycle,
    )

    period = "cycle" if force_cycle else period_for_owner(owner, default_period, owner_periods)

    # Resolve owner-specific budget amounts (plain cat-name keys, no ":owner" suffix).
    base_budgets = budgets_for_owner(budgets_raw, owner)
    if not base_budgets:
        warn(f"No budget entries found for owner '{owner}'. Check config/budgets.json.")
        return 1

    # ---------------------------------------------------------------
    # Period window + progress
    # ---------------------------------------------------------------
    if period == "cycle":
        from ..spending import current_pay_cycle_from_data, pay_cycle_bounds
        period_value = current_pay_cycle_from_data(txns, owner=owner) or default_period_value(period)
        start, end = pay_cycle_bounds(txns, period_value, owner=owner)
        progress = cycle_period_progress_from_dates(start, end, period_value)
    else:
        period_value = default_period_value(period)
        progress = calendar_period_progress(period_value)

    # ---------------------------------------------------------------
    # Rollover — only for cycle-period owners (pay-cycle concept).
    # Calendar-period users (Tyla) skip rollover silently.
    # ---------------------------------------------------------------
    rollover_balances: dict[str, float] = {}
    condition_met = True
    condition_reason = ""
    effective_budgets = dict(base_budgets)

    if rollover_cfg and rollover_cfg.categories and period == "cycle":
        rollover_balances = compute_rollover_balances(
            txns, base_budgets, rollover_cfg, period_value, owner=owner
        )
        prior = prior_completed_cycle(txns, period_value)
        condition_met, condition_reason = check_condition(
            txns, base_budgets, prior, rollover_cfg, owner=owner
        )
        effective_budgets = effective_budgets_with_rollover(
            base_budgets, rollover_balances, condition_met
        )

    # ---------------------------------------------------------------
    # Status rows
    # ---------------------------------------------------------------
    rows = status_for_period(
        txns, effective_budgets, period=period, period_value=period_value, owner=owner
    )

    # ---------------------------------------------------------------
    # Render header
    # ---------------------------------------------------------------
    console.rule(f"[bold]{owner.title()}[/bold]")
    print_kv(
        f"Budget — {period} {period_value} "
        f"(day {progress['days_elapsed']} of {progress['days_in_period']}, "
        f"{progress['pct_elapsed']}% through)",
        {"window": f"{progress['start']} → {progress['end']}"},
    )

    # Rollover condition banner
    if rollover_cfg and rollover_cfg.categories and period == "cycle":
        any_balance = any(v > 0 for v in rollover_balances.values())
        if condition_met:
            status_icon = "[green]✓[/green]"
            status_msg = "condition met — rollover applied" if any_balance else "no rollover balance yet"
        else:
            status_icon = "[yellow]✗[/yellow]"
            status_msg = f"[yellow]rollover frozen[/yellow] — {condition_reason}"
        info(f"  Rollover {status_icon}  {status_msg}")

    # ---------------------------------------------------------------
    # Table
    # ---------------------------------------------------------------
    show_rollover_col = bool(
        rollover_cfg and period == "cycle" and any(v > 0 for v in rollover_balances.values())
    )

    table_rows = []
    total_base = total_effective = total_spent = 0.0

    for r in rows:
        base_amount = base_budgets.get(r.category, r.budget)
        rollover_amount = rollover_balances.get(r.category, 0.0)

        flag = ""
        if r.budget > 0 and r.pct_used > 100:
            flag = " [red]over[/red]"
        elif r.budget > 0 and r.pct_used > progress["pct_elapsed"] + 10:
            flag = " [yellow]ahead[/yellow]"

        if show_rollover_col:
            rollover_str = (
                f"[green]+{fmt_money(rollover_amount)}[/green]"
                if rollover_amount > 0 and condition_met
                else f"[dim]+{fmt_money(rollover_amount)}[/dim]"
                if rollover_amount > 0
                else "[dim]—[/dim]"
            )
            table_rows.append((
                r.category,
                fmt_money(base_amount),
                rollover_str,
                fmt_money(r.budget),
                fmt_money(r.spent),
                fmt_money(r.remaining),
                f"{r.pct_used}%{flag}",
            ))
        else:
            table_rows.append((
                r.category,
                fmt_money(r.budget),
                fmt_money(r.spent),
                fmt_money(r.remaining),
                f"{r.pct_used}%{flag}",
            ))

        total_base += base_amount
        total_effective += r.budget
        total_spent += r.spent

    if show_rollover_col:
        total_rollover = total_effective - total_base
        render_table(
            "By category",
            ["category", "base", "rollover", "effective", "spent", "remaining", "% used"],
            table_rows,
            footer=(
                "TOTAL",
                fmt_money(total_base),
                f"+{fmt_money(total_rollover)}" if total_rollover > 0 else "—",
                fmt_money(total_effective),
                fmt_money(total_spent),
                fmt_money(total_effective - total_spent),
                f"{(100*total_spent/total_effective):.1f}%" if total_effective else "0%",
            ),
        )
    else:
        render_table(
            "By category",
            ["category", "budget", "spent", "remaining", "% used"],
            table_rows,
            footer=(
                "TOTAL",
                fmt_money(total_effective),
                fmt_money(total_spent),
                fmt_money(total_effective - total_spent),
                f"{(100*total_spent/total_effective):.1f}%" if total_effective else "0%",
            ),
        )

    return 0


def cmd_budget_status(args: argparse.Namespace, config: Config) -> int:
    from ..budget import load_budgets
    from ..rollover import load_rollover_config

    requested_owner: str | None = getattr(args, "owner", None)
    force_cycle: bool = getattr(args, "cycle", False)

    budgets_raw, default_period, owner_periods = load_budgets()
    if not budgets_raw:
        warn("No budgets defined. Edit config/budgets.json.")
        return 1

    txns = _load_categorised_or_warn()
    if txns is None:
        return 1

    rollover_cfg = load_rollover_config()

    # When a specific owner is requested, render only that one.
    # When no owner is given, render all known owners in canonical order.
    owners = [requested_owner] if requested_owner else get_all_owners()

    rc = 0
    for owner in owners:
        result = _render_budget_for_owner(
            txns,
            budgets_raw,
            owner_periods,
            default_period,
            rollover_cfg,
            owner,
            force_cycle=force_cycle,
        )
        if result != 0:
            rc = result

    return rc
