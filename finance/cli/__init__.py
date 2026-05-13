"""CLI package — `finance` console script and `python -m finance` entry point.

Sub-modules contain the actual command implementations:

  finance/cli/sync.py        — sync, accounts
  finance/cli/categorise.py  — categorize, review
  finance/cli/spend.py       — spend (all sub-commands)
  finance/cli/budget.py      — budget
  finance/cli/investments.py — investments
  finance/cli/net_worth.py   — net-worth (snapshot, trend)
  finance/cli/forecast.py   — forecast (net worth projections)
  finance/cli/export.py      — export, validate
  finance/cli/report.py      — report (single-file HTML dashboard)
  finance/cli/goals.py       — goals (savings goal tracking)
  finance/cli/debt.py        — debt (debt tracking and payoff projections)

``build_parser`` and ``main`` live here so external callers can do::

    from finance.cli import main

AI commentary
-------------
Any analysis command accepts ``--ai`` to append a plain-English commentary
after its normal table output.  Pass ``-m "question"`` to ask something
specific::

    finance spend --ai
    finance budget status --ai -m "am I on track to save this cycle?"
    finance net-worth --ai -m "how is my savings performing?"

Requires ``ANTHROPIC_API_KEY`` in ``.env``.  Uses Claude Haiku (~$0.001/call).
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence

from .. import __version__
from ..config import load_config, setup_logging
from .budget import cmd_budget_status
from .categorise import cmd_categorize, cmd_review
from .debt import cmd_debt, cmd_debt_payoff
from .goals import cmd_goals, cmd_goals_set
from .export import cmd_export, cmd_validate
from .investments import cmd_investments
from .forecast import cmd_forecast
from .net_worth import cmd_net_worth, cmd_net_worth_snapshot, cmd_net_worth_trend
from .report import cmd_report
from .spend import (
    cmd_spend_by_category,
    cmd_spend_cat,
    cmd_spend_cycle,
    cmd_spend_income,
    cmd_spend_month,
    cmd_spend_top_merchants,
    cmd_spend_trend,
    cmd_spend_uncategorised,
)
from .sync import cmd_accounts, cmd_sync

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
    parser.add_argument(
        "--format", dest="output_format", default="table",
        choices=["table", "json", "csv"],
        help="Output format (default: table). 'json' and 'csv' are pipe-friendly.",
    )
    parser.add_argument("--quiet", action="store_true",
                        help="Suppress section headers and decorative output.")
    parser.add_argument("--no-color", action="store_true",
                        help="Disable colour output (useful when redirecting).")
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
    _add_ai_args(p_accounts)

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
    _add_ai_args(p_spend)
    spend_sub = p_spend.add_subparsers(dest="spend_cmd", required=False, metavar="<analysis>")

    sp_month = spend_sub.add_parser("month", help="Calendar-month breakdown.")
    sp_month.add_argument("month", nargs="?", default=None,
                          help="YYYY-MM (default: current month).")
    sp_month.set_defaults(func=cmd_spend_month)
    _add_ai_args(sp_month)

    sp_cycle = spend_sub.add_parser("cycle", help="Pay-cycle (20th–19th) breakdown.")
    sp_cycle.add_argument("cycle", nargs="?", default=None,
                          help="YYYY-MM (default: current pay cycle).")
    sp_cycle.set_defaults(func=cmd_spend_cycle)
    _add_ai_args(sp_cycle)

    sp_cat = spend_sub.add_parser("by-category", help="Spend by category over a range.")
    _add_range_args(sp_cat)
    sp_cat.set_defaults(func=cmd_spend_by_category)
    _add_ai_args(sp_cat)

    sp_top = spend_sub.add_parser("top-merchants", help="Top merchants by total spend.")
    sp_top.add_argument("--n", type=int, default=10, help="Top-N (default 10).")
    _add_range_args(sp_top)
    sp_top.set_defaults(func=cmd_spend_top_merchants)
    _add_ai_args(sp_top)

    sp_trend = spend_sub.add_parser("trend", help="Per-pay-cycle spend by category.")
    sp_trend.add_argument("--months", type=int, default=6, help="Cycles back (default 6).")
    sp_trend.add_argument("--calendar", action="store_true",
                          help="Use calendar months instead of pay cycles.")
    sp_trend.set_defaults(func=cmd_spend_trend)
    _add_ai_args(sp_trend)

    sp_uncat = spend_sub.add_parser("uncategorised",
                                    help="Transactions still falling through to 'Uncategorised'.")
    _add_range_args(sp_uncat)
    sp_uncat.set_defaults(func=cmd_spend_uncategorised)
    _add_ai_args(sp_uncat)

    sp_income = spend_sub.add_parser("income", help="Income breakdown by source and month.")
    _add_range_args(sp_income)
    sp_income.set_defaults(func=cmd_spend_income)
    _add_ai_args(sp_income)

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
    _add_ai_args(sp_cat_drill)

    # ---- budget ---------------------------------------------------------
    p_budget = sub.add_parser("budget", help="Budget tracking.")
    p_budget.set_defaults(func=cmd_budget_status, cycle=False)
    _add_ai_args(p_budget)
    budget_sub = p_budget.add_subparsers(dest="budget_cmd", required=False, metavar="<view>")

    b_status = budget_sub.add_parser("status", help="Actual vs budget for current period.")
    b_status.add_argument("--cycle", action="store_true",
                          help="Use pay cycle (20th–19th) instead of calendar month.")
    b_status.set_defaults(func=cmd_budget_status)
    _add_ai_args(b_status)

    # ---- investments ----------------------------------------------------
    p_inv = sub.add_parser(
        "investments",
        help="Portfolio breakdown for KiwiSaver and Sharesies.",
    )
    p_inv.set_defaults(func=cmd_investments)
    _add_ai_args(p_inv)

    # ---- net-worth ------------------------------------------------------
    p_nw = sub.add_parser("net-worth", help="Net worth tracking.")
    p_nw.set_defaults(func=cmd_net_worth)
    _add_ai_args(p_nw)
    nw_sub = p_nw.add_subparsers(dest="nw_cmd", required=False, metavar="<view>")

    nw_snap = nw_sub.add_parser("snapshot",
                                help="Record today's net worth (prompts for manual accounts).")
    nw_snap.add_argument("--date", default=None,
                         help="Override snapshot date (YYYY-MM-DD, default: today).")
    nw_snap.set_defaults(func=cmd_net_worth_snapshot)
    # snapshot is interactive — no --ai

    nw_trend = nw_sub.add_parser("trend", help="Net worth over time.")
    nw_trend.set_defaults(func=cmd_net_worth_trend)
    _add_ai_args(nw_trend)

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

    # ---- report ---------------------------------------------------------
    p_report = sub.add_parser(
        "report",
        help="Generate a self-contained HTML report (headlines, budget bars, 6-cycle trend).",
    )
    period_grp_r = p_report.add_mutually_exclusive_group()
    period_grp_r.add_argument("--cycle", dest="cycle_label", metavar="YYYY-MM", default=None,
                              help="Pay cycle to report on (default: most recent).")
    period_grp_r.add_argument("--month", dest="month", metavar="YYYY-MM", default=None,
                              help="Calendar month to report on.")
    p_report.add_argument("--output", metavar="FILE", default=None,
                          help="Output path (default: report.html in project root).")
    p_report.add_argument("--no-open", action="store_true",
                          help="Don't auto-open the report in a browser after writing.")
    p_report.add_argument("--no-forecast", action="store_true",
                          help="Omit the net worth projection chart from the report.")
    p_report.set_defaults(func=cmd_report)

    # ---- goals ----------------------------------------------------------
    p_goals = sub.add_parser(
        "goals",
        help="Savings goal tracking — progress toward named financial targets.",
    )
    p_goals.set_defaults(func=cmd_goals)
    goals_sub = p_goals.add_subparsers(dest="goals_cmd", required=False, metavar="<action>")

    g_set = goals_sub.add_parser(
        "set",
        help="Add or update a goal in config/goals.json.",
    )
    g_set.add_argument("name", help="Goal name (creates if new, updates if existing).")
    g_set.add_argument("--target", type=float, default=None,
                       help="Target amount in NZD (required for new goals).")
    g_set.add_argument("--account", nargs="+", default=None, metavar="ACCOUNT",
                       help=(
                           "Account name substring(s) to track. Pass once for a single "
                           "account or multiple times for a multi-account goal. "
                           "E.g. --account Squirrel  or  --account KiwiSaver --account 'Whai Rawa'"
                       ))
    g_set.add_argument("--deadline", default=None, metavar="YYYY-MM-DD",
                       help="Target completion date. Pass 'none' to clear.")
    g_set.add_argument("--notes", default=None,
                       help="Free-text description.")
    g_set.set_defaults(func=cmd_goals_set)

    # ---- debt ---------------------------------------------------------------
    p_debt = sub.add_parser(
        "debt",
        help="Debt tracking — balances, rates, payoff projections.",
    )
    p_debt.set_defaults(func=cmd_debt)
    debt_sub = p_debt.add_subparsers(dest="debt_cmd", required=False, metavar="<action>")

    d_payoff = debt_sub.add_parser(
        "payoff",
        help="Drilldown amortisation schedule for one debt.",
    )
    d_payoff.add_argument("name", help="Debt name (from config/debts.json).")
    d_payoff.add_argument(
        "--extra", type=float, default=0.0, metavar="AMOUNT",
        help="Add a monthly extra payment on top of the minimum.",
    )
    d_payoff.add_argument(
        "--lump", type=float, default=0.0, metavar="AMOUNT",
        help="Apply a one-off lump sum to the balance before projecting.",
    )
    d_payoff.set_defaults(func=cmd_debt_payoff)

    # ---- forecast -----------------------------------------------------------
    p_fc = sub.add_parser(
        "forecast",
        help="Project net worth forward by scenario (conservative / moderate / aggressive).",
    )
    p_fc.add_argument("--years", type=int, default=30,
                      help="Projection horizon in years (default 30).")
    p_fc.add_argument("--cycles", type=int, default=2,
                      help="Pay cycles to average for savings rate (default 2).")
    p_fc.add_argument("--owner", default=None,
                      help="Filter transactions by owner.")
    p_fc.set_defaults(func=cmd_forecast)
    _add_ai_args(p_fc)

    return parser


def _add_range_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--from", dest="from_", default=None, help="ISO date (inclusive).")
    p.add_argument("--to", dest="to", default=None, help="ISO date (inclusive).")
    p.add_argument("--owner", default=None, help="Filter by owner.")
    p.add_argument("--category", default=None, help="Filter by category (top-level or full path).")


def _add_ai_args(p: argparse.ArgumentParser) -> None:
    """Add ``--ai`` and ``-m`` / ``--message`` to an analysis subparser."""
    p.add_argument(
        "--ai", action="store_true",
        help=(
            "Append a plain-English AI commentary after the output. "
            "Requires ANTHROPIC_API_KEY in .env."
        ),
    )
    p.add_argument(
        "-m", "--message", dest="ai_message", default=None, metavar="TEXT",
        help="Custom question or focus for the AI commentary (use with --ai).",
    )


# ---------------------------------------------------------------------------
# main()
# ---------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    config = load_config()
    setup_logging(config.log_level)

    # Apply output-mode flags before dispatch so commands can read them.
    from ..reporters import set_format as _set_format
    from ..reporters import set_quiet as _set_quiet
    _set_format(getattr(args, "output_format", "table"))
    _set_quiet(getattr(args, "quiet", False))
    if getattr(args, "no_color", False):
        from ..reporters import console as _console
        _console.no_color = True

    use_ai = getattr(args, "ai", False)
    ai_message = (getattr(args, "ai_message", None) or "").strip()

    try:
        if not use_ai:
            return args.func(args, config)

        # --ai path --------------------------------------------------------
        # Enable Rich's built-in recording so output keeps flowing to the
        # terminal while we also capture a plain-text copy for the model.
        from ..ai import generate_commentary, is_enabled
        from ..reporters import console as _console

        if not is_enabled():
            from ..reporters import warn as _warn
            _warn("--ai ignored: ANTHROPIC_API_KEY is not set in .env.")
            return args.func(args, config)

        _console.record = True
        try:
            rc = args.func(args, config)
        finally:
            context_text = _console.export_text(clear=True)
            _console.record = False

        if rc != 0:
            return rc

        # Build a human-readable label so the model knows which view it's
        # commenting on (e.g. "finance spend cycle 2026-04").
        cmd_parts = ["finance", args.command]
        for sub_attr in ("spend_cmd", "budget_cmd", "nw_cmd", "goals_cmd", "debt_cmd", "forecast_cmd"):
            val = getattr(args, sub_attr, None)
            if val:
                cmd_parts.append(val)
                break
        command_hint = " ".join(cmd_parts)

        _console.rule("[dim]AI[/dim]")
        try:
            commentary = generate_commentary(context_text, command_hint, ai_message)
            _console.print(commentary)
        except RuntimeError as exc:
            from ..reporters import warn as _warn
            _warn(f"AI commentary failed: {exc}")
        _console.rule()

        return rc

    except Exception:
        logger.exception("Command failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
