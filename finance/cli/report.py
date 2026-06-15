"""CLI command: report — produce a self-contained HTML finance report."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import Config
from ..reporters import console, error, info, warn


def cmd_report(args: argparse.Namespace, config: Config) -> int:
    from ..budget import (
        calendar_period_progress,
        cycle_period_progress_from_dates,
        default_period_value,
        load_budgets,
        period_for_owner,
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
    budgets, default_period, owner_periods = load_budgets()
    report_owner: str | None = getattr(args, "owner", None)
    budget_period = period_for_owner(report_owner, default_period, owner_periods)
    budget_rows = status_for_period(
        txns, budgets, period=budget_period, period_value=period_value, owner=report_owner or ""
    ) if budgets else []

    # ---- trend --------------------------------------------------------------
    trend = trend_by_category(txns, months=6, period="cycle", top_level_only=True)

    # ---- forecast (optional) ------------------------------------------------
    forecast_data: dict[str, Any] | None = None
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
                    from ..debt import debt_paydown_schedule, load_debts
                    _debts_fc = load_debts()
                    if _debts_fc:
                        _latest_fc = all_rows[-1] if all_rows else []
                        _debt_sched = debt_paydown_schedule(_debts_fc, 30 * 12, _latest_fc)  # type: ignore[arg-type]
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

    # ---- goals — bucket-based (Phase 3.4+) with legacy fallback -------------
    goal_statuses = None
    goal_snapshots: list[Any] = []
    bucket_goal_statuses: list[dict[str, Any]] = []  # from savings.bucket_progress
    try:
        from ..store import load_all_balance_snapshots as _load_snaps
        goal_snapshots = _load_snaps()

        # Primary: bucket progress (authoritative source)
        from ..buckets import load_buckets as _load_buckets
        from ..savings import bucket_progress as _bucket_progress
        _bkts = _load_buckets()
        bucket_goal_statuses = [
            _bucket_progress(b, goal_snapshots)
            for b in _bkts
            if b.target is not None
        ]

        # Legacy fallback: goals.json (kept until file is removed)
        from ..goals import load_goals, status_for_goals
        goals = load_goals()
        if goals:
            goal_statuses = status_for_goals(goals, goal_snapshots)
    except Exception as exc:
        warn(f"Goals skipped: {exc}")

    # ---- savings reconciliation (optional — requires snapshots) -------------
    reconcile_rows: list[dict[str, Any]] = []
    try:
        from ..buckets import load_buckets as _load_bkts2
        from ..config import load_account_map
        from ..net_worth import load_manual_accounts, load_manual_contributions
        from ..savings import build_account_to_bucket
        from ..savings import reconcile_with_snapshots as _reconcile

        _r_bkts = _load_bkts2()
        _r_ledger = load_manual_contributions()
        # Normalise to v2 format expected by savings module
        _r_ledger = [e for e in _r_ledger if "buckets" in e] if _r_ledger else []
        _r_acct_map = load_account_map()
        _r_manual = load_manual_accounts()
        _r_a2b = build_account_to_bucket(_r_bkts, _r_acct_map, _r_manual)
        _r_from = progress.get("start", "")
        _r_to = progress.get("end", "")
        if _r_from and _r_to and goal_snapshots:
            for _rb in _r_bkts:
                _rr = _reconcile(
                    txns, _r_ledger, _rb, goal_snapshots,
                    from_date=_r_from, to_date=_r_to,
                    account_to_bucket=_r_a2b,
                )
                if _rr["snapshot_start"] is not None or _rr["snapshot_end"] is not None:
                    _rr["bucket_name"] = _rb.name
                    reconcile_rows.append(_rr)
    except Exception as exc:
        warn(f"Savings reconciliation skipped: {exc}")

    # ---- debt (always included — empty state shows placeholder) -------------
    debt_summary_data: dict[str, Any] = {"has_debts": False}
    try:
        from ..debt import (
            debt_summary as _debt_summary,
        )
        from ..debt import (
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
            _latest_snap,  # type: ignore[arg-type]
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
        bucket_goal_statuses=bucket_goal_statuses if bucket_goal_statuses else None,
        reconcile_rows=reconcile_rows if reconcile_rows else None,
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
