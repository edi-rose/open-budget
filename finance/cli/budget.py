"""CLI commands: budget."""

from __future__ import annotations

import argparse

from ..config import Config
from ..reporters import fmt_money, print_kv, render_table, warn
from .spend import _load_categorised_or_warn


def cmd_budget_status(args: argparse.Namespace, config: Config) -> int:
    from ..budget import (
        calendar_period_progress,
        cycle_period_progress_from_dates,
        default_period_value,
        load_budgets,
        status_for_period,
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

    rows = status_for_period(txns, budgets, period=period, period_value=period_value)

    print_kv(
        f"Budget — {period} {period_value} (day {progress['days_elapsed']} of {progress['days_in_period']}, {progress['pct_elapsed']}% through)",
        {"window": f"{progress['start']} → {progress['end']}"},
    )

    table_rows = []
    total_budget = total_spent = 0.0
    for r in rows:
        flag = ""
        if r.budget > 0 and r.pct_used > 100:
            flag = " [red]over[/red]"
        elif r.budget > 0 and r.pct_used > progress["pct_elapsed"] + 10:
            flag = " [yellow]ahead[/yellow]"
        table_rows.append((
            r.category,
            fmt_money(r.budget),
            fmt_money(r.spent),
            fmt_money(r.remaining),
            f"{r.pct_used}%{flag}",
        ))
        total_budget += r.budget
        total_spent += r.spent

    render_table(
        "By category",
        ["category", "budget", "spent", "remaining", "% used"],
        table_rows,
        footer=("TOTAL", fmt_money(total_budget), fmt_money(total_spent),
                fmt_money(total_budget - total_spent),
                f"{(100*total_spent/total_budget):.1f}%" if total_budget else "0%"),
    )
    return 0
