"""CLI commands: savings tracking.

Commands
--------
    finance savings                          Current pay cycle inflows per bucket
    finance savings cycle <YYYY-MM>          Specific pay cycle
    finance savings trend [--months N]       Per-bucket × per-cycle matrix
    finance savings bucket <id-or-name>      Drilldown for one bucket
    finance savings reconcile [--months N]   Snapshot-delta gap report
    finance savings goals                    Goal-progress lens (buckets with targets)
"""

from __future__ import annotations

import argparse
from typing import Any

from ..reporters import console, fmt_money, info, render_table, warn

# ---------------------------------------------------------------------------
# Shared loader helpers
# ---------------------------------------------------------------------------


def _load_savings_context(require_txns: bool = True) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[Any],
    dict[str, str],
    list[dict[str, Any]],
]:
    """Load all dependencies for savings commands.

    Returns (txns, ledger, buckets, account_to_bucket, snapshots) or raises
    SystemExit after printing a helpful warning.
    """
    from ..buckets import load_buckets
    from ..config import load_account_map
    from ..net_worth import load_manual_accounts, load_manual_contributions
    from ..savings import build_account_to_bucket
    from ..store import load_all_balance_snapshots, load_categorised

    txns: list[dict[str, Any]] = []
    if require_txns:
        txns = load_categorised() or []
        if not txns:
            warn("No categorised data. Run `finance sync && finance categorize` first.")

    # Load manual contributions ledger (schema v1 format; will be v2 post-Phase 3.1)
    raw_ledger = load_manual_contributions()
    # Normalise v1 ledger to the shape savings.py expects
    ledger = _normalise_ledger_v1(raw_ledger)

    buckets = load_buckets()
    account_map = load_account_map()
    manual_accounts = load_manual_accounts()
    account_to_bucket = build_account_to_bucket(buckets, account_map, manual_accounts)
    snapshots = load_all_balance_snapshots()

    return txns, ledger, buckets, account_to_bucket, snapshots


