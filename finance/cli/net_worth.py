"""CLI commands: net-worth."""

from __future__ import annotations

import argparse

from ..config import Config
from ..reporters import error, fmt_money, info, print_kv, render_table, warn


def _filter_rows_by_owner(
    rows: list[dict],
    owner: str | None,
) -> list[dict]:
    """Return only rows matching *owner* when set; return all rows otherwise."""
    if not owner:
        return rows
    return [r for r in rows if r.get("owner") == owner]


def cmd_net_worth(args: argparse.Namespace, config: Config) -> int:
    """Show latest net worth snapshot."""
    from ..net_worth import load_snapshot_series
    from ..store import load_all_balance_snapshots

    owner: str | None = getattr(args, "owner", None)

    all_rows = load_all_balance_snapshots()
    if not all_rows:
        warn("No snapshots yet. Run `finance net-worth snapshot` to record your first one.")
        return 1

    filtered = _filter_rows_by_owner(all_rows, owner)
    if not filtered:
        warn(f"No snapshot data for owner '{owner}'.")
        return 1

    series = load_snapshot_series(filtered)
    latest = series[-1]

    owner_tag = f" [{owner}]" if owner else ""
    print_kv(f"Net worth{owner_tag} — {latest['date']}", {
        "assets":      fmt_money(latest["total_assets"]),
        "liabilities": fmt_money(latest["total_liabilities"]),
        "net worth":   fmt_money(latest["net_worth"]),
    })
    render_table(
        "By type",
        ["type", "balance"],
        [(t, fmt_money(b)) for t, b in sorted(latest["by_type"].items())],
    )

    date_rows = [r for r in filtered if r.get("date") == latest["date"]]
    render_table(
        "Account detail",
        ["account", "type", "owner", "balance", "source"],
        [(r["name"][:45], r["type"], r.get("owner", ""), fmt_money(r["balance"]), r["source"])
         for r in sorted(date_rows, key=lambda r: -r.get("balance", 0))],
    )
    return 0


def cmd_net_worth_snapshot(args: argparse.Namespace, config: Config) -> int:
    """Interactively record a net worth snapshot."""
    from datetime import date as date_type
    from datetime import datetime

    from ..net_worth import (
        build_snapshot,
        load_manual_accounts,
        net_worth_totals,
        update_manual_last_value,
    )
    from ..reporters import console
    from ..store import ensure_dirs, load_accounts, save_balance_snapshot

    ensure_dirs()
    akahu_accounts = load_accounts()
    if not akahu_accounts:
        warn("No account data. Run `finance sync` first.")
        return 1

    manual_accounts = load_manual_accounts()
    if not manual_accounts:
        warn("No manual accounts defined. Edit config/manual_balances.json.")

    if args.date:
        try:
            snapshot_date = datetime.strptime(args.date, "%Y-%m-%d").date()
        except ValueError:
            error(f"Invalid date format: {args.date!r}. Use YYYY-MM-DD.")
            return 1
    else:
        snapshot_date = date_type.today()

    info(f"\n[bold]Recording net worth snapshot — {snapshot_date.isoformat()}[/bold]")

    info("\n[cyan]Akahu accounts (from last sync):[/cyan]")
    for acc in akahu_accounts:
        info(f"  {acc.get('display_name','?'):<40} {fmt_money(acc.get('balance', 0))}")

    manual_values: dict[str, float] = {}
    if manual_accounts:
        info("\n[cyan]Manual accounts (enter current balance):[/cyan]")
        for acc in manual_accounts:
            name = acc["name"]
            last = acc.get("last_value")
            hint = f"last: {fmt_money(last)}" if last is not None else "no previous value"
            prompt = f"  {name} ({hint}): $"
            while True:
                try:
                    raw = console.input(prompt).strip()
                    if raw == "" and last is not None:
                        manual_values[name] = float(last)
                        info(f"    → using last value {fmt_money(float(last))}")
                        break
                    val = float(raw.replace(",", "").replace("$", ""))
                    manual_values[name] = val
                    break
                except ValueError:
                    warn("Please enter a number (or press Enter to keep last value).")

    snapshot = build_snapshot(akahu_accounts, manual_values, manual_accounts, snapshot_date)
    save_balance_snapshot(snapshot_date, snapshot)

    for name, val in manual_values.items():
        update_manual_last_value(name, val)

    totals = net_worth_totals(snapshot)
    info("")
    print_kv("Net worth recorded", {
        "date":        totals["date"],
        "assets":      fmt_money(totals["total_assets"]),
        "liabilities": fmt_money(totals["total_liabilities"]),
        "net worth":   fmt_money(totals["net_worth"]),
    })
    return 0


def cmd_net_worth_trend(args: argparse.Namespace, config: Config) -> int:
    """Show net worth over time from all saved snapshots."""
    from ..net_worth import load_snapshot_series
    from ..store import load_all_balance_snapshots

    owner: str | None = getattr(args, "owner", None)

    all_rows = load_all_balance_snapshots()
    if not all_rows:
        warn("No snapshots yet. Run `finance net-worth snapshot` to record your first one.")
        return 1

    filtered = _filter_rows_by_owner(all_rows, owner)
    if not filtered:
        warn(f"No snapshot data for owner '{owner}'.")
        return 1

    series = load_snapshot_series(filtered)
    if len(series) < 2:
        info("Only one snapshot so far — record more over time to see a trend.")

    all_types = sorted({t for s in series for t in s["by_type"]})
    owner_tag = f" [{owner}]" if owner else ""

    columns = ["date", *all_types, "net worth"]
    rows = []
    prev_nw = None
    for s in series:
        delta = ""
        if prev_nw is not None:
            diff = s["net_worth"] - prev_nw
            color = "green" if diff >= 0 else "red"
            delta = f" [[{color}]{'+' if diff >= 0 else ''}{fmt_money(diff)}[/{color}]]"
        row = [s["date"]]
        row += [fmt_money(s["by_type"].get(t, 0.0)) for t in all_types]
        row += [f"{fmt_money(s['net_worth'])}{delta}"]
        rows.append(row)
        prev_nw = s["net_worth"]

    render_table(f"Net worth over time{owner_tag}", columns, rows)
    return 0
