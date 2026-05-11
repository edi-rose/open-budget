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
    from ..categorise import load_rules, load_taxonomy, validate_rules
    rules = load_rules()
    taxonomy = load_taxonomy()
    warnings = validate_rules(rules, taxonomy)
    if not warnings:
        info(f"[green]All {len(rules)} rules are valid.[/green]")
        return 0
    for w in warnings:
        warn(w)
    error(f"{len(warnings)} issue(s) found in config/category_rules.json.")
    return 1
