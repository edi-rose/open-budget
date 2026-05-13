"""CLI commands: budget."""

from __future__ import annotations

import argparse

from ..config import Config
from ..reporters import console, fmt_money, info, print_kv, render_table, warn
from .spend import _load_categorised_or_warn


def cmd_budget_status(args: argparse.Namespace, config: Config) -> int:
    from ..budget import (
        calendar_period_progress,
        cycle_period_progress_from_dates,
        default_period_value,
        load_budgets,
        status_for_period,
    )
    from ..rollover import (
        check_condition,
        compute_rollover_balances,
        effective_budgets_with_rollover,
        load_rollover_config,
        prior_completed_cycle,
    )

    budgets, default_period = load_budgets()
    if not budgets:
        warn("No budgets defined. Edit config/budgets.json.")
        return 1

    period = "cycle" if args.cycle else default_period

    txns = _load_categorised_or_warn()
    if txns is None:
        return 1

    if period == "cycle":
        from ..spending import current_pay_cycle_from_data, pay_cycle_bounds
        period_value = current_pay_cycle_from_data(txns) or default_period_value(period)
        start, end = pay_cycle_bounds(txns, period_value)
        progress = cycle_period_progress_from_dates(start, end, period_value)
    else:
        period_value = default_period_value(period)
        progress = calendar_period_progress(period_value)

    # ------------------------------------------------------------------
    # Rollover (optional — only active when config/rollover.json exists)
    # ------------------------------------------------------------------
    rollover_cfg = load_rollover_config()
    rollover_balances: dict[str, float] = {}
    condition_met = True
    condition_reason = ""
    effective_budgets = dict(budgets)   # start with base budgets

    if rollover_cfg and rollover_cfg.categories:
        base_budgets_plain = {k: v for k, v in budgets.items() if ":" not in k}
        rollover_balances = compute_rollover_balances(
            txns, base_budgets_plain, rollover_cfg, period_value
        )
        prior = prior_completed_cycle(txns, period_value)
        condition_met, condition_reason = check_condition(
            txns, base_budgets_plain, prior, rollover_cfg
        )
        effective_budgets = effective_budgets_with_rollover(
            base_budgets_plain, rollover_balances, condition_met
        )

    # ------------------------------------------------------------------
    # Status rows (use effective budgets so over/under reflects rollover)
    # ------------------------------------------------------------------
    rows = status_for_period(txns, effective_budgets, period=period, period_value=period_value)

    # ------------------------------------------------------------------
    # Render
    # ------------------------------------------------------------------
    print_kv(
        f"Budget — {period} {period_value} "
        f"(day {progress['days_elapsed']} of {progress['days_in_period']}, "
        f"{progress['pct_elapsed']}% through)",
        {"window": f"{progress['start']} → {progress['end']}"},
    )

    # Rollover condition banner (only shown when rollover is configured)
    if rollover_cfg and rollover_cfg.categories:
        any_balance = any(v > 0 for v in rollover_balances.values())
        if condition_met:
            status_icon = "[green]✓[/green]"
            status_msg = "condition met — rollover applied" if any_balance else "no rollover balance yet"
        else:
            status_icon = "[yellow]✗[/yellow]"
            status_msg = f"[yellow]rollover frozen[/yellow] — {condition_reason}"
        info(f"  Rollover {status_icon}  {status_msg}")

    # Build table — add a rollover column when there is any balance to show
    show_rollover_col = bool(rollover_cfg and any(v > 0 for v in rollover_balances.values()))

    table_rows = []
    total_base = total_effective = total_spent = 0.0

    for r in rows:
        # r.budget is already the effective budget (base + rollover if condition met)
        base_amount = budgets.get(r.category, r.budget)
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
                fmt_money(r.budget),         # effective (base + rollover)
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
