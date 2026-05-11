"""CLI commands: investments."""

from __future__ import annotations

import argparse

from ..config import Config
from ..reporters import console, fmt_money, render_table, warn


def cmd_investments(args: argparse.Namespace, config: Config) -> int:
    from ..net_worth import (
        contributions_by_account,
        find_snapshot_anchor,
        first_snapshot_by_account,
        ledger_total_for,
        load_contributions_map,
        load_manual_accounts,
        load_manual_contributions,
    )
    from ..store import load_accounts, load_all_balance_snapshots, load_categorised

    accounts = load_accounts()
    inv_types = {"INVESTMENT", "KIWISAVER"}
    inv_accounts = [a for a in accounts if a.get("type") in inv_types]

    # Append manual investment accounts (Squirrel, Whai Rawa, etc.)
    for m in load_manual_accounts():
        if m.get("type") in ("investments", "kiwisaver"):
            inv_accounts.append({
                "display_name": m["name"],
                "type": m.get("type", "investments").upper(),
                "balance": float(m.get("last_value") or 0),
                "currency": "NZD",
                "notes": m.get("notes", ""),
                "refreshed": None,
                "breakdown": None,
                "portfolio": None,
            })

    if not inv_accounts:
        warn("No investment accounts found. Run `finance sync` and check config/manual_balances.json.")
        return 1

    all_snap_rows = load_all_balance_snapshots()
    first_snaps = first_snapshot_by_account(all_snap_rows)

    txns = load_categorised()
    contrib_map = load_contributions_map()

    anchors: dict[str, dict] = {}
    for entry in contrib_map:
        acc_name = entry["account"]
        candidates = [acc_name]
        for a in inv_accounts:
            if a["display_name"] == acc_name:
                if a.get("bank"):
                    candidates.append(a["bank"])
                break
        snap = find_snapshot_anchor(candidates, first_snaps)
        if snap:
            anchors[acc_name] = snap

    contrib_stats = contributions_by_account(txns, contrib_map, anchors=anchors)
    ledger_entries = load_manual_contributions()

    for acc in inv_accounts:
        refreshed = (acc.get("refreshed") or "")[:10]
        notes = acc.get("notes", "")
        meta_str = notes if notes else (f"refreshed {refreshed}" if refreshed else "manual")
        console.print(
            f"\n[bold]{acc['display_name']}[/bold]  "
            f"[dim]({acc['type'].lower()}, {meta_str})[/dim]"
        )
        console.print(f"  Total balance: [bold]{fmt_money(acc['balance'])}[/bold]")

        breakdown = acc.get("breakdown") or {}
        portfolio = acc.get("portfolio") or []

        # --- KiwiSaver: show contribution breakdown -----------------------
        if acc.get("type") == "KIWISAVER" and breakdown:
            bd_rows = []
            labels = [
                ("personal_contributions", "Your contributions"),
                ("employer_contributions", "Employer contributions"),
                ("member_tax_credit",      "Member tax credit"),
                ("returns",                "Investment returns"),
                ("fees",                   "Fees"),
                ("tax",                    "Tax"),
                ("withdrawals",            "Withdrawals"),
            ]
            total_in = 0.0
            for key, label in labels:
                val = breakdown.get(key)
                if val is None:
                    continue
                style = ""
                if key == "returns":
                    pct = round(100 * val / acc["balance"], 1) if acc["balance"] else 0
                    style = f" [dim]({pct}% of balance)[/dim]"
                    total_in += val
                elif key in ("fees", "tax", "withdrawals"):
                    style = " [dim](cost)[/dim]" if val < 0 else ""
                else:
                    total_in += val
                bd_rows.append((label, fmt_money(val) + style))
            render_table("Breakdown", ["component", "amount"], bd_rows)

        # --- Portfolio holdings -------------------------------------------
        if portfolio:
            port_rows = []
            for h in portfolio:
                ret = h.get("returns", 0) or 0
                ret_str = (
                    f"[green]+{fmt_money(ret)}[/green]" if ret >= 0
                    else f"[red]{fmt_money(ret)}[/red]"
                )
                symbol = h.get("symbol") or h.get("fund_id", "")
                currency = h.get("currency", "NZD")
                currency_note = f" [dim]({currency})[/dim]" if currency != "NZD" else ""
                price = h.get("price")
                price_str = f"${price:.4f}" if price else "—"
                shares = h.get("shares")
                shares_str = f"{shares:,.2f}" if shares else "—"
                port_rows.append((
                    h.get("name", symbol),
                    symbol,
                    fmt_money(h.get("value", 0)) + currency_note,
                    ret_str,
                    shares_str,
                    price_str,
                ))
            render_table("Portfolio", ["holding", "symbol", "value", "returns", "units", "price"], port_rows)

        # --- Contributions / return since first snapshot ------------------
        acc_name = acc["display_name"]
        stats = contrib_stats.get(acc_name) or contrib_stats.get(acc.get("name", ""))
        in_contrib_map = any(e["account"] == acc_name for e in contrib_map)
        ledger_total = ledger_total_for(acc_name, ledger_entries) if (ledger_entries and in_contrib_map) else 0.0

        if stats or ledger_total > 0:
            current = acc["balance"]
            anchor_bal = stats.get("anchor_balance") if stats else None
            anchor_date = stats.get("anchor_date") if stats else None
            contrib_rows = []
            table_title = ""

            if anchor_bal is not None:
                if ledger_total > 0 and anchor_bal <= ledger_total * 1.5:
                    basis = ledger_total
                    gain = round(current - basis, 2)
                    gain_pct = round(100 * gain / basis, 1) if basis else 0.0
                    gain_str = (
                        f"[green]+{fmt_money(gain)} (+{gain_pct}%)[/green]"
                        if gain >= 0 else
                        f"[red]{fmt_money(gain)} ({gain_pct}%)[/red]"
                    )
                    table_title = "Contributions (from ledger)"
                    contrib_rows = [
                        ("Total contributed (ledger)", fmt_money(ledger_total)),
                        ("Current value",              fmt_money(current)),
                        ("Gain / loss",                gain_str),
                    ]
                else:
                    post_snap_ledger = stats["net_since"] if (ledger_total > 0 and stats) else 0.0
                    basis = anchor_bal + (post_snap_ledger if stats else 0.0)
                    gain = round(current - basis, 2)
                    gain_pct = round(100 * gain / basis, 1) if basis else 0.0
                    gain_str = (
                        f"[green]+{fmt_money(gain)} (+{gain_pct}%)[/green]"
                        if gain >= 0 else
                        f"[red]{fmt_money(gain)} ({gain_pct}%)[/red]"
                    )
                    table_title = f"Contributions (since {anchor_date})"
                    contrib_rows = [
                        ("Value at anchor",    fmt_money(anchor_bal)),
                        ("Contributed since",  fmt_money(stats["contributed"]) if stats else "—"),
                        ("Withdrawn since",    fmt_money(stats["withdrawn"]) if stats else "—"),
                        ("Current value",      fmt_money(current)),
                        (f"Return since {anchor_date}", gain_str),
                    ]
                    if stats and stats["txn_count"]:
                        date_range = f"{stats['first_date']} → {stats['last_date']}"
                        contrib_rows.append(("Transactions", f"{stats['txn_count']}  ({date_range})"))

            elif ledger_total > 0:
                basis = ledger_total
                gain = round(current - basis, 2)
                gain_pct = round(100 * gain / basis, 1) if basis else 0.0
                gain_str = (
                    f"[green]+{fmt_money(gain)} (+{gain_pct}%)[/green]"
                    if gain >= 0 else
                    f"[red]{fmt_money(gain)} ({gain_pct}%)[/red]"
                )
                table_title = "Contributions (from ledger)"
                contrib_rows = [
                    ("Total contributed (ledger)", fmt_money(ledger_total)),
                    ("Current value",              fmt_money(current)),
                    ("Gain / loss",                gain_str),
                ]

            elif stats and stats["txn_count"] > 0:
                net = stats["net_since"]
                gain = round(current - net, 2)
                gain_pct = round(100 * gain / net, 1) if net else 0.0
                gain_str = (
                    f"[green]+{fmt_money(gain)} (+{gain_pct}%)[/green]"
                    if gain >= 0 else
                    f"[red]{fmt_money(gain)} ({gain_pct}%)[/red]"
                )
                table_title = "Contributions (from bank history)"
                date_range = f"{stats['first_date']} → {stats['last_date']}"
                contrib_rows = [
                    ("Contributed in", fmt_money(stats["contributed"])),
                    ("Withdrawn out",  fmt_money(stats["withdrawn"])),
                    ("Net deposited",  fmt_money(net)),
                    ("Current value",  fmt_money(current)),
                    ("Gain / loss",    gain_str),
                    ("Transactions",   f"{stats['txn_count']}  ({date_range})"),
                ]

            if contrib_rows:
                render_table(table_title, ["", ""], contrib_rows)

    return 0
