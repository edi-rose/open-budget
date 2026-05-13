"""CLI command: report — produce a self-contained HTML finance report."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path

from ..config import Config
from ..reporters import console, error, info, warn


def cmd_report(args: argparse.Namespace, config: Config) -> int:
    from ..budget import (
        calendar_period_progress,
        cycle_period_progress_from_dates,
        default_period_value,
        load_budgets,
        status_for_period,
    )
    from ..report_html import build_report
    from ..spending import (
        current_pay_cycle_from_data,
        filter_by_pay_cycle,
        pay_cycle_bounds,
        period_summary,
        trend_by_category,
    )
    from ..store import load_categorised

    # ---- transactions -------------------------------------------------------
    txns = load_categorised()
    if not txns:
        error("No categorised data. Run `finance sync && finance categorize` first.")
        return 1

    # ---- period selection ---------------------------------------------------
    if getattr(args, "cycle_label", None):
        period_value = args.cycle_label
        period = "cycle"
    elif getattr(args, "month", None):
        period_value = args.month
        period = "calendar"
    else:
        # Default: most recent pay cycle
        period_value = current_pay_cycle_from_data(txns) or default_period_value("cycle")
        period = "cycle"

    # ---- slice + summary ----------------------------------------------------
    if period == "cycle":
        slice_ = filter_by_pay_cycle(txns, period_value)
        start, end = pay_cycle_bounds(txns, period_value)
        progress = cycle_period_progress_from_dates(start, end, period_value)
        period_label = f"Cycle {period_value}"
    else:
        from ..spending import filter_by_calendar_month
        slice_ = filter_by_calendar_month(txns, period_value)
        progress = calendar_period_progress(period_value)
        period_label = f"Month {period_value}"

    if not slice_:
        warn(f"No transactions found for {period_label}. Check your data is synced and categorised.")
        return 1

    summary = period_summary(slice_)

    # ---- budget rows --------------------------------------------------------
    budgets, default_period = load_budgets()
    budget_rows = status_for_period(
        txns, budgets, period=period, period_value=period_value
    ) if budgets else []

    # ---- trend --------------------------------------------------------------
    trend = trend_by_category(txns, months=6, period="cycle", top_level_only=True)

    # ---- forecast (optional) ------------------------------------------------
    forecast_data: dict | None = None
    if not getattr(args, "no_forecast", False):
        try:
            from ..config import CONFIG_DIR
            from ..forecast import (
                classify_balances,
                derive_savings_rate,
                load_forecast_config,
                milestone_table,
                projection_scenarios,
            )
            from ..store import load_all_balance_snapshots

            fc_config = load_forecast_config(CONFIG_DIR / "forecast.json")
            rate_overrides = fc_config.get("rates")
            contrib_overrides = None
            raw_c = fc_config.get("fixed_contributions")
            if isinstance(raw_c, dict):
                contrib_overrides = {k: float(v) for k, v in raw_c.items()}
            cycles = int(fc_config.get("cycles_for_savings_rate", 2))

            all_rows = load_all_balance_snapshots()
            if all_rows:
                savings = derive_savings_rate(txns, cycles=cycles)
                balances = classify_balances(all_rows)
                # Build debt paydown schedule so the projection shows declining
                # liabilities rather than a static debt figure.
                _debt_sched = None
                try:
                    from ..debt import load_debts, debt_paydown_schedule
                    _debts_fc = load_debts()
                    if _debts_fc:
                        _latest_fc = all_rows[-1] if all_rows else []
                        _debt_sched = debt_paydown_schedule(_debts_fc, 30 * 12, _latest_fc)
                except Exception:
                    pass
                scenarios = projection_scenarios(
                    balances,
                    max(0.0, savings["avg_net"]),
                    years=30,
                    rates=rate_overrides,
                    contributions=contrib_overrides,
                    debt_schedule=_debt_sched,
                )
                milestones = milestone_table(scenarios)
                forecast_data = {
                    "savings_rate": savings,
                    "milestones": milestones,
                    "scenarios": {
                        s: [
                            {"month": r["month"], "net_worth": r["net_worth"]}
                            for r in series
                            if r["month"] % 12 == 0
                        ]
                        for s, series in scenarios.items()
                    },
                }
        except Exception as exc:
            warn(f"Forecast skipped: {exc}")

    # ---- goals (optional) ---------------------------------------------------
    goal_statuses = None
    goal_snapshots: list = []
    try:
        from ..goals import load_goals, status_for_goals
        from ..store import load_all_balance_snapshots as _load_snaps
        goals = load_goals()
        if goals:
            goal_snapshots = _load_snaps()
            goal_statuses = status_for_goals(goals, goal_snapshots)
    except Exception as exc:
        warn(f"Goals skipped: {exc}")

    # ---- debt (always included — empty state shows placeholder) -------------
    debt_summary_data: dict = {"has_debts": False}
    try:
        from ..debt import (
            debt_summary as _debt_summary,
            load_debt_payments_map,
            load_debts,
        )
        from ..store import load_all_balance_snapshots as _load_snaps2
        _debts = load_debts()
        _debt_map = load_debt_payments_map()
        _all_snaps = _load_snaps2()
        _latest_snap = _all_snaps[-1] if _all_snaps else []
        # Use cycle bounds computed above for paid-this-cycle
        _c_start = progress.get("start", "")
        _c_end = progress.get("end", "")
        debt_summary_data = _debt_summary(
            _debts,
            _latest_snap,
            txns,
            _debt_map,
            cycle_start=_c_start,
            cycle_end=_c_end,
        )
    except Exception as exc:
        warn(f"Debt section skipped: {exc}")

    # ---- render -------------------------------------------------------------
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    html = build_report(
        period_label=period_label,
        generated_at=generated_at,
        summary=summary,
        progress=progress,
        budget_rows=budget_rows,
        trend=trend,
        forecast=forecast_data,
        goal_statuses=goal_statuses,
        goal_snapshots=goal_snapshots,
        debt_summary_data=debt_summary_data,
    )

    # ---- output -------------------------------------------------------------
    from ..config import PROJECT_ROOT
    out_path_str = getattr(args, "output", None)
    if out_path_str:
        out_path = Path(out_path_str)
    else:
        out_path = PROJECT_ROOT / "report.html"

    out_path.write_text(html, encoding="utf-8")
    info(f"Report written to {out_path}")

    # Offer to open in browser
    if not getattr(args, "no_open", False):
        import subprocess  # noqa: E401
        import sys
        try:
            if sys.platform == "darwin":
                subprocess.run(["open", str(out_path)], check=False)
            elif sys.platform.startswith("linux"):
                subprocess.run(["xdg-open", str(out_path)], check=False)
        except Exception:
            pass  # silently skip if open fails

    console.print("[dim]Tip: pass [bold]--no-open[/bold] to skip auto-opening the browser.[/dim]")
    return 0
