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
        derive_savings_rate_by_bucket,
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

    # Filter balance rows by owner when requested (transactions are filtered
    # below via derive_savings_rate(owner=owner)).
    owner = getattr(args, "owner", None)
    if owner:
        all_rows = [r for r in all_rows if r.get("owner") == owner]
        if not all_rows:
            warn(f"No net-worth snapshot data for owner '{owner}'.")
            return 1

    # ---- forecast config (optional overrides) -------------------------------
    fc_config = load_forecast_config(CONFIG_DIR / "forecast.json")
    rate_overrides: dict | None = fc_config.get("rates")

    # Resolve per-owner contributions first; fall back to fixed_contributions.
    contrib_overrides: dict | None = None
    if owner:
        by_owner = fc_config.get("contributions_by_owner", {})
        raw_contribs = by_owner.get(owner)
    else:
        raw_contribs = None
    if raw_contribs is None:
        raw_contribs = fc_config.get("fixed_contributions")
    if isinstance(raw_contribs, dict):
        contrib_overrides = {k: float(v) for k, v in raw_contribs.items() if not k.startswith("_")}

    # ---- CLI overrides ------------------------------------------------------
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

    # Per-bucket breakdown using the bucket system (Phase 3.5)
    from ..net_worth import load_manual_contributions as _load_ledger
    _ledger = _load_ledger()
    bucket_rates = derive_savings_rate_by_bucket(
        txns, _ledger, cycles=cycles, owner=owner
    )

    # ---- current balances ---------------------------------------------------
    balances = classify_balances(all_rows)

    # ---- debt paydown schedule (optional — improves liability projection) ----
    _debt_sched = None
    try:
        from ..debt import debt_paydown_schedule, load_debts
        _debts_fc = load_debts()
        if _debts_fc:
            # Pass the full set of rows for the latest snapshot date so that
            # resolve_current_balance can look up live Akahu balances by name.
            # (Previously all_rows[-1] was passed — a single dict — which caused
            # resolve_current_balance to iterate over string keys and raise
            # AttributeError, silently falling back to static debt balances.)
            latest_date = max(r.get("date", "") for r in all_rows) if all_rows else ""
            _latest_snapshot = [r for r in all_rows if r.get("date") == latest_date]
            _debt_sched = debt_paydown_schedule(_debts_fc, years * 12, _latest_snapshot)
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

    # Per-bucket breakdown (data-driven, Phase 3.5)
    if bucket_rates["by_bucket"]:
        render_table(
            f"Avg contributions by bucket (last {bucket_rates['cycles_used']} cycles)",
            ["bucket", "avg / cycle"],
            [
                (bid.replace("_", " ").title(), fmt_money(avg))
                for bid, avg in sorted(
                    bucket_rates["by_bucket"].items(),
                    key=lambda kv: -kv[1],
                )
            ],
            footer=[("Total", fmt_money(bucket_rates["total"]))],
        )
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
