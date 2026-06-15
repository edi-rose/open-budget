"""CLI commands: investments.

Contributions are now computed via the bucket system (savings.bucket_inflows),
which is the authoritative source as of Phase 3.2–3.3.  The legacy
contributions_map.json / contributions_by_account path is no longer used here.
"""

from __future__ import annotations

import argparse

from ..config import Config
from ..reporters import console, fmt_money, render_table, warn


def _gain_str(gain: float, gain_pct: float) -> str:
    """Format a gain/loss amount with colour markup."""
    if gain >= 0:
        return f"[green]+{fmt_money(gain)} (+{gain_pct}%)[/green]"
    return f"[red]{fmt_money(gain)} ({gain_pct}%)[/red]"


def cmd_investments(args: argparse.Namespace, config: Config) -> int:
    from ..buckets import load_buckets
    from ..config import load_account_map
    from ..net_worth import (
        first_snapshot_by_account,
        load_manual_accounts,
        load_manual_contributions,
    )
    from ..savings import bucket_inflows, build_account_to_bucket
    from ..store import load_accounts, load_all_balance_snapshots, load_categorised

    owner: str | None = getattr(args, "owner", None)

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
                "owner": m.get("owner", ""),
                "refreshed": None,
                "breakdown": None,
                "portfolio": None,
            })

    # Filter by owner when requested
    if owner:
        inv_accounts = [a for a in inv_accounts if a.get("owner") == owner]

    if not inv_accounts:
        warn(
            f"No investment accounts found{f' for owner {owner!r}' if owner else ''}. "
            "Run `finance sync` and check config/manual_balances.json."
        )
        return 1

    # --- Build bucket context ------------------------------------------------
    buckets = load_buckets()
    account_map = load_account_map()
    manual_accounts = load_manual_accounts()
    account_to_bucket = build_account_to_bucket(buckets, account_map, manual_accounts)
    bucket_by_id = {b.id: b for b in buckets}

    txns = load_categorised() or []
    ledger = load_manual_contributions()

    all_snap_rows = load_all_balance_snapshots()
    first_snaps = first_snapshot_by_account(all_snap_rows)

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
            for key, label in labels:
                val = breakdown.get(key)
                if val is None:
                    continue
                style = ""
                if key == "returns":
                    pct = round(100 * val / acc["balance"], 1) if acc["balance"] else 0
                    style = f" [dim]({pct}% of balance)[/dim]"
                elif key in ("fees", "tax", "withdrawals"):
                    style = " [dim](cost)[/dim]" if val < 0 else ""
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
            render_table(
                "Portfolio",
                ["holding", "symbol", "value", "returns", "units", "price"],
                port_rows,
            )

        # --- Contributions via bucket system (Phase 3.2–3.3) --------------
        acc_name = acc["display_name"]
        acc_name_lower = acc_name.lower()
        bucket_id = account_to_bucket.get(acc_name) or account_to_bucket.get(acc_name_lower)
        bucket = bucket_by_id.get(bucket_id) if bucket_id else None

        if bucket is not None:
            # All-time inflows for this bucket (Tier 1+2+3)
            inflows = bucket_inflows(txns, ledger, bucket, account_to_bucket,
                                     owner=acc.get("owner") or None)
            total_contributed = inflows["total"]

            if total_contributed > 0 or inflows["count"] > 0:
                current = acc["balance"]
                gain = round(current - total_contributed, 2)
                gain_pct = round(100 * gain / total_contributed, 1) if total_contributed else 0.0

                # If we have a first-snapshot anchor, show return since that date
                snap_anchor = _find_account_snapshot(acc_name, first_snaps)
                if snap_anchor and inflows["txn_total"] > 0:
                    anchor_date = snap_anchor["date"]
                    anchor_bal = snap_anchor["balance"]
                    # Post-anchor basis = anchor_balance + contributions since anchor
                    post_anchor = bucket_inflows(
                        txns, ledger, bucket, account_to_bucket,
                        from_=anchor_date,
                        owner=acc.get("owner") or None,
                    )
                    basis = round(anchor_bal + post_anchor["txn_total"], 2)
                    gain_since = round(current - basis, 2)
                    gain_pct_since = round(100 * gain_since / basis, 1) if basis else 0.0
                    display_rows = [
                        ("Value at anchor", fmt_money(anchor_bal)),
                        ("Contributed since", fmt_money(post_anchor["txn_total"])),
                        ("Current value", fmt_money(current)),
                        (f"Return since {anchor_date}",
                         _gain_str(gain_since, gain_pct_since)),
                    ]
                    render_table(f"Return (since {anchor_date})", ["", ""], display_rows)
                else:
                    display_rows = [
                        ("Total contributed", fmt_money(total_contributed)),
                        ("Current value", fmt_money(current)),
                        ("Gain / loss", _gain_str(gain, gain_pct)),
                    ]
                    if inflows["ledger_total"]:
                        display_rows.insert(1, ("  of which ledger", fmt_money(inflows["ledger_total"])))
                    render_table("Contributions & return", ["", ""], display_rows)

    return 0


def _find_account_snapshot(
    acc_name: str,
    first_snaps: dict[str, dict],
) -> dict | None:
    """Find the earliest snapshot matching this account name (exact or substring)."""
    name_lower = acc_name.lower()
    matches = []
    for snap_name, snap in first_snaps.items():
        if snap_name.lower() == name_lower or snap_name.lower() in name_lower:
            matches.append(snap)
    return min(matches, key=lambda s: s["date"]) if matches else None
