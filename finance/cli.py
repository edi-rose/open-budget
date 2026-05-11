"""CLI entry point.

Run via the `finance` console script (registered in pyproject.toml) or
`python -m finance`.

Subcommands are dispatched via argparse. Each subcommand is a thin shim
that loads config, calls into a domain module, and renders output.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Any, Sequence

from . import __version__
from .config import (
    ACCOUNTS_CONFIG_FILE,
    Config,
    current_pay_cycle,
    load_account_map,
    load_config,
    setup_logging,
    to_calendar_month,
)
from .reporters import console, error, fmt_money, info, print_kv, render_table, warn

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Top-level parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="finance",
        description="Personal finance pipeline: Akahu → JSON → CLI analysis.",
    )
    parser.add_argument("--version", action="version", version=f"finance {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    # ---- sync -----------------------------------------------------------
    p_sync = sub.add_parser("sync", help="Pull transactions + accounts from Akahu.")
    p_sync.add_argument("--full", action="store_true",
                        help="Pull all available history (default: last 90 days).")
    p_sync.add_argument("--lookback-days", type=int, default=90,
                        help="Days of history to refetch in incremental mode (default 90).")
    p_sync.set_defaults(func=cmd_sync)

    # ---- accounts -------------------------------------------------------
    p_accounts = sub.add_parser("accounts",
                                help="List connected Akahu accounts (and what's in config/accounts.json).")
    p_accounts.set_defaults(func=cmd_accounts)

    # ---- categorize -----------------------------------------------------
    p_cat = sub.add_parser("categorize",
                           help="Apply config/category_rules.json to raw transactions.")
    p_cat.set_defaults(func=cmd_categorize)

    # ---- review ---------------------------------------------------------
    p_review = sub.add_parser(
        "review",
        help="Interactively categorise uncategorised merchants — appends rules to config/category_rules.json.",
    )
    p_review.add_argument("--ai", action="store_true",
                          help="Pre-fill suggestions using Claude Haiku via the Anthropic API.")
    p_review.add_argument("--auto-apply-high", action="store_true",
                          help="With --ai: auto-accept any high-confidence suggestion without prompting.")
    p_review.set_defaults(func=cmd_review)

    # ---- spend ----------------------------------------------------------
    p_spend = sub.add_parser("spend", help="Spending analyses (default: current pay cycle).")
    p_spend.set_defaults(func=cmd_spend_cycle, cycle=None)
    spend_sub = p_spend.add_subparsers(dest="spend_cmd", required=False, metavar="<analysis>")

    sp_month = spend_sub.add_parser("month", help="Calendar-month breakdown.")
    sp_month.add_argument("month", nargs="?", default=None,
                          help="YYYY-MM (default: current month).")
    sp_month.set_defaults(func=cmd_spend_month)

    sp_cycle = spend_sub.add_parser("cycle", help="Pay-cycle (20th–19th) breakdown.")
    sp_cycle.add_argument("cycle", nargs="?", default=None,
                          help="YYYY-MM (default: current pay cycle).")
    sp_cycle.set_defaults(func=cmd_spend_cycle)

    sp_cat = spend_sub.add_parser("by-category", help="Spend by category over a range.")
    _add_range_args(sp_cat)
    sp_cat.set_defaults(func=cmd_spend_by_category)

    sp_top = spend_sub.add_parser("top-merchants", help="Top merchants by total spend.")
    sp_top.add_argument("--n", type=int, default=10, help="Top-N (default 10).")
    _add_range_args(sp_top)
    sp_top.set_defaults(func=cmd_spend_top_merchants)

    sp_trend = spend_sub.add_parser("trend", help="Per-pay-cycle spend by category.")
    sp_trend.add_argument("--months", type=int, default=6, help="Cycles back (default 6).")
    sp_trend.add_argument("--calendar", action="store_true",
                          help="Use calendar months instead of pay cycles.")
    sp_trend.set_defaults(func=cmd_spend_trend)

    sp_uncat = spend_sub.add_parser("uncategorised",
                                    help="Transactions still falling through to 'Uncategorised'.")
    _add_range_args(sp_uncat)
    sp_uncat.set_defaults(func=cmd_spend_uncategorised)

    sp_income = spend_sub.add_parser("income", help="Income breakdown by source and month.")
    _add_range_args(sp_income)
    sp_income.set_defaults(func=cmd_spend_income)

    sp_cat_drill = spend_sub.add_parser(
        "cat", help="Drill into transactions for a single category.")
    sp_cat_drill.add_argument("category",
                              help="Top-level category name, e.g. 'Eating Out'.")
    period_grp = sp_cat_drill.add_mutually_exclusive_group()
    period_grp.add_argument("--cycle", metavar="YYYY-MM", default=None,
                            help="Pay cycle to inspect (default: current).")
    period_grp.add_argument("--month", metavar="YYYY-MM", default=None,
                            help="Calendar month to inspect.")
    period_grp.add_argument("--all", action="store_true",
                            help="All history — no date filter.")
    sp_cat_drill.add_argument("--review", action="store_true",
                              help="Interactively recategorise merchants in this category.")
    sp_cat_drill.set_defaults(func=cmd_spend_cat)

    # ---- budget ---------------------------------------------------------
    p_budget = sub.add_parser("budget", help="Budget tracking.")
    p_budget.set_defaults(func=cmd_budget_status, cycle=False)
    budget_sub = p_budget.add_subparsers(dest="budget_cmd", required=False, metavar="<view>")

    b_status = budget_sub.add_parser("status", help="Actual vs budget for current period.")
    b_status.add_argument("--cycle", action="store_true",
                          help="Use pay cycle (20th–19th) instead of calendar month.")
    b_status.set_defaults(func=cmd_budget_status)

    # ---- investments ----------------------------------------------------
    p_inv = sub.add_parser(
        "investments",
        help="Portfolio breakdown for KiwiSaver and Sharesies.",
    )
    p_inv.set_defaults(func=cmd_investments)

    # ---- net-worth ------------------------------------------------------
    p_nw = sub.add_parser("net-worth", help="Net worth tracking.")
    p_nw.set_defaults(func=cmd_net_worth)
    nw_sub = p_nw.add_subparsers(dest="nw_cmd", required=False, metavar="<view>")

    nw_snap = nw_sub.add_parser("snapshot",
                                help="Record today's net worth (prompts for manual accounts).")
    nw_snap.add_argument("--date", default=None,
                         help="Override snapshot date (YYYY-MM-DD, default: today).")
    nw_snap.set_defaults(func=cmd_net_worth_snapshot)

    nw_trend = nw_sub.add_parser("trend", help="Net worth over time.")
    nw_trend.set_defaults(func=cmd_net_worth_trend)

    # ---- export ---------------------------------------------------------
    p_export = sub.add_parser(
        "export",
        help="Export categorised transactions as CSV (stdout or --out FILE).",
    )
    p_export.add_argument("--out", default=None, metavar="FILE",
                          help="Write to FILE instead of stdout.")
    _add_range_args(p_export)
    p_export.set_defaults(func=cmd_export)

    # ---- validate -------------------------------------------------------
    p_validate = sub.add_parser(
        "validate",
        help="Check config/category_rules.json against config/categories.json taxonomy.",
    )
    p_validate.set_defaults(func=cmd_validate)

    return parser


def _add_range_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--from", dest="from_", default=None, help="ISO date (inclusive).")
    p.add_argument("--to", dest="to", default=None, help="ISO date (inclusive).")
    p.add_argument("--owner", default=None, help="Filter by owner.")
    p.add_argument("--category", default=None, help="Filter by category (top-level or full path).")


# ---------------------------------------------------------------------------
# Commands — sync + accounts (Phase 1.1)
# ---------------------------------------------------------------------------


def cmd_sync(args: argparse.Namespace, config: Config) -> int:
    from .akahu import AkahuClient
    from .store import (
        ensure_dirs,
        save_accounts,
        save_transactions_grouped,
        upsert_transactions_in_month,
    )
    from .transform import normalise_accounts, normalise_transactions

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

        # Group by month and upsert each bucket so we don't clobber older history.
        from .transform import group_transactions_by_month
        for yyyymm, bucket in sorted(group_transactions_by_month(txns).items()):
            if yyyymm == "unknown":
                continue
            total_after = upsert_transactions_in_month(yyyymm, bucket)
            info(f"  {yyyymm}: merged {len(bucket)} new → {total_after} total")

    info("[green]sync done.[/green]")
    return 0


def cmd_accounts(args: argparse.Namespace, config: Config) -> int:
    from .akahu import AkahuClient
    from .transform import normalise_accounts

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
            # Every account is unmapped — this is a first-run situation; be explicit.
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


def cmd_categorize(args: argparse.Namespace, config: Config) -> int:
    from .categorise import (
        apply_rules, assign_pay_cycles_from_salary, coverage_summary,
        load_akahu_map, load_rules, load_taxonomy, validate_rules,
    )
    from .store import load_transactions, save_categorised

    rules = load_rules()
    taxonomy = load_taxonomy()
    for w in validate_rules(rules, taxonomy):
        warn(w)

    akahu_map = load_akahu_map()
    txns = load_transactions()
    if not txns:
        warn("No transactions on disk. Run `finance sync` first.")
        return 1

    categorised = apply_rules(txns, rules, akahu_map=akahu_map)
    categorised = assign_pay_cycles_from_salary(categorised)
    save_categorised(categorised)

    counts = coverage_summary(categorised)
    total = len(categorised)
    print_kv("Coverage", {
        "rules":          f"{counts.get('rule', 0)}/{total} ({_pct(counts.get('rule', 0), total)})",
        "akahu map":      f"{counts.get('akahu_map', 0)}/{total} ({_pct(counts.get('akahu_map', 0), total)})",
        "ignored":        f"{counts.get('ignore', 0)}/{total} ({_pct(counts.get('ignore', 0), total)})",
        "akahu raw":      f"{counts.get('akahu', 0)}/{total} ({_pct(counts.get('akahu', 0), total)})",
        "uncategorised":  f"{counts.get('default', 0)}/{total} ({_pct(counts.get('default', 0), total)})",
    })
    return 0


def cmd_review(args: argparse.Namespace, config: Config) -> int:
    from .review import run_interactive
    if args.ai:
        from .ai import is_enabled
        if not is_enabled():
            error("ANTHROPIC_API_KEY is not set. Add it to .env or run without --ai.")
            return 1
    run_interactive(
        use_ai=args.ai,
        auto_apply_high_confidence=args.auto_apply_high,
    )
    return 0


def cmd_spend_month(args: argparse.Namespace, config: Config) -> int:
    from .spending import by_category, by_top_merchant, filter_by_calendar_month, totals
    yyyymm = args.month or to_calendar_month(date.today())
    txns = _load_categorised_or_warn()
    if txns is None:
        return 1
    slice_ = filter_by_calendar_month(txns, yyyymm)
    if not slice_:
        warn(f"No transactions for calendar month {yyyymm}.")
        return 0
    return _render_period("Calendar month", yyyymm, slice_)


def cmd_spend_cycle(args: argparse.Namespace, config: Config) -> int:
    from .spending import current_pay_cycle_from_data, filter_by_pay_cycle, pay_date_for_cycle
    txns = _load_categorised_or_warn()
    if txns is None:
        return 1
    yyyymm = args.cycle or current_pay_cycle_from_data(txns) or current_pay_cycle()
    slice_ = filter_by_pay_cycle(txns, yyyymm)
    if not slice_:
        warn(f"No transactions for pay cycle {yyyymm}.")
        return 0
    pay_date = pay_date_for_cycle(txns, yyyymm) or yyyymm
    return _render_period(f"Pay cycle {yyyymm} (paid {pay_date})", yyyymm, slice_)


def cmd_spend_cat(args: argparse.Namespace, config: Config) -> int:
    from .spending import (
        current_pay_cycle_from_data, filter_by_calendar_month,
        filter_by_pay_cycle, is_spend, pay_date_for_cycle,
    )

    txns = _load_categorised_or_warn()
    if txns is None:
        return 1

    # Determine time slice
    if args.all:
        slice_ = txns
        period_label = "all time"
    elif args.month:
        slice_ = filter_by_calendar_month(txns, args.month)
        period_label = f"calendar month {args.month}"
    else:
        cycle = args.cycle or current_pay_cycle_from_data(txns) or current_pay_cycle()
        slice_ = filter_by_pay_cycle(txns, cycle)
        pay_date = pay_date_for_cycle(txns, cycle) or cycle
        period_label = f"pay cycle {cycle} (paid {pay_date})"

    # Filter to this category (top-level, case-insensitive)
    cat_lower = args.category.lower()
    cat_txns = [
        t for t in slice_
        if (t.get("final_category_top") or "").lower() == cat_lower and is_spend(t)
    ]

    if not cat_txns:
        warn(f"No spend transactions for '{args.category}' in {period_label}.")
        return 0

    total = sum(-float(t.get("amount", 0)) for t in cat_txns)
    info(f"[bold]{args.category}[/bold] — {period_label}  ·  "
         f"{len(cat_txns)} transaction(s)  ·  [bold]{fmt_money(total)}[/bold] total")

    SOURCE_STYLE = {
        "rule":      "[green]rule[/green]",
        "akahu_map": "[cyan]map[/cyan]",
        "akahu":     "[yellow]akahu[/yellow]",
        "default":   "[red]default[/red]",
        "ignore":    "[dim]ignore[/dim]",
    }

    table_rows = []
    for t in sorted(cat_txns, key=lambda t: t.get("date", "")):
        merchant = (t.get("merchant") or t.get("description") or "—")[:40]
        amount = -float(t.get("amount", 0))
        sub_cat = t.get("final_category", "")
        source = t.get("category_source", "")
        table_rows.append((
            t.get("date", "")[:10],
            merchant,
            fmt_money(amount),
            sub_cat,
            SOURCE_STYLE.get(source, source),
        ))

    render_table(
        None,
        ["date", "merchant", "amount", "category", "source"],
        table_rows,
    )

    if args.review:
        _review_category_merchants(cat_txns, args.category)

    return 0


def _review_category_merchants(txns: list[dict], category: str) -> None:
    """Interactive loop — step through unique merchants, offer recategorisation."""
    from collections import defaultdict
    from .review import (
        append_rule_to_config,
        default_pattern_for,
        numbered_top_categories,
        resolve_input_to_category,
    )
    from .categorise import load_taxonomy

    taxonomy = load_taxonomy()
    top_cats = numbered_top_categories(taxonomy)

    # Group by merchant, sorted by total spend desc
    merchants: dict[str, dict] = defaultdict(lambda: {"total": 0.0, "count": 0, "samples": []})
    for t in txns:
        key = (t.get("merchant") or t.get("description") or "<blank>").strip()
        merchants[key]["total"] += -float(t.get("amount", 0))
        merchants[key]["count"] += 1
        desc = t.get("description") or ""
        if desc and desc not in merchants[key]["samples"] and len(merchants[key]["samples"]) < 3:
            merchants[key]["samples"].append(desc)

    ranked = sorted(merchants.items(), key=lambda x: -x[1]["total"])
    if not ranked:
        return

    console.print(f"\n[bold]Reviewing {len(ranked)} merchant(s) in {category}[/bold]")
    console.print("  [green]s[/green]=skip  [yellow]r[/yellow]=reassign  [dim]i[/dim]=ignore  [red]q[/red]=quit\n")
    for i, cat_name in enumerate(top_cats, 1):
        console.print(f"  {i:2}. {cat_name}", highlight=False)
    console.print()

    rules_added = 0
    for merchant, data in ranked:
        console.rule()
        console.print(
            f"[bold]{merchant}[/bold]  "
            f"([dim]{data['count']} txn(s), {fmt_money(data['total'])}[/dim])"
        )
        if data["samples"]:
            console.print(f"  samples: {' / '.join(data['samples'][:3])}", style="dim")
        console.print(f"  currently: [cyan]{category}[/cyan]")

        raw = console.input("  [bold]>[/bold] ").strip().lower()
        if raw in ("q", "quit"):
            break
        if raw in ("s", ""):
            continue
        if raw == "i":
            pattern = default_pattern_for(merchant)
            append_rule_to_config({"pattern": pattern, "category": None})
            console.print(f"  [dim]→ ignore rule added for '{merchant}'[/dim]")
            rules_added += 1
        elif raw == "r":
            console.print("  Enter number or category name (e.g. '3' or 'Shopping > Clothing'):")
            raw2 = console.input("  [bold]>[/bold] ").strip()
            resolved = resolve_input_to_category(raw2, taxonomy, top_cats)
            if resolved:
                pattern = default_pattern_for(merchant)
                append_rule_to_config({"pattern": pattern, "category": resolved})
                console.print(f"  [green]→ '{merchant}' → {resolved}[/green]")
                rules_added += 1
            else:
                console.print(f"  [red]Unrecognised: '{raw2}'. Skipping.[/red]")
        else:
            console.print("  [dim]Unknown key — use s/r/i/q[/dim]")

    if rules_added:
        from .categorise import apply_rules, assign_pay_cycles_from_salary, load_akahu_map, load_rules
        from .store import load_transactions, save_categorised
        rules = load_rules()
        akahu_map = load_akahu_map()
        raw_all = load_transactions()
        result = apply_rules(raw_all, rules, akahu_map=akahu_map)
        result = assign_pay_cycles_from_salary(result)
        save_categorised(result)
        info(f"Added {rules_added} rule(s) — re-categorised {len(result)} transactions.")


def cmd_spend_by_category(args: argparse.Namespace, config: Config) -> int:
    from .spending import by_category, filter_by_range
    txns = _load_categorised_or_warn()
    if txns is None:
        return 1
    slice_ = filter_by_range(txns, from_=args.from_, to=args.to, owner=args.owner, category=args.category)
    rows = by_category(slice_, top_level_only=False)
    label = _range_label(args)
    render_table(
        f"Spend by category — {label} ({len(slice_)} txns)",
        ["category", "count", "total"],
        [(r["category"], r["count"], fmt_money(r["total"])) for r in rows],
        footer=("TOTAL", sum(r["count"] for r in rows), fmt_money(sum(r["total"] for r in rows))),
    )
    return 0


def cmd_spend_top_merchants(args: argparse.Namespace, config: Config) -> int:
    from .spending import by_top_merchant, filter_by_range
    txns = _load_categorised_or_warn()
    if txns is None:
        return 1
    slice_ = filter_by_range(txns, from_=args.from_, to=args.to, owner=args.owner, category=args.category)
    rows = by_top_merchant(slice_, n=args.n)
    label = _range_label(args)
    render_table(
        f"Top {args.n} merchants — {label}",
        ["merchant", "count", "total"],
        [(r["merchant"][:50], r["count"], fmt_money(r["total"])) for r in rows],
    )
    return 0


def cmd_spend_trend(args: argparse.Namespace, config: Config) -> int:
    from .spending import trend_by_category
    txns = _load_categorised_or_warn()
    if txns is None:
        return 1
    period = "calendar" if getattr(args, "calendar", False) else "cycle"
    matrix = trend_by_category(txns, months=args.months, period=period, top_level_only=True)
    periods = matrix["periods"]
    if not periods:
        warn("No data to chart.")
        return 0
    columns = ["category", *periods, "TOTAL"]
    rows = []
    for r in matrix["rows"]:
        cells = [fmt_money(r[p]) for p in periods]
        total = sum(r[p] for p in periods)
        rows.append((r["category"], *cells, fmt_money(total)))
    render_table(f"Spend trend — last {len(periods)} months", columns, rows)
    return 0


# ---- helpers --------------------------------------------------------------


def _load_categorised_or_warn() -> list | None:
    from .store import load_categorised
    txns = load_categorised()
    if not txns:
        warn("No categorised data. Run `finance sync && finance categorize` first.")
        return None
    return txns


def _render_period(period_label: str, period_value: str, slice_: list) -> int:
    from .spending import by_category, by_top_merchant, totals
    t = totals(slice_)
    print_kv(f"{period_label} — {period_value}", {
        "spend":    f"{fmt_money(t['spend_total'])}  ({t['spend_count']} txns)",
        "income":   f"{fmt_money(t['income_total'])}  ({t['income_count']} txns)",
        "net":      fmt_money(t["net"]),
    })
    cats = by_category(slice_, top_level_only=True)
    render_table(
        "By top-level category",
        ["category", "count", "total"],
        [(r["category"], r["count"], fmt_money(r["total"])) for r in cats],
    )
    top = by_top_merchant(slice_, n=10)
    render_table(
        "Top 10 merchants",
        ["merchant", "count", "total"],
        [(r["merchant"][:40], r["count"], fmt_money(r["total"])) for r in top],
    )
    return 0


def _range_label(args: argparse.Namespace) -> str:
    parts = []
    if getattr(args, "from_", None):
        parts.append(f"from {args.from_}")
    if getattr(args, "to", None):
        parts.append(f"to {args.to}")
    if getattr(args, "owner", None):
        parts.append(f"owner={args.owner}")
    if getattr(args, "category", None):
        parts.append(f"category={args.category}")
    return ", ".join(parts) if parts else "all data"


def cmd_spend_uncategorised(args: argparse.Namespace, config: Config) -> int:
    from .spending import filter_by_range
    from .store import load_categorised
    txns = load_categorised()
    if not txns:
        warn("No categorised data. Run `finance sync && finance categorize` first.")
        return 1

    uncat = [t for t in txns if t.get("category_source") == "default"]
    uncat = filter_by_range(uncat, from_=args.from_, to=args.to,
                            owner=args.owner, category=args.category)

    # Roll up by merchant so the work-list is short.
    by_merchant: dict[str, dict[str, float]] = {}
    for t in uncat:
        key = t.get("merchant") or t.get("description") or "<blank>"
        agg = by_merchant.setdefault(key, {"count": 0, "total": 0.0, "sample": t.get("description", "")})
        agg["count"] += 1
        agg["total"] += t.get("amount", 0.0)

    rows = sorted(
        ([k, int(v["count"]), fmt_money(v["total"]), v["sample"][:60]]
         for k, v in by_merchant.items()),
        key=lambda r: -int(r[1]),
    )
    render_table(
        f"Uncategorised — {len(uncat)} txns across {len(by_merchant)} merchants",
        ["merchant", "count", "total", "sample description"],
        rows,
    )
    return 0


def cmd_budget_status(args: argparse.Namespace, config: Config) -> int:
    from .budget import (
        calendar_period_progress, cycle_period_progress_from_dates,
        default_period_value, load_budgets, status_for_period,
    )

    budgets, default_period = load_budgets()
    if not budgets:
        warn("No budgets defined. Edit config/budgets.json.")
        return 1

    period = "cycle" if args.cycle else default_period

    txns = _load_categorised_or_warn()
    if txns is None:
        return 1

    if period == "cycle":
        from .spending import current_pay_cycle_from_data, pay_cycle_bounds
        period_value = current_pay_cycle_from_data(txns) or default_period_value(period)
        start, end = pay_cycle_bounds(txns, period_value)
        progress = cycle_period_progress_from_dates(start, end, period_value)
    else:
        period_value = default_period_value(period)
        progress = calendar_period_progress(period_value)

    rows = status_for_period(txns, budgets, period=period, period_value=period_value)

    print_kv(
        f"Budget — {period} {period_value} (day {progress['days_elapsed']} of {progress['days_in_period']}, {progress['pct_elapsed']}% through)",
        {"window": f"{progress['start']} → {progress['end']}"},
    )

    table_rows = []
    total_budget = total_spent = 0.0
    for r in rows:
        flag = ""
        if r.budget > 0 and r.pct_used > 100:
            flag = " [red]over[/red]"
        elif r.budget > 0 and r.pct_used > progress["pct_elapsed"] + 10:
            flag = " [yellow]ahead[/yellow]"
        table_rows.append((
            r.category,
            fmt_money(r.budget),
            fmt_money(r.spent),
            fmt_money(r.remaining),
            f"{r.pct_used}%{flag}",
        ))
        total_budget += r.budget
        total_spent += r.spent

    render_table(
        "By category",
        ["category", "budget", "spent", "remaining", "% used"],
        table_rows,
        footer=("TOTAL", fmt_money(total_budget), fmt_money(total_spent),
                fmt_money(total_budget - total_spent),
                f"{(100*total_spent/total_budget):.1f}%" if total_budget else "0%"),
    )
    return 0


def cmd_spend_income(args: argparse.Namespace, config: Config) -> int:
    from collections import defaultdict
    from .spending import filter_by_range, is_income
    from .store import load_categorised

    txns = load_categorised()
    if not txns:
        warn("No categorised data. Run `finance sync && finance categorize` first.")
        return 1

    txns = filter_by_range(txns, from_=args.from_, to=args.to,
                           owner=args.owner, category=args.category)
    income_txns = [t for t in txns if is_income(t)]

    if not income_txns:
        warn("No income transactions found for this range.")
        return 0

    # By source (category)
    by_source: dict[str, dict[str, Any]] = defaultdict(lambda: {"total": 0.0, "count": 0})
    for t in income_txns:
        key = t.get("final_category") or t.get("final_category_top") or "Income"
        by_source[key]["total"] += float(t.get("amount", 0.0))
        by_source[key]["count"] += 1

    source_rows = sorted(
        [(cat, v["count"], round(v["total"], 2)) for cat, v in by_source.items()],
        key=lambda r: -r[2],
    )
    render_table(
        f"Income by source — {_range_label(args)} ({len(income_txns)} txns)",
        ["source", "count", "total"],
        [(r[0], r[1], fmt_money(r[2])) for r in source_rows],
        footer=("TOTAL", sum(r[1] for r in source_rows),
                fmt_money(sum(r[2] for r in source_rows))),
    )

    # By month
    by_month: dict[str, float] = defaultdict(float)
    for t in income_txns:
        month = t.get("calendar_month", "unknown")
        by_month[month] += float(t.get("amount", 0.0))

    month_rows = [(m, fmt_money(round(v, 2))) for m, v in sorted(by_month.items())]
    if len(month_rows) > 1:
        render_table("Income by month", ["month", "total"], month_rows)

    return 0


def cmd_export(args: argparse.Namespace, config: Config) -> int:
    import csv
    import sys
    from .spending import filter_by_range
    from .store import load_categorised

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


def cmd_investments(args: argparse.Namespace, config: Config) -> int:
    from .store import load_accounts, load_all_balance_snapshots, load_categorised
    from .net_worth import (
        contributions_by_account, find_snapshot_anchor,
        first_snapshot_by_account, load_contributions_map, load_manual_accounts,
        load_manual_contributions, ledger_total_for,
    )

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

    # Build per-account anchors from earliest balance snapshots
    all_snap_rows = load_all_balance_snapshots()
    first_snaps = first_snapshot_by_account(all_snap_rows)

    # Load contribution stats from transaction history, anchored at first snapshot
    txns = load_categorised()
    contrib_map = load_contributions_map()

    # Resolve anchors: for each contributions_map entry, find its best-matching snapshot
    anchors: dict[str, dict] = {}
    for entry in contrib_map:
        acc_name = entry["account"]
        # Also search by the short "bank" name for Akahu accounts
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

            headers = ["holding", "symbol", "value", "returns", "units", "price"]
            render_table("Portfolio", headers, port_rows)

        # --- Contributions / return since first snapshot ------------------
        acc_name = acc["display_name"]
        stats = contrib_stats.get(acc_name) or contrib_stats.get(acc.get("name", ""))
        # Only use the manual ledger for accounts that have a contrib_map entry
        # (Squirrel, Whai Rawa, Sharesies). KiwiSaver accounts already get their
        # full contribution history from Akahu breakdown, so the ledger (which only
        # covers recent cycles) would give a misleading basis for those.
        in_contrib_map = any(e["account"] == acc_name for e in contrib_map)
        ledger_total = ledger_total_for(acc_name, ledger_entries) if (ledger_entries and in_contrib_map) else 0.0

        if stats or ledger_total > 0:
            current = acc["balance"]
            anchor_bal = stats.get("anchor_balance") if stats else None
            anchor_date = stats.get("anchor_date") if stats else None
            contrib_rows = []
            table_title = ""

            if anchor_bal is not None:
                # Decide whether to trust the ledger or the anchor
                # If ledger covers most of the balance, use it as the authoritative basis.
                # If anchor >> ledger (pre-ledger history), use anchor + post-snapshot ledger.
                if ledger_total > 0 and anchor_bal <= ledger_total * 1.5:
                    # Ledger is the authoritative basis (e.g. Squirrel: all contributions known)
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
                    # Anchor pre-dates ledger; use anchor + post-snapshot txn net
                    post_snap_ledger = 0.0
                    if ledger_total > 0 and stats:
                        # subtract what was contributed before/at the anchor from ledger total
                        # We approximate: if anchor_bal is a large chunk, assume pre-anchor
                        # contributions aren't in the ledger. Use net_since (txns after anchor).
                        post_snap_ledger = stats["net_since"]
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
                # No snapshot anchor but we have a ledger — use it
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
                # Fall back to raw transaction totals only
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


def cmd_net_worth(args: argparse.Namespace, config: Config) -> int:
    """Show latest net worth snapshot."""
    from .net_worth import load_snapshot_series, net_worth_totals
    from .store import load_all_balance_snapshots

    all_rows = load_all_balance_snapshots()
    if not all_rows:
        warn("No snapshots yet. Run `finance net-worth snapshot` to record your first one.")
        return 1

    series = load_snapshot_series(all_rows)
    latest = series[-1]

    print_kv(f"Net worth — {latest['date']}", {
        "assets":      fmt_money(latest["total_assets"]),
        "liabilities": fmt_money(latest["total_liabilities"]),
        "net worth":   fmt_money(latest["net_worth"]),
    })
    render_table(
        "By type",
        ["type", "balance"],
        [(t, fmt_money(b)) for t, b in sorted(latest["by_type"].items())],
    )

    # Show account detail
    date_rows = [r for r in all_rows if r.get("date") == latest["date"]]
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
    from .net_worth import (
        build_snapshot, load_manual_accounts,
        net_worth_totals, update_manual_last_value,
    )
    from .store import ensure_dirs, load_accounts, save_balance_snapshot

    ensure_dirs()
    akahu_accounts = load_accounts()
    if not akahu_accounts:
        warn("No account data. Run `finance sync` first.")
        return 1

    manual_accounts = load_manual_accounts()
    if not manual_accounts:
        warn("No manual accounts defined. Edit config/manual_balances.json.")

    # Parse optional date override
    if args.date:
        try:
            from datetime import datetime
            snapshot_date = datetime.strptime(args.date, "%Y-%m-%d").date()
        except ValueError:
            error(f"Invalid date format: {args.date!r}. Use YYYY-MM-DD.")
            return 1
    else:
        snapshot_date = date_type.today()

    info(f"\n[bold]Recording net worth snapshot — {snapshot_date.isoformat()}[/bold]")

    # Show Akahu balances (read-only, already synced)
    info("\n[cyan]Akahu accounts (from last sync):[/cyan]")
    for acc in akahu_accounts:
        info(f"  {acc.get('display_name','?'):<40} {fmt_money(acc.get('balance', 0))}")

    # Prompt for manual accounts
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

    # Persist last_value back to config so next run shows a sensible default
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
    from .net_worth import load_snapshot_series
    from .store import load_all_balance_snapshots

    all_rows = load_all_balance_snapshots()
    if not all_rows:
        warn("No snapshots yet. Run `finance net-worth snapshot` to record your first one.")
        return 1

    series = load_snapshot_series(all_rows)
    if len(series) < 2:
        info("Only one snapshot so far — record more over time to see a trend.")

    # Collect all type columns that appear
    all_types = sorted({t for s in series for t in s["by_type"]})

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

    render_table("Net worth over time", columns, rows)
    return 0


def cmd_validate(args: argparse.Namespace, config: Config) -> int:
    from .categorise import load_rules, load_taxonomy, validate_rules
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


def _pct(n: int, total: int) -> str:
    return f"{(100 * n / total):.1f}%" if total else "0%"


# ---------------------------------------------------------------------------
# main()
# ---------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    config = load_config()
    setup_logging(config.log_level)

    try:
        return args.func(args, config)
    except Exception:
        logger.exception("Command failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
