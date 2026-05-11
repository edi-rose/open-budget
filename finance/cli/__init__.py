"""CLI package — `finance` console script and `python -m finance` entry point.

Sub-modules contain the actual command implementations:

  finance/cli/sync.py        — sync, accounts
  finance/cli/categorise.py  — categorize, review
  finance/cli/spend.py       — spend (all sub-commands)
  finance/cli/budget.py      — budget
  finance/cli/investments.py — investments
  finance/cli/net_worth.py   — net-worth (snapshot, trend)
  finance/cli/export.py      — export, validate

``build_parser`` and ``main`` live here so external callers can do::

    from finance.cli import main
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
from .export import cmd_export, cmd_validate
from .investments import cmd_investments
from .net_worth import cmd_net_worth, cmd_net_worth_snapshot, cmd_net_worth_trend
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

    try:
        return args.func(args, config)
    except Exception:
        logger.exception("Command failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
