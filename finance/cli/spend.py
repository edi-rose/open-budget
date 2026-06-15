"""CLI commands: all spend sub-commands."""

from __future__ import annotations

import argparse

from ..config import Config, current_pay_cycle, get_all_owners, get_owner_periods, to_calendar_month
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


def _render_period(period_label: str, period_value: str, slice_: list, owner: str | None = None) -> int:
    from ..spending import period_summary
    summary = period_summary(slice_)
    t = summary["totals"]
    owner_tag = f" [{owner}]" if owner else ""
    print_kv(f"{period_label} — {period_value}{owner_tag}", {
        "spend":  f"{fmt_money(t['spend_total'])}  ({t['spend_count']} txns)",
        "income": f"{fmt_money(t['income_total'])}  ({t['income_count']} payments)",
        "net":    fmt_money(t["net"]),
    })
    income_txns = summary.get("income_txns", [])
    if income_txns:
        render_table(
            "Income payments",
            ["date", "source", "description", "amount"],
            [
                (
                    p["date"],
                    p["source"],
                    p["description"][:40],
                    fmt_money(p["amount"]),
                )
                for p in income_txns
            ],
        )
    render_table(
        "By top-level category",
        ["category", "count", "total"],
        [(r["category"], r["count"], fmt_money(r["total"])) for r in summary["by_category"]],
    )
    render_table(
        "Top 10 merchants",
        ["merchant", "count", "total"],
        [(r["merchant"][:40], r["count"], fmt_money(r["total"])) for r in summary["top_merchants"]],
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


def _spend_for_owner(
    txns: list,
    owner: str,
    period: str,
    explicit_value: str | None = None,
) -> int:
    """Render one owner's spend summary for the given period type.

    Parameters
    ----------
    txns:
        Full categorised transaction list.
    owner:
        The owner to filter to.
    period:
        ``"cycle"`` or ``"calendar"``.
    explicit_value:
        A specific YYYY-MM value to use instead of the current period.
        Passed through from ``--cycle`` / ``--month`` args when provided.
    """
    from datetime import date

    from ..spending import (
        current_pay_cycle_from_data,
        filter_by_calendar_month,
        filter_by_pay_cycle,
        pay_date_for_cycle,
    )

    if period == "cycle":
        yyyymm = explicit_value or current_pay_cycle_from_data(txns, owner=owner) or current_pay_cycle()
        slice_ = filter_by_pay_cycle(txns, yyyymm, owner=owner)
        if not slice_:
            warn(f"No transactions for pay cycle {yyyymm} [{owner}].")
            return 0
        pay_date = pay_date_for_cycle(txns, yyyymm, owner=owner) or yyyymm
        return _render_period(f"Pay cycle {yyyymm} (paid {pay_date})", yyyymm, slice_)
    else:
        yyyymm = explicit_value or to_calendar_month(date.today())
        slice_ = filter_by_calendar_month(txns, yyyymm, owner=owner)
        if not slice_:
            warn(f"No transactions for calendar month {yyyymm} [{owner}].")
            return 0
        return _render_period("Calendar month", yyyymm, slice_)


def cmd_spend_month(args: argparse.Namespace, config: Config) -> int:
    """``finance spend month`` — calendar-month breakdown.

    When no ``--owner`` is given, loops over all owners (each gets their own
    section header). When ``--owner`` is given, shows only that owner.
    """
    from datetime import date

    txns = _load_categorised_or_warn()
    if txns is None:
        return 1

    requested_owner: str | None = args.owner
    owners = [requested_owner] if requested_owner else get_all_owners()
    explicit_month = getattr(args, "month", None) or to_calendar_month(date.today())

    rc = 0
    for owner in owners:
        if len(owners) > 1:
            console.rule(f"[bold]{owner.title()}[/bold]")
        result = _spend_for_owner(txns, owner, "calendar", explicit_month)
        if result != 0:
            rc = result
    return rc


def cmd_spend_cycle(args: argparse.Namespace, config: Config) -> int:
    """``finance spend`` / ``finance spend cycle`` — pay-cycle breakdown.

    When invoked as the bare ``finance spend`` default (no subcommand), each
    owner is shown using their **preferred period** — cycle for Edi, calendar
    month for Tyla.  When invoked as the explicit ``finance spend cycle``
    subcommand, all owners are shown using cycle period regardless.

    When ``--owner`` is given in either case, only that owner is shown.
    """
    from ..budget import period_for_owner

    txns = _load_categorised_or_warn()
    if txns is None:
        return 1

    requested_owner: str | None = args.owner
    owners = [requested_owner] if requested_owner else get_all_owners()

    # Distinguish bare `finance spend` (spend_cmd is None) from explicit
    # `finance spend cycle` so we know whether to respect per-user periods.
    is_default_view = getattr(args, "spend_cmd", None) is None
    owner_periods = get_owner_periods() if is_default_view else {}
    explicit_cycle = getattr(args, "cycle", None)

    rc = 0
    for owner in owners:
        if len(owners) > 1:
            console.rule(f"[bold]{owner.title()}[/bold]")

        # Determine period type for this owner
        if is_default_view:
            period = period_for_owner(owner, "cycle", owner_periods)
        else:
            period = "cycle"

        result = _spend_for_owner(txns, owner, period, explicit_cycle)
        if result != 0:
            rc = result

    return rc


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
        cycle = args.cycle or current_pay_cycle_from_data(txns, owner=args.owner or get_all_owners()[0]) or current_pay_cycle()
        slice_ = filter_by_pay_cycle(txns, cycle, owner=args.owner)
        pay_date = pay_date_for_cycle(txns, cycle, owner=args.owner) or cycle
        period_label = f"pay cycle {cycle} (paid {pay_date})"

    if args.owner:
        period_label += f" [{args.owner}]"

    cat_lower = args.category.lower()
    cat_txns = [
        t for t in slice_
        if (t.get("final_category_top") or "").lower() == cat_lower and is_spend(t)
    ]
    if args.owner:
        cat_txns = [t for t in cat_txns if t.get("owner") == args.owner]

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
        from ..store import load_accounts, load_transactions, save_categorised
        from ..transfers import classify_with_accounts, load_transfer_rules
        rules = load_rules()
        akahu_map = load_akahu_map()
        raw_all = load_transactions()
        accounts = load_accounts()
        transfer_rules = load_transfer_rules()
        raw_all = classify_with_accounts(raw_all, accounts, transfer_rules)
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
    """``finance spend trend`` — per-period spend by category.

    When no ``--owner`` is given, shows each owner's trend separately with a
    section header, using their preferred period type (cycle / calendar).
    When ``--calendar`` is passed explicitly, all owners use calendar months.
    When ``--owner`` is given, shows only that owner.
    """
    from ..budget import period_for_owner
    from ..spending import trend_by_category

    txns = _load_categorised_or_warn()
    if txns is None:
        return 1

    requested_owner: str | None = args.owner
    owners = [requested_owner] if requested_owner else get_all_owners()
    force_calendar: bool = getattr(args, "calendar", False)
    owner_periods = get_owner_periods() if not force_calendar else {}

    rc = 0
    for owner in owners:
        if len(owners) > 1:
            console.rule(f"[bold]{owner.title()}[/bold]")

        period = "calendar" if force_calendar else period_for_owner(owner, "cycle", owner_periods)
        matrix = trend_by_category(txns, months=args.months, period=period, top_level_only=True, owner=owner)
        periods = matrix["periods"]
        if not periods:
            warn(f"No trend data for {owner}.")
            continue

        columns = ["category", *periods, "TOTAL"]
        rows = []
        for r in matrix["rows"]:
            cells = [fmt_money(r[p]) for p in periods]
            total = sum(r[p] for p in periods)
            rows.append((r["category"], *cells, fmt_money(total)))
        render_table(f"Spend trend — last {len(periods)} {period} periods", columns, rows)

    return rc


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
