"""CLI commands: export and validate."""

from __future__ import annotations

import argparse

from ..config import Config
from ..reporters import error, info, warn


def cmd_export(args: argparse.Namespace, config: Config) -> int:
    import csv
    import sys

    from ..spending import filter_by_range
    from ..store import load_categorised

    txns = load_categorised()
    if not txns:
        warn("No categorised data. Run `finance sync && finance categorize` first.")
        return 1

    txns = filter_by_range(txns, from_=args.from_, to=args.to,
                           owner=args.owner, category=args.category)

    FIELDS = [
        "date", "merchant", "description", "amount",
        "owner", "account_id",
        "final_category", "final_category_top", "category_source",
        "calendar_month", "pay_cycle",
    ]

    dest = open(args.out, "w", newline="") if args.out else sys.stdout
    try:
        writer = csv.DictWriter(dest, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(txns)
    finally:
        if args.out:
            dest.close()
            info(f"Wrote {len(txns)} rows → {args.out}")
    return 0


def cmd_validate(args: argparse.Namespace, config: Config) -> int:
    all_warnings: list[str] = []

    # ── Category rules ──────────────────────────────────────────────────────
    from ..categorise import load_rules, load_taxonomy, validate_rules
    rules = load_rules()
    taxonomy = load_taxonomy()
    cat_warnings = validate_rules(rules, taxonomy)
    if cat_warnings:
        all_warnings.extend(cat_warnings)
    else:
        info(f"[green]Category rules: all {len(rules)} rules are valid.[/green]")

    # ── Transfer rules ────────────────────────────────────────────────────────
    from ..transfers import load_transfer_rules
    transfer_rules = load_transfer_rules()
    retired_kinds = {"savings_in", "savings_out"}
    retired_rules = [
        r for r in transfer_rules
        if r.get("transfer_kind") in retired_kinds
    ]
    if retired_rules:
        for r in retired_rules:
            all_warnings.append(
                f"transfer_rules.json: rule pattern={r['pattern']!r} uses retired "
                f"transfer_kind={r['transfer_kind']!r} — replace with 'other_internal' "
                f"(savings classification is now bucket-driven)."
            )
    else:
        info(f"[green]Transfer rules: all {len(transfer_rules)} rules are valid.[/green]")

    # ── Bucket config ────────────────────────────────────────────────────────
    from ..buckets import load_buckets, validate_buckets
    from ..config import load_account_map
    from ..net_worth import load_manual_accounts
    buckets = load_buckets()
    if buckets:
        account_map = load_account_map()
        manual_accounts = load_manual_accounts()
        bucket_warnings = validate_buckets(buckets, account_map, manual_accounts)
        if bucket_warnings:
            all_warnings.extend(bucket_warnings)
        else:
            info(f"[green]Buckets: all {len(buckets)} buckets are valid.[/green]")

    if not all_warnings:
        return 0
    for w in all_warnings:
        warn(w)
    error(f"{len(all_warnings)} issue(s) found.")
    return 1
