"""CLI commands: sync and accounts."""

from __future__ import annotations

import argparse
import logging
from datetime import date, datetime, timedelta, timezone

from ..config import ACCOUNTS_CONFIG_FILE, Config, load_account_map
from ..reporters import error, fmt_money, info, render_table, warn

logger = logging.getLogger(__name__)


def cmd_sync(args: argparse.Namespace, config: Config) -> int:
    from ..akahu import AkahuClient
    from ..store import (
        ensure_dirs,
        save_accounts,
        save_transactions_grouped,
        upsert_transactions_in_month,
    )
    from ..transform import normalise_accounts, normalise_transactions

    ensure_dirs()
    client = AkahuClient(config)
    account_map = load_account_map()

    info("Fetching accounts...")
    raw_accounts = client.get_accounts()
    accounts = normalise_accounts(raw_accounts, account_map)
    save_accounts(accounts)
    info(f"  {len(accounts)} accounts saved.")

    if args.full:
        info("Fetching ALL transactions (full refresh)...")
        raw_txns = client.get_transactions()
        txns = normalise_transactions(raw_txns, accounts)
        info(f"  {len(txns)} transactions fetched.")

        files = save_transactions_grouped(txns)
        info(f"  Wrote {len(files)} monthly files.")
    else:
        cutoff = date.today() - timedelta(days=args.lookback_days)
        cutoff_iso = datetime.combine(cutoff, datetime.min.time(), tzinfo=timezone.utc).isoformat()
        info(f"Fetching transactions since {cutoff.isoformat()} (lookback {args.lookback_days}d)...")
        raw_txns = client.get_transactions(start=cutoff_iso)
        txns = normalise_transactions(raw_txns, accounts)
        info(f"  {len(txns)} transactions fetched.")

        from ..transform import group_transactions_by_month
        for yyyymm, bucket in sorted(group_transactions_by_month(txns).items()):
            if yyyymm == "unknown":
                continue
            total_after = upsert_transactions_in_month(yyyymm, bucket)
            info(f"  {yyyymm}: merged {len(bucket)} new → {total_after} total")

    info("[green]sync done.[/green]")
    return 0


def cmd_accounts(args: argparse.Namespace, config: Config) -> int:
    from ..akahu import AkahuClient
    from ..transform import normalise_accounts

    client = AkahuClient(config)
    me = client.get_me()
    info(f"Authenticated as: {me.get('email', '<unknown>')}")

    raw = client.get_accounts()
    account_map = load_account_map()
    accounts = normalise_accounts(raw, account_map)

    rows = []
    for a in accounts:
        mapped = "yes" if a["id"] in account_map else "[yellow]no[/yellow]"
        rows.append([
            a["id"],
            a["owner"],
            a["display_name"][:40],
            fmt_money(a["balance"]),
            mapped,
        ])
    render_table(
        f"Connected accounts ({len(accounts)})",
        ["account_id", "owner", "display_name", "balance", "in config/accounts.json"],
        rows,
    )

    unmapped = [a for a in accounts if a["id"] not in account_map]
    if unmapped:
        accounts_cfg = ACCOUNTS_CONFIG_FILE.relative_to(ACCOUNTS_CONFIG_FILE.parents[1])
        if len(unmapped) == len(accounts):
            error(
                f"[bold]No accounts are mapped yet.[/bold] "
                f"Open [cyan]{accounts_cfg}[/cyan] and add an entry for each account ID "
                "shown above (set owner + display_name). "
                "Then re-run [bold]finance accounts[/bold] to confirm, "
                "and [bold]finance categorize[/bold] to start classifying transactions."
            )
        else:
            warn(
                f"{len(unmapped)} account(s) not in {accounts_cfg}. "
                "Add an entry per account to set its owner + display_name."
            )
    return 0
