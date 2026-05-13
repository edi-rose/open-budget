"""CLI commands: debt.

Commands
--------
finance debt
    Summary card per debt + totals.

finance debt payoff <name>
    Amortisation drilldown for one debt, with optional what-if modifiers:
        --extra <amount>   add a monthly extra payment on top of the minimum
        --lump  <amount>   apply a one-off lump sum to the balance first
"""

from __future__ import annotations

import argparse
from datetime import date

from ..config import Config, current_pay_cycle
from ..reporters import fmt_money, info, print_kv, render_table, warn


def cmd_debt(args: argparse.Namespace, config: Config) -> int:
    from ..debt import (
        load_debt_payments_map,
        load_debts,
        debt_summary,
    )
    from ..store import load_all_balance_snapshots, load_categorised
    from datetime import date

    debts = load_debts()
    if not debts:
        warn(
            "No debts configured. Edit [bold]config/debts.json[/bold] — add entries "
            "with name, type, balance, rate, and monthly_payment. "
            "Run `finance debt payoff <name>` for a drilldown once added."
        )
        return 1

    debt_map = load_debt_payments_map()
    snapshots = load_all_balance_snapshots()
    latest_snapshot = snapshots[-1] if snapshots else []

    # Determine cycle window
    cycle = current_pay_cycle()
    today = date.today()
    # Cycle runs 20th-of-prev-month to 19th-of-this-month
    if today.day >= 20:
        cycle_start = today.replace(day=20).isoformat()
        next_month = (today.replace(day=28) + __import__("datetime").timedelta(days=4)).replace(day=1)
        cycle_end = next_month.replace(day=19).isoformat()
    else:
        first_of_month = today.replace(day=1)
        prev_month_end = first_of_month - __import__("datetime").timedelta(days=1)
        cycle_start = prev_month_end.replace(day=20).isoformat()
        cycle_end = today.replace(day=19).isoformat()

    try:
        txns = load_categorised()
    except Exception:
        txns = []

    summary = debt_summary(
        debts,
        latest_snapshot,
        txns,
        debt_map,
        cycle_start=cycle_start,
        cycle_end=cycle_end,
    )

    # ── Summary cards ──────────────────────────────────────────────────────
    print_kv(
        "Debt Summary",
        {
            "Total owed":          fmt_money(summary["total_owed"]),
            "Weighted avg rate":   f"{summary['weighted_avg_rate'] * 100:.2f}%",
            "Total min payments":  fmt_money(summary["total_min_payments"]) + "/mo",
            "Paid this cycle":     fmt_money(summary["total_paid_cycle"]),
        },
    )

    # ── Per-debt table ─────────────────────────────────────────────────────
    rows = []
    for d in summary["debts"]:
        mths = d["months_left"]
        payoff = d["payoff_date"] or ("—" if mths is None else "")
        if mths is None:
            payoff_str = "[red]never (payment ≤ interest)[/red]"
        elif payoff:
            payoff_str = payoff
        else:
            payoff_str = "—"

        paid_str = fmt_money(d["paid_this_cycle"]) if not d["auto_deducted"] else "[dim]auto[/dim]"
        rate_pct = f"{d['rate'] * 100:.2f}%"

        rows.append((
            d["name"],
            d["type"].replace("_", " "),
            d["lender"] or "—",
            fmt_money(d["balance"]),
            rate_pct,
            fmt_money(d["monthly_payment"]) + "/mo",
            paid_str,
            payoff_str,
        ))

    render_table(
        f"Debts  [dim](cycle {cycle})[/dim]",
        ["name", "type", "lender", "balance", "rate", "min payment", "paid cycle", "projected payoff"],
        rows,
    )
    return 0


