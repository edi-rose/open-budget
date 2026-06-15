"""CLI commands: goals.

Commands:
    finance goals           — show all goals with waterfall progress
    finance goals set       — add or update a goal in config/goals.json
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from ..config import GOALS_FILE, Config
from ..reporters import info, warn


def cmd_goals(args: argparse.Namespace, config: Config) -> int:
    # Phase 3.4 — goals have moved into config/buckets.json.
    # `finance savings goals` is the canonical command going forward.
    # `finance goals` now delegates to it with a one-time deprecation notice.
    warn(
        "[bold]finance goals[/bold] is deprecated — goal progress now lives in "
        "[bold]finance savings goals[/bold] (sourced from config/buckets.json). "
        "Redirecting…"
    )
    from .savings import cmd_savings_goals
    return cmd_savings_goals(args, config)


def cmd_goals_set(args: argparse.Namespace, config: Config) -> int:
    """Add a new goal or update an existing one by name.

    DEPRECATED — goals are now defined as bucket targets in config/buckets.json.
    Set ``target`` and ``deadline`` fields directly on a bucket entry instead.
    This command continues to write config/goals.json for backward compatibility
    and will be removed in a future cleanup phase.
    """
    warn(
        "[bold]finance goals set[/bold] is deprecated. "
        "Edit config/buckets.json directly to set 'target' and 'deadline' on a bucket."
    )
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

    goals_list: list[dict[str, Any]] = raw.get("goals", [])
    existing = next(
        (g for g in goals_list if isinstance(g, dict) and g.get("name") == args.name),
        None,
    )

    # Normalise --account: accept one or many values → list or single string
    new_accounts: list[str] | None = None
    if args.account:
        new_accounts = args.account  # already a list from nargs='+'

    # Normalise --owners
    new_owners: list[str] | None | str = None   # None = not provided; "clear" = remove
    if hasattr(args, "owners") and args.owners is not None:
        if args.owners == ["none"]:
            new_owners = "clear"
        else:
            new_owners = [o.lower() for o in args.owners if o.lower() != "none"]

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
        if new_owners == "clear":
            existing.pop("owners", None)
        elif new_owners is not None:
            existing["owners"] = new_owners
        if args.deadline is not None:
            existing["deadline"] = None if args.deadline == "none" else args.deadline
        if args.notes is not None:
            existing["notes"] = args.notes
        info(f"Updated goal: {args.name}")
    else:
        if args.target is None:
            warn("--target is required when creating a new goal.")
            return 1
        new_goal: dict[str, Any] = {"name": args.name, "target": args.target}
        if new_accounts and len(new_accounts) == 1:
            new_goal["account"] = new_accounts[0]
        elif new_accounts:
            new_goal["accounts"] = new_accounts
        else:
            new_goal["account"] = ""
        if isinstance(new_owners, list):
            new_goal["owners"] = new_owners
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
