"""CLI commands: goals.

Commands:
    finance goals           — show all goals with waterfall progress
    finance goals set       — add or update a goal in config/goals.json
"""

from __future__ import annotations

import argparse
import json

from ..config import GOALS_FILE, Config
from ..reporters import fmt_money, info, print_kv, render_table, warn


def cmd_goals(args: argparse.Namespace, config: Config) -> int:
    from ..goals import load_goals, status_for_goals, waterfall_projected_completions
    from ..store import load_all_balance_snapshots

    goals = load_goals()
    if not goals:
        warn(
            "No goals defined. Edit config/goals.json — add entries with "
            "name, target, and account (a substring of a name shown by "
            "`finance net-worth snapshot`). List order = priority."
        )
        return 1

    snapshots = load_all_balance_snapshots()
    statuses = status_for_goals(goals, snapshots)
    projections = waterfall_projected_completions(statuses, snapshots)

    rows = []
    for i, s in enumerate(statuses):
        priority_str = f"#{i + 1}"

        # Status badge
        if s.complete:
            status_str = "[green]done ✓[/green]"
        elif s.waiting:
            status_str = "[dim]waiting[/dim]"
        else:
            status_str = "[cyan]active[/cyan]"

        # ASCII progress bar (20 chars wide)
        bar_width = 20
        filled = round(s.pct / 100 * bar_width)
        if s.complete:
            bar_colour = "green"
        elif s.waiting:
            bar_colour = "dim"
        else:
            bar_colour = "cyan"
        bar = f"[{bar_colour}]" + "█" * filled + "[/]" + "[dim]░[/dim]" * (bar_width - filled)

        # % — coloured to match status
        if s.complete:
            pct_str = f"[green]{s.pct:.0f}%[/green]"
        elif s.waiting:
            pct_str = f"[dim]{s.pct:.0f}%[/dim]"
        else:
            pct_str = f"[cyan]{s.pct:.0f}%[/cyan]"

        # Deadline
        deadline_str = s.goal.deadline.isoformat() if s.goal.deadline else "—"

        # Monthly rate needed (only meaningful for active goals)
        rate = s.monthly_rate_needed()
        rate_str = fmt_money(rate) + "/mo" if rate else "—"

        # Chained projected completion
        proj = projections.get(s.goal.name)
        proj_str = proj.strftime("%Y-%m") if proj else ("—" if not s.complete else "[green]done ✓[/green]")

        # Snapshot date
        as_of_str = s.as_of.isoformat() if s.as_of else "[red]no data[/red]"

        account_str = s.goal.account_display()

        rows.append((
            priority_str,
            s.goal.name,
            f"[dim]{account_str}[/dim]",
            fmt_money(s.current),
            fmt_money(s.goal.target),
            pct_str,
            bar,
            deadline_str,
            rate_str,
            proj_str,
            f"[dim]{as_of_str}[/dim]",
        ))

    render_table(
        "Savings Goals  [dim](list order = priority — reorder in config/goals.json to change)[/dim]",
        ["#", "goal", "account(s)", "saved", "target", "%", "progress", "deadline", "needed/mo", "projected", "as of"],
        rows,
    )
    return 0


def cmd_goals_set(args: argparse.Namespace, config: Config) -> int:
    """Add a new goal or update an existing one by name."""
    from ..config import read_json

    raw = read_json(GOALS_FILE)
    if raw is None:
        raw = {
            "_comment": (
                "Savings goals. Array order = priority. "
                "Goals sharing the same account use a waterfall: "
                "Goal 1 fills first, surplus flows to Goal 2, etc."
            ),
            "goals": [],
        }

    goals_list: list = raw.get("goals", [])
    existing = next(
        (g for g in goals_list if isinstance(g, dict) and g.get("name") == args.name),
        None,
    )

    # Normalise --account: accept one or many values → list or single string
    new_accounts: list[str] | None = None
    if args.account:
        new_accounts = args.account  # already a list from nargs='+'

    if existing is not None:
        if args.target is not None:
            existing["target"] = args.target
        if new_accounts is not None:
            # Store as single string when only one account, list when multiple
            existing.pop("account", None)
            existing.pop("accounts", None)
            if len(new_accounts) == 1:
                existing["account"] = new_accounts[0]
            else:
                existing["accounts"] = new_accounts
        if args.deadline is not None:
            existing["deadline"] = None if args.deadline == "none" else args.deadline
        if args.notes is not None:
            existing["notes"] = args.notes
        info(f"Updated goal: {args.name}")
    else:
        if args.target is None:
            warn("--target is required when creating a new goal.")
            return 1
        new_goal: dict = {"name": args.name, "target": args.target}
        if new_accounts and len(new_accounts) == 1:
            new_goal["account"] = new_accounts[0]
        elif new_accounts:
            new_goal["accounts"] = new_accounts
        else:
            new_goal["account"] = ""
        if args.deadline:
            new_goal["deadline"] = args.deadline
        if args.notes:
            new_goal["notes"] = args.notes
        goals_list.append(new_goal)
        raw["goals"] = goals_list
        info(
            f"Added goal: {args.name}  "
            f"[dim](priority #{len(goals_list)} — move up in config/goals.json to raise priority)[/dim]"
        )

    GOALS_FILE.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n")
    return 0