def _normalise_ledger_v1(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert v1 manual_contributions.json to the savings-module ledger format.

    V1 shape::

        {"cycle_start": "2026-04-20", "cycle_end": "2026-05-19",
         "Simplicity — Edi's Kiwisaver": 331.50, ...}

    V2 shape expected by savings.py::

        {"cycle_start": "2026-04-20", "cycle_end": "2026-05-19",
         "cycle": "2026-05", "owner": "edi",
         "buckets": {"edi_retirement": 331.50}}

    Until Phase 3.1 migrates the file to v2, we skip v1 entries (they don't
    have bucket-keyed data).  The savings functions still work via Tier 1/2
    transactions; ledger is only additive.
    """
    result = []
    for entry in raw:
        if "_comment" in entry and len(entry) == 1:
            continue
        # If the entry already has a "buckets" key, it's v2 — pass through.
        if "buckets" in entry:
            result.append(entry)
        # V1 entries: skip for now (Phase 3.1 will migrate and map to bucket ids)
    return result


# ---------------------------------------------------------------------------
# Render helpers
# ---------------------------------------------------------------------------


def _render_cycle_breakdown(breakdown: dict[str, Any], verbose: bool = False) -> None:
    """Render a cycle_savings_breakdown() result as a Rich table."""
    cycle = breakdown["cycle"]
    owner = breakdown["owner"]
    owner_tag = f" [{owner}]" if owner else ""
    grand = breakdown["grand_total"]

    rows = []
    for bucket_id, b in breakdown["buckets"].items():
        total = b["total"]
        if total == 0.0 and not verbose:
            continue
        ledger_note = f"  (ledger: {fmt_money(b['ledger'])})" if b["ledger"] else ""
        rows.append((
            b["name"],
            fmt_money(total) + ledger_note,
            str(b["count"]),
        ))

    if not rows:
        info(f"[dim]No savings recorded for cycle {cycle}{owner_tag}.[/dim]")
        return

    render_table(
        f"Savings — cycle {cycle}{owner_tag}",
        ["bucket", "total", "txns"],
        rows,
        footer=[("Total", fmt_money(grand), "")],
    )


def _render_trend(trend: dict[str, Any]) -> None:
    """Render a savings_trend() result as a Rich table."""
    cycles = trend["cycles"]
    owner = trend["owner"]
    owner_tag = f" [{owner}]" if owner else ""

    if not cycles:
        info("[dim]No pay-cycle data found.[/dim]")
        return

    columns = ["bucket"] + cycles + ["total"]
    rows = []
    for row in trend["rows"]:
        if row["total"] == 0.0:
            continue
        cells = [row["bucket_name"]]
        for c in cycles:
            cells.append(fmt_money(row.get(c, 0.0)))
        cells.append(fmt_money(row["total"]))
        rows.append(tuple(cells))

    if not rows:
        info("[dim]No savings data in the selected window.[/dim]")
        return

    render_table(f"Savings trend{owner_tag}", columns, rows)


def _render_bucket_drilldown(bucket: Any, inflows: dict[str, Any], progress: dict[str, Any]) -> None:
    """Render detailed view for a single bucket."""
    from ..reporters import console as con

    con.print(f"\n[bold cyan]{bucket.name}[/bold cyan]  [dim]{bucket.id}[/dim]")

    # Goal progress bar (if target set)
    if progress["target"]:
        pct = progress["pct"]
        bar_w = 24
        filled = round(pct / 100 * bar_w)
        bar = "█" * filled + "░" * (bar_w - filled)
        colour = "green" if progress["complete"] else "cyan"
        con.print(
            f"  [{colour}]{bar}[/{colour}]  "
            f"[bold]{pct:.0f}%[/bold]  "
            f"{fmt_money(progress['current'])} / {fmt_money(progress['target'])}"
        )
        if progress["remaining"]:
            con.print(f"  Remaining: {fmt_money(progress['remaining'])}")
        if progress["projected_completion"]:
            con.print(f"  Projected: {progress['projected_completion']}")
        if progress["deadline"]:
            con.print(f"  Deadline:  {progress['deadline']}")
    else:
        con.print(f"  Balance: {fmt_money(progress['current'])}")

    # Per-cycle breakdown
    by_cycle = inflows.get("by_cycle", {})
    if by_cycle:
        render_table(
            "Inflows by cycle",
            ["cycle", "amount"],
            [(c, fmt_money(v)) for c, v in sorted(by_cycle.items())],
        )

    # By owner
    by_owner = inflows.get("by_owner", {})
    if len(by_owner) > 1:
        render_table(
            "Inflows by owner",
            ["owner", "amount"],
            [(o, fmt_money(v)) for o, v in sorted(by_owner.items())],
        )

    # Recent transactions
    txns = inflows.get("txns", [])
    if txns:
        render_table(
            "Transactions",
            ["date", "cycle", "amount", "owner"],
            [(t["date"] or "—", t["cycle"] or "—",
              fmt_money(t["amount"]), t["owner"] or "—")
             for t in sorted(txns, key=lambda t: t.get("date") or "")],
        )


def _render_reconcile_row(r: dict[str, Any]) -> None:
    """Print one reconciliation row."""
    status = "✓" if r["gap"] is not None and abs(r["gap"]) < 0.50 else "⚠"
    if r["gap"] is None:
        status = "?"

    gap_str = fmt_money(r["gap"]) if r["gap"] is not None else "—"
    delta_str = fmt_money(r["snapshot_delta"]) if r["snapshot_delta"] is not None else "—"
    tracked_str = fmt_money(r["tracked_inflows"])

    colour = "green" if status == "✓" else ("yellow" if status == "?" else "red")
    console.print(
        f"  [{colour}]{status}[/{colour}]  "
        f"[bold]{r['bucket_name']:<28}[/bold]  "
        f"delta={delta_str:>10}  tracked={tracked_str:>10}  gap={gap_str:>10}"
    )
    if r.get("gap_note") and status != "✓":
        console.print(f"     [dim]{r['gap_note']}[/dim]")


def _render_goals(buckets: list[Any], snapshots: list[dict[str, Any]]) -> None:
    """Render goal progress for all buckets that have a target."""
    from ..savings import bucket_progress

    goal_buckets = [b for b in buckets if b.target is not None]
    if not goal_buckets:
        warn("No buckets have a target set. Edit config/buckets.json.")
        return

    rows = []
    for b in goal_buckets:
        p = bucket_progress(b, snapshots)
        pct = p["pct"]
        bar_w = 16
        filled = round(pct / 100 * bar_w)
        colour = "green" if p["complete"] else "cyan"
        bar = f"[{colour}]" + "█" * filled + "[/]" + "[dim]░[/dim]" * (bar_w - filled)

        deadline = p["deadline"] or "—"
        projected = p["projected_completion"] or "—"
        remaining = fmt_money(p["remaining"]) if not p["complete"] else "[green]done ✓[/green]"

        rows.append((
            b.name,
            bar + f"  [bold]{pct:.0f}%[/bold]",
            fmt_money(p["current"]),
            fmt_money(p["target"]) if p["target"] else "—",
            remaining,
            deadline,
            projected,
        ))

    render_table(
        "Savings goals",
        ["bucket", "progress", "current", "target", "remaining", "deadline", "projected"],
        rows,
    )


# ---------------------------------------------------------------------------
# Command functions
# ---------------------------------------------------------------------------


def cmd_savings(args: argparse.Namespace, _config: object) -> int:
    """Default: current pay cycle breakdown across all buckets."""
    from ..config import current_pay_cycle
    from ..savings import cycle_savings_breakdown
    from ..spending import current_pay_cycle_from_data

    txns, ledger, buckets, account_to_bucket, _ = _load_savings_context()
    owner: str | None = getattr(args, "owner", None)
    cycle = current_pay_cycle_from_data(txns, owner=owner) or current_pay_cycle()
    verbose: bool = getattr(args, "verbose", False)

    breakdown = cycle_savings_breakdown(txns, ledger, buckets, account_to_bucket, cycle, owner=owner)
    _render_cycle_breakdown(breakdown, verbose=verbose)
    return 0


def cmd_savings_cycle(args: argparse.Namespace, _config: object) -> int:
    """finance savings cycle <YYYY-MM>"""
    from ..savings import cycle_savings_breakdown

    txns, ledger, buckets, account_to_bucket, _ = _load_savings_context()
    owner: str | None = getattr(args, "owner", None)
    cycle: str = args.cycle
    verbose: bool = getattr(args, "verbose", False)

    breakdown = cycle_savings_breakdown(txns, ledger, buckets, account_to_bucket, cycle, owner=owner)
    _render_cycle_breakdown(breakdown, verbose=verbose)
    return 0


def cmd_savings_trend(args: argparse.Namespace, _config: object) -> int:
    """finance savings trend [--months N]"""
    from ..savings import savings_trend

    txns, ledger, buckets, account_to_bucket, _ = _load_savings_context()
    owner: str | None = getattr(args, "owner", None)
    months: int = getattr(args, "months", 6)

    trend = savings_trend(txns, ledger, buckets, account_to_bucket, months=months, owner=owner)
    _render_trend(trend)
    return 0


def cmd_savings_bucket(args: argparse.Namespace, _config: object) -> int:
    """finance savings bucket <id-or-name>  — drilldown for one bucket."""
    from ..savings import bucket_inflows, bucket_progress

    txns, ledger, buckets, account_to_bucket, snapshots = _load_savings_context()
    owner: str | None = getattr(args, "owner", None)
    query: str = args.name.lower()

    # Resolve by id or name (case-insensitive)
    matched = next(
        (b for b in buckets if b.id.lower() == query or b.name.lower() == query),
        None,
    )
    if not matched:
        warn(f"No bucket found matching {args.name!r}. "
             "Run `finance savings goals` or check config/buckets.json.")
        return 1

    inflows = bucket_inflows(txns, ledger, matched, account_to_bucket, owner=owner)
    progress = bucket_progress(matched, snapshots, owner=owner)
    _render_bucket_drilldown(matched, inflows, progress)
    return 0


def cmd_savings_reconcile(args: argparse.Namespace, _config: object) -> int:
    """finance savings reconcile — snapshot-delta vs tracked-inflows gap report."""

    from ..savings import reconcile_with_snapshots

    txns, ledger, buckets, account_to_bucket, snapshots = _load_savings_context(require_txns=False)
    owner: str | None = getattr(args, "owner", None)
    months: int = getattr(args, "months", 3)

    if not snapshots:
        warn("No balance snapshots found. Run `finance sync` or add manual snapshots.")
        return 1

    # Derive date range from snapshot dates: from first snapshot to most recent
    all_dates = sorted({r["date"] for r in snapshots})
    if len(all_dates) < 2:
        warn("Need at least two snapshot dates for reconciliation.")
        return 1

    # Use the last N month-end snapshots as to_date
    # For simplicity use the last `months` unique month ends
    month_ends = sorted({d[:7] for d in all_dates})[-months:]
    from_date = sorted(d for d in all_dates if d[:7] < month_ends[0])
    from_date = from_date[-1] if from_date else all_dates[0]

    to_date = sorted(d for d in all_dates if d[:7] == month_ends[-1])[-1]

    console.print(
        f"\n[bold]Savings reconciliation[/bold]  "
        f"[dim]{from_date} → {to_date}[/dim]"
    )
    if owner:
        console.print(f"[dim]Owner: {owner}[/dim]")
    console.print()

    any_row = False
    for b in buckets:
        r = reconcile_with_snapshots(
            txns, ledger, b, snapshots,
            from_date=from_date, to_date=to_date,
            owner=owner,
            account_to_bucket=account_to_bucket,
        )
        if r["snapshot_start"] is None and r["snapshot_end"] is None:
            continue  # no snapshot data for this bucket at all
        any_row = True
        r["bucket_name"] = b.name
        _render_reconcile_row(r)

    if not any_row:
        warn("No snapshot data matched any bucket. Check snapshot names match bucket accounts.")
    return 0


def cmd_savings_goals(args: argparse.Namespace, _config: object) -> int:
    """finance savings goals — goal-progress lens for all targeted buckets."""
    txns, ledger, buckets, account_to_bucket, snapshots = _load_savings_context(require_txns=False)
    _render_goals(buckets, snapshots)
    return 0


def cmd_savings_plan(args: argparse.Namespace, _config: object) -> int:
    """finance savings plan — forward-looking funding plan for all buckets.

    For each bucket shows the required monthly cadence to hit its target by its
    deadline (if set), the configured cadence, and whether contributions are on
    track.  Buckets without a target are listed with their configured cadence
    only so nothing is hidden.
    """
    from datetime import date as _date

    from ..savings import bucket_progress, savings_trend

    txns, ledger, buckets, account_to_bucket, snapshots = _load_savings_context(require_txns=False)
    owner: str | None = getattr(args, "owner", None)
    months: int = getattr(args, "months", 3)

    # Compute per-bucket recent average from trend data (last `months` cycles)
    trend_data: dict[str, float] = {}
    if txns:
        trend = savings_trend(
            txns, ledger, buckets, account_to_bucket, months=months, owner=owner
        )
        for cycle_info in trend.get("cycles", []):
            for bucket_id, b in cycle_info.get("buckets", {}).items():
                trend_data[bucket_id] = trend_data.get(bucket_id, 0.0) + b.get("total", 0.0)
        n_cycles = max(len(trend.get("cycles", [])), 1)
        trend_data = {k: round(v / n_cycles, 2) for k, v in trend_data.items()}

    today = _date.today()

    rows = []
    for b in buckets:
        if owner and b.owners and owner not in b.owners:
            continue

        p = bucket_progress(b, snapshots, owner=owner)
        current = p["current"]
        target = p["target"]
        complete = p["complete"]
        remaining = p["remaining"]

        # Months to deadline
        months_left: int | None = None
        if b.deadline:
            delta_months = (b.deadline.year - today.year) * 12 + (b.deadline.month - today.month)
            months_left = max(0, delta_months)

        # Required cadence per cycle to hit target on time
        required: float | None = None
        if target and remaining > 0 and months_left is not None and months_left > 0:
            required = round(remaining / months_left, 2)

        # Configured cadence (from buckets.json)
        configured = b.cadence_per_cycle

        # Recent actual average (from trend)
        actual_avg = trend_data.get(b.id)

        # Status determination
        if complete:
            status_str = "[green]done ✓[/green]"
        elif required is not None and configured is not None:
            if configured >= required:
                status_str = "[green]on track[/green]"
            else:
                gap = required - configured
                status_str = f"[red]behind[/red] [dim](need +{fmt_money(gap)}/mo)[/dim]"
        elif configured is not None and actual_avg is not None:
            status_str = "[cyan]tracking[/cyan]"
        else:
            status_str = "[dim]no target[/dim]" if target is None else "[yellow]no deadline[/yellow]"

        deadline_str = b.deadline.isoformat() if b.deadline else "—"
        target_str = fmt_money(target) if target else "—"
        current_str = fmt_money(current)
        remaining_str = fmt_money(remaining) if target and not complete else ("—" if not target else "[green]done ✓[/green]")
        months_left_str = str(months_left) if months_left is not None else "—"
        required_str = fmt_money(required) if required is not None else ("—" if not complete else "[green]—[/green]")
        configured_str = fmt_money(configured) if configured else "—"
        actual_str = fmt_money(actual_avg) if actual_avg else "—"

        rows.append((
            b.name,
            current_str,
            target_str,
            remaining_str,
            deadline_str,
            months_left_str,
            required_str,
            configured_str,
            actual_str,
            status_str,
        ))

    if not rows:
        warn("No buckets found. Check config/buckets.json.")
        return 1

    owner_tag = f" [{owner}]" if owner else ""
    render_table(
        f"Savings plan{owner_tag}  [dim](actuals avg last {months} cycles)[/dim]",
        ["bucket", "current", "target", "remaining", "deadline", "mo left",
         "need/mo", "set/mo", "avg/mo", "status"],
        rows,
    )
    console.print(
        "[dim]need/mo = required to hit target by deadline  |  "
        "set/mo = cadence_per_cycle from buckets.json  |  "
        f"avg/mo = actual average over last {months} pay cycles[/dim]\n"
    )
    return 0