def cmd_debt_payoff(args: argparse.Namespace, config: Config) -> int:
    from ..debt import (
        load_debts,
        load_debt_payments_map,
        resolve_current_balance,
        months_to_payoff,
        amortise,
        payoff_date_from_months,
    )
    from ..store import load_all_balance_snapshots

    debts = load_debts()
    if not debts:
        warn("No debts configured. Edit config/debts.json first.")
        return 1

    # Find the named debt
    name_lower = args.name.lower()
    debt = next((d for d in debts if d.name.lower() == name_lower), None)
    if debt is None:
        warn(f"No debt named [bold]{args.name!r}[/bold]. Known debts: " +
             ", ".join(d.name for d in debts))
        return 1

    snapshots = load_all_balance_snapshots()
    latest_snapshot = snapshots[-1] if snapshots else []
    balance = resolve_current_balance(debt, latest_snapshot)

    extra = getattr(args, "extra", 0.0) or 0.0
    lump = getattr(args, "lump", 0.0) or 0.0

    if lump:
        balance = max(0.0, balance - lump)
        info(f"[dim]After lump sum of {fmt_money(lump)}: balance → {fmt_money(balance)}[/dim]")

    effective_payment = debt.monthly_payment + extra

    info(f"\n[bold]{debt.name}[/bold]  [{debt.type.replace('_', ' ')}]")
    info(f"  Lender:   {debt.lender or '—'}")
    info(f"  Balance:  {fmt_money(balance)}")
    info(f"  Rate:     {debt.rate * 100:.2f}% p.a.")
    info(f"  Payment:  {fmt_money(effective_payment)}/mo"
         + (f"  [dim](min {fmt_money(debt.monthly_payment)} + extra {fmt_money(extra)})[/dim]" if extra else ""))
    if debt.notes:
        info(f"  Notes:    [dim]{debt.notes}[/dim]")
    info("")

    mths = months_to_payoff(balance, debt.rate, effective_payment)

    if mths is None:
        warn("Payment does not cover monthly interest — this debt will never amortise at current payment.")
        monthly_interest = balance * debt.rate / 12
        info(f"  Monthly interest: {fmt_money(monthly_interest)}")
        info(f"  Minimum to make progress: {fmt_money(monthly_interest + 1):.2f}/mo")
        return 1

    pdate = payoff_date_from_months(mths, date.today())
    info(f"[green]Projected payoff: {pdate.strftime('%B %Y')}[/green]  ({mths} months)")

    # ── What-if: minimum vs extra ──────────────────────────────────────────
    if not extra:
        # Suggest what $100 and $200 extra would save
        for bonus in (100, 200, 500):
            effective_payment_bonus = debt.monthly_payment + bonus
            mths_bonus = months_to_payoff(balance, debt.rate, effective_payment_bonus)
            if mths_bonus is not None and mths_bonus < mths:
                saved = mths - mths_bonus
                pdate_bonus = payoff_date_from_months(mths_bonus, date.today())
                info(
                    f"  [dim]+{fmt_money(bonus)}/mo → {pdate_bonus.strftime('%B %Y')} "
                    f"({saved} months sooner)[/dim]"
                )

    info("")

    # ── Amortisation schedule (yearly milestones) ──────────────────────────
    display_months = min(mths + 1, 360)
    schedule = amortise(balance, debt.rate, effective_payment, display_months)

    milestone_rows = []
    for yr in range(1, (display_months // 12) + 2):
        m_idx = yr * 12
        if m_idx > len(schedule) - 1:
            m_idx = len(schedule) - 1
        bal_at = schedule[m_idx]
        pct_paid = round((1 - bal_at / balance) * 100, 1) if balance > 0 else 100.0
        yr_date = payoff_date_from_months(m_idx, date.today())
        milestone_rows.append((
            f"{yr_date.strftime('%Y')}",
            fmt_money(bal_at),
            f"{pct_paid:.0f}%",
        ))
        if bal_at <= 0:
            break

    render_table(
        f"Amortisation — {debt.name}",
        ["year", "balance remaining", "% paid"],
        milestone_rows,
    )
    return 0
