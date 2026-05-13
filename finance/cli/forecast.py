"""CLI command: forecast — project net worth forward by scenario."""

from __future__ import annotations

import argparse
import json

from ..config import Config
from ..reporters import fmt_money, info, print_kv, render_table, warn


def cmd_forecast(args: argparse.Namespace, config: Config) -> int:
    """Project net worth forward using historical savings rate and bucket growth."""
    from ..config import CONFIG_DIR
    from ..forecast import (
        allocation_breakdown,
        classify_balances,
        derive_savings_rate,
        load_forecast_config,
        milestone_table,
        projection_scenarios,
    )
    from ..store import load_all_balance_snapshots, load_categorised

    # ---- load data ----------------------------------------------------------
    txns = load_categorised()
    if not txns:
        warn("No categorised transactions. Run `finance sync && finance categorize` first.")
        return 1

    all_rows = load_all_balance_snapshots()
    if not all_rows:
        warn("No net-worth snapshots. Run `finance net-worth snapshot` first.")
        return 1

    # ---- forecast config (optional overrides) -------------------------------
    fc_config = load_forecast_config(CONFIG_DIR / "forecast.json")
    rate_overrides: dict | None = fc_config.get("rates")
    contrib_overrides: dict | None = None
    raw_contribs = fc_config.get("fixed_contributions")
    if isinstance(raw_contribs, dict):
        contrib_overrides = {k: float(v) for k, v in raw_contribs.items()}

    # ---- CLI overrides ------------------------------------------------------
    owner = getattr(args, "owner", None)
    years = getattr(args, "years", 30)
    cycles = getattr(args, "cycles", 2)
    output_format = getattr(args, "output_format", "table")

    # ---- savings rate -------------------------------------------------------
    savings = derive_savings_rate(txns, cycles=cycles, owner=owner)
    monthly_savings = savings["avg_net"]

    if monthly_savings <= 0:
        warn(
            f"Average monthly net savings is {fmt_money(monthly_savings)} — "
            "projections assume $0 contributions."
        )
        monthly_savings = 0.0

    # ---- current balances ---------------------------------------------------
    balances = classify_balances(all_rows)

    # ---- debt paydown schedule (optional — improves liability projection) ----
    _debt_sched = None
    try:
        from ..debt import debt_paydown_schedule, load_debts
        _debts_fc = load_debts()
        if _debts_fc:
            _latest_fc = all_rows[-1] if all_rows else []
            _debt_sched = debt_paydown_schedule(_debts_fc, years * 12, _latest_fc)
    except Exception:
        pass

    # ---- compute scenarios --------------------------------------------------
    scenarios = projection_scenarios(
        balances,
        monthly_savings,
        years=years,
        rates=rate_overrides,
        contributions=contrib_overrides,
        debt_schedule=_debt_sched,
    )
    milestones = milestone_table(scenarios)

    # ---- output: JSON -------------------------------------------------------
    if output_format == "json":
        out = {
            "savings_rate": savings,
            "balances": balances,
            "milestones": milestones,
            "scenarios": {
                s: [
                    {"month": r["month"], "net_worth": r["net_worth"]}
                    for r in series
                    if r["month"] % 12 == 0  # yearly points only
                ]
                for s, series in scenarios.items()
            },
        }
        print(json.dumps(out, indent=2))
        return 0

    # ---- output: table ------------------------------------------------------
    allocation = allocation_breakdown(monthly_savings, contrib_overrides)

    # Savings summary
    print_kv(f"Savings rate (last {savings['cycles_used']} cycles)", {
        "avg income":  f"{fmt_money(savings['avg_income'])} / cycle",
        "avg spend":   f"{fmt_money(savings['avg_spend'])} / cycle",
        "net savings": f"{fmt_money(savings['avg_net'])} / cycle",
    })

    # Allocation breakdown line
    alloc_parts = "   ".join(
        f"{k.replace('_', ' ').title()} {fmt_money(v)}"
        for k, v in allocation.items()
        if v > 0
    )
    info(f"  → {alloc_parts}")
    info("")

    # Current position
    snapshot_date = max(r.get("date", "") for r in all_rows)
    current_nw = sum(v for k, v in balances.items() if k != "liability") + balances.get("liability", 0.0)
    pos_items = {k.replace("_", " ").title(): fmt_money(v) for k, v in balances.items() if v != 0}
    pos_items["net worth"] = fmt_money(current_nw)
    print_kv(f"Current position ({snapshot_date})", pos_items)
    info("")

    # Milestone table
    render_table(
        f"Net worth projection — {years} years",
        ["year", "conservative", "moderate", "aggressive"],
        [
            (
                str(r["year"]),
                fmt_money(r.get("conservative", 0)),
                fmt_money(r.get("moderate", 0)),
                fmt_money(r.get("aggressive", 0)),
            )
            for r in milestones
        ],
    )

    return 0
