"""CLI commands: all spend sub-commands."""

from __future__ import annotations

import argparse

from ..config import Config, current_pay_cycle, to_calendar_month
from ..reporters import console, fmt_money, info, print_kv, render_table, warn

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _load_categorised_or_warn() -> list | None:
    from ..store import load_categorised
    txns = load_categorised()
    if not txns:
        warn("No categorised data. Run `finance sync && finance categorize` first.")
        return None
    return txns


def _render_period(period_label: str, period_value: str, slice_: list) -> int:
    from ..spending import by_category, by_top_merchant, totals
    t = totals(slice_)
    print_kv(f"{period_label} — {period_value}", {
        "spend":  f"{fmt_money(t['spend_total'])}  ({t['spend_count']} txns)",
        "income": f"{fmt_money(t['income_total'])}  ({t['income_count']} txns)",
        "net":    fmt_money(t["net"]),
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


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def cmd_spend_month(args: argparse.Namespace, config: Config) -> int:
    from datetime import date

    from ..spending import filter_by_calendar_month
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
    from ..spending import current_pay_cycle_from_data, filter_by_pay_cycle, pay_date_for_cycle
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
    from ..spending import (
        current_pay_cycle_from_data,
        filter_by_calendar_month,
        filter_by_pay_cycle,
        is_spend,
        pay_date_for_cycle,
    )

    txns = _load_categorised_or_warn()
    if txns is None:
        return 1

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

    from ..categorise import load_taxonomy
    from ..review import (
        append_rule_to_config,
        default_pattern_for,
        numbered_top_categories,
        resolve_input_to_category,
    )

    taxonomy = load_taxonomy()
    top_cats = numbered_top_categories(taxonomy)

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
        from ..categorise import (
            apply_rules,
            assign_pay_cycles_from_salary,
            load_akahu_map,
            load_rules,
        )
        from ..store import load_transactions, save_categorised
        rules = load_rules()
        akahu_map = load_akahu_map()
        raw_all = load_transactions()
        result = apply_rules(raw_all, rules, akahu_map=akahu_map)
        result = assign_pay_cycles_from_salary(result)
        save_categorised(result)
        info(f"Added {rules_added} rule(s) — re-categorised {len(result)} transactions.")


def cmd_spend_by_category(args: argparse.Namespace, config: Config) -> int:
    from ..spending import by_category, filter_by_range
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
    from ..spending import by_top_merchant, filter_by_range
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
    from ..spending import trend_by_category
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


def cmd_spend_uncategorised(args: argparse.Namespace, config: Config) -> int:
    from ..spending import filter_by_range
    from ..store import load_categorised
    txns = load_categorised()
    if not txns:
        warn("No categorised data. Run `finance sync && finance categorize` first.")
        return 1

    uncat = [t for t in txns if t.get("category_source") == "default"]
    uncat = filter_by_range(uncat, from_=args.from_, to=args.to,
                            owner=args.owner, category=args.category)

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


def cmd_spend_income(args: argparse.Namespace, config: Config) -> int:
    from collections import defaultdict
    from typing import Any

    from ..spending import filter_by_range, is_income
    from ..store import load_categorised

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

    by_month: dict[str, float] = defaultdict(float)
    for t in income_txns:
        month = t.get("calendar_month", "unknown")
        by_month[month] += float(t.get("amount", 0.0))

    month_rows = [(m, fmt_money(round(v, 2))) for m, v in sorted(by_month.items())]
    if len(month_rows) > 1:
        render_table("Income by month", ["month", "total"], month_rows)

    return 0
