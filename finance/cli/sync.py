"""CLI commands: sync and accounts."""

from __future__ import annotations

import argparse
import logging
from datetime import date, datetime, timedelta, timezone

from ..config import ACCOUNTS_CONFIG_FILE, Config, load_account_map, load_all_user_configs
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
    from ..transform import group_transactions_by_month, normalise_accounts, normalise_transactions

    ensure_dirs()
    account_map = load_account_map()
    user_configs = load_all_user_configs()

    info(f"Syncing {len(user_configs)} user(s): {', '.join(uc.owner for uc in user_configs)}")

    # ------------------------------------------------------------------
    # Phase 1: fetch accounts from all users, merge into one list
    # ------------------------------------------------------------------
    all_raw_accounts: list = []
    for uc in user_configs:
        client = AkahuClient(uc)
        info(f"  [{uc.owner}] fetching accounts...")
        raw = client.get_accounts()
        all_raw_accounts.extend(raw)
        info(f"  [{uc.owner}] {len(raw)} account(s) found.")

    accounts = normalise_accounts(all_raw_accounts, account_map)
    save_accounts(accounts)
    info(f"  {len(accounts)} total accounts saved.")

    # ------------------------------------------------------------------
    # Phase 2: fetch transactions from all users
    # ------------------------------------------------------------------
    if args.full:
        info("Fetching ALL transactions (full refresh)...")
        all_txns: list = []
        for uc in user_configs:
            client = AkahuClient(uc)
            info(f"  [{uc.owner}] fetching full history...")
            raw_txns = client.get_transactions()
            txns = normalise_transactions(raw_txns, accounts)
            info(f"  [{uc.owner}] {len(txns)} transactions.")
            all_txns.extend(txns)

        info(f"  {len(all_txns)} total transactions fetched.")
        files = save_transactions_grouped(all_txns)
        info(f"  Wrote {len(files)} monthly files.")
    else:
        cutoff = date.today() - timedelta(days=args.lookback_days)
        cutoff_iso = datetime.combine(cutoff, datetime.min.time(), tzinfo=timezone.utc).isoformat()
        info(f"Fetching transactions since {cutoff.isoformat()} (lookback {args.lookback_days}d)...")

        month_totals: dict[str, int] = {}
        for uc in user_configs:
            client = AkahuClient(uc)
            info(f"  [{uc.owner}] fetching incremental transactions...")
            raw_txns = client.get_transactions(start=cutoff_iso)
            txns = normalise_transactions(raw_txns, accounts)
            info(f"  [{uc.owner}] {len(txns)} transactions.")

            for yyyymm, bucket in sorted(group_transactions_by_month(txns).items()):
                if yyyymm == "unknown":
                    continue
                total_after = upsert_transactions_in_month(yyyymm, bucket)
                month_totals[yyyymm] = total_after

        for yyyymm, total in sorted(month_totals.items()):
            info(f"  {yyyymm}: {total} total transactions on disk")

    info("[green]sync done.[/green]")
    return 0


def cmd_accounts(args: argparse.Namespace, config: Config) -> int:
    from ..akahu import AkahuClient
    from ..transform import normalise_accounts

    account_map = load_account_map()
    user_configs = load_all_user_configs()

    all_accounts: list = []
    for uc in user_configs:
        client = AkahuClient(uc)
        me = client.get_me()
        info(f"[{uc.owner}] authenticated as: {me.get('email', '<unknown>')}")
        raw = client.get_accounts()
        accounts = normalise_accounts(raw, account_map)
        all_accounts.extend(accounts)

    rows = []
    for a in sorted(all_accounts, key=lambda a: (a["owner"], a["display_name"])):
        mapped = "yes" if a["id"] in account_map else "[yellow]no[/yellow]"
        rows.append([
            a["owner"],
            a["id"],
            a["display_name"][:40],
            fmt_money(a["balance"]),
            mapped,
        ])

    render_table(
        f"Connected accounts ({len(all_accounts)} across {len(user_configs)} user(s))",
        ["owner", "account_id", "display_name", "balance", "in config/accounts.json"],
        rows,
    )

    unmapped = [a for a in all_accounts if a["id"] not in account_map]
    if unmapped:
        accounts_cfg = ACCOUNTS_CONFIG_FILE.relative_to(ACCOUNTS_CONFIG_FILE.parents[1])
        if len(unmapped) == len(all_accounts):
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
