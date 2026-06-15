"""CLI commands: categorize and review."""

from __future__ import annotations

import argparse

from ..config import Config
from ..reporters import error, print_kv, warn


def cmd_categorize(args: argparse.Namespace, config: Config) -> int:
    from ..categorise import (
        apply_rules,
        assign_pay_cycles_from_salary,
        coverage_summary,
        load_akahu_map,
        load_rules,
        load_taxonomy,
        validate_rules,
    )
    from ..store import load_accounts, load_transactions, save_categorised
    from ..transfers import classify_with_accounts, load_transfer_rules

    rules = load_rules()
    taxonomy = load_taxonomy()
    for w in validate_rules(rules, taxonomy):
        warn(w)

    akahu_map = load_akahu_map()
    txns = load_transactions()
    if not txns:
        warn("No transactions on disk. Run `finance sync` first.")
        return 1

    # Transfer classification — must run before apply_rules so that
    # is_spend / is_internal consult transfer_role rather than the legacy
    # category_source fallback wherever possible.
    accounts = load_accounts()
    transfer_rules = load_transfer_rules()
    txns = classify_with_accounts(txns, accounts, transfer_rules)

    categorised = apply_rules(txns, rules, akahu_map=akahu_map)
    categorised = assign_pay_cycles_from_salary(categorised)
    save_categorised(categorised)

    counts = coverage_summary(categorised)
    total = len(categorised)
    print_kv("Coverage", {
        "internal":      f"{counts.get('internal', 0)}/{total} ({_pct(counts.get('internal', 0), total)})",
        "rules":         f"{counts.get('rule', 0)}/{total} ({_pct(counts.get('rule', 0), total)})",
        "akahu map":     f"{counts.get('akahu_map', 0)}/{total} ({_pct(counts.get('akahu_map', 0), total)})",
        "ignored":       f"{counts.get('ignore', 0)}/{total} ({_pct(counts.get('ignore', 0), total)})",
        "akahu raw":     f"{counts.get('akahu', 0)}/{total} ({_pct(counts.get('akahu', 0), total)})",
        "uncategorised": f"{counts.get('default', 0)}/{total} ({_pct(counts.get('default', 0), total)})",
    })
    return 0


def cmd_review(args: argparse.Namespace, config: Config) -> int:
    from ..review import run_interactive
    if args.ai:
        from ..ai import is_enabled
        if not is_enabled():
            error("ANTHROPIC_API_KEY is not set. Add it to .env or run without --ai.")
            return 1
    run_interactive(
        use_ai=args.ai,
        auto_apply_high_confidence=args.auto_apply_high,
        review_ignored=args.review_ignored,
    )
    return 0


def _pct(n: int, total: int) -> str:
    return f"{(100 * n / total):.1f}%" if total else "0%"
