"""Savings goal tracking — with waterfall (priority-queue) allocation.

Reads ``config/goals.json`` and the latest net-worth balance snapshots,
then computes per-goal progress using a waterfall model.

Waterfall rules
---------------
* Goals that share a **single** account are funded in list order (top =
  highest priority): Goal 1 fills to its target first; any surplus flows to
  Goal 2, and so on.  A goal blocked by an incomplete higher-priority goal is
  marked ``waiting = True``.
* Goals that span **multiple** accounts (e.g. a house deposit tracking
  KiwiSaver + Whai Rawa + Squirrel) are always **independent** — their current
  balance is the sum of all matched account balances, and they do not
  participate in any single-account waterfall.
* Goals on **different** accounts are also independent.

Goal shape (config/goals.json)
-------------------------------
Single account (original format — still works)::

    {"name": "Emergency Fund", "target": 6000, "account": "Squirrel"}

Multiple accounts — use a list::

    {
        "name": "House Deposit",
        "target": 150000,
        "accounts": ["KiwiSaver", "Whai Rawa", "Squirrel"],
        "notes":   "Combined across all savings vehicles"
    }

Both ``"account"`` (string or list) and ``"accounts"`` (list) are accepted.
Array order = priority for single-account waterfall goals.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from .config import GOALS_FILE, read_json

# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class Goal:
    name: str
    target: float
    accounts: list[str]   # one or more account substrings to match
    deadline: date | None = None
    notes: str = ""
    # Position in the goals array — determines waterfall priority
    priority: int = 0
    # Optional owner scope. None = unscoped (matches any snapshot row by account
    # name — today's behaviour, fully backward compatible).
    # A non-empty list restricts balance lookups to snapshot rows whose `owner`
    # field is in this list.
    #   owners=["edi"]           → Edi's accounts only
    #   owners=["tyla"]          → Tyla's accounts only
    #   owners=["edi", "tyla"]   → shared goal — sums across both owners
    owners: list[str] | None = None

    @property
    def is_multi_account(self) -> bool:
        return len(self.accounts) > 1

    @property
    def account(self) -> str:
        """Convenience accessor for single-account goals (backward compat)."""
        return self.accounts[0] if self.accounts else ""

    def account_display(self) -> str:
        """Human-readable account label for display."""
        return ", ".join(self.accounts)

    def owner_display(self) -> str:
        """Human-readable owner label for the goals table."""
        if not self.owners:
            return "all"
        if len(self.owners) > 1:
            return "shared"
        return self.owners[0]


@dataclass
class GoalStatus:
    goal: Goal
    current: float      # allocated/summed amount — NOT raw account balance
    as_of: date | None  # most recent snapshot date across all linked accounts
    waiting: bool = False  # True when blocked by an incomplete higher-priority goal

    @property
    def remaining(self) -> float:
        return round(max(0.0, self.goal.target - self.current), 2)

    @property
    def pct(self) -> float:
        if self.goal.target <= 0:
            return 100.0
        return round(min(100.0, 100.0 * self.current / self.goal.target), 1)

    @property
    def complete(self) -> bool:
        return self.current >= self.goal.target

    @property
    def status_label(self) -> str:
        """Human-readable status: 'done', 'active', or 'waiting'."""
        if self.complete:
            return "done"
        if self.waiting:
            return "waiting"
        return "active"

    def monthly_rate_needed(self, today: date | None = None) -> float | None:
        """Return NZD/month needed to hit the deadline from today.

        Returns None when: no deadline, already complete, waiting for a
        higher-priority goal, or the deadline has already passed.
        """
        if self.goal.deadline is None or self.complete or self.waiting:
            return None
        today = today or date.today()
        if self.goal.deadline <= today:
            return None
        months_left = (
            (self.goal.deadline.year - today.year) * 12
            + (self.goal.deadline.month - today.month)
        )
        if months_left <= 0:
            return None
        return round(self.remaining / months_left, 2)

    def projected_completion(
        self,
        snapshots: list[dict[str, Any]],
        today: date | None = None,
        prior_goals_remaining: float = 0.0,
    ) -> date | None:
        """Estimate completion month from the accounts' combined growth rate.

        For single-account waterfall goals, ``prior_goals_remaining`` is the
        total NZD still owed by all higher-priority incomplete goals — so this
        goal's start is pushed out by the time it takes to fund those first.

        Multi-account goals ignore ``prior_goals_remaining`` (they are
        independent).

        Returns None when: already complete, not enough snapshot history, or
        the combined account growth is zero/negative.
        """
        if self.complete:
            return None
        today = today or date.today()

        rate = _accounts_monthly_rate(self.goal.accounts, snapshots)
        if rate is None or rate <= 0:
            return None

        if self.goal.is_multi_account:
            # Independent goal — just project own remaining
            months_to_go = math.ceil(self.remaining / rate)
        else:
            months_to_go = math.ceil((prior_goals_remaining + self.remaining) / rate)

        year = today.year + (today.month - 1 + months_to_go) // 12
        month = (today.month - 1 + months_to_go) % 12 + 1
        return date(year, month, 1)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _account_monthly_rate(
    account_name: str, snapshots: list[dict[str, Any]]
) -> float | None:
    """Estimate monthly growth rate for a single account from its two most recent snapshots.

    Returns None when fewer than 2 data points exist or balance is not growing.
    """
    name_lower = account_name.lower()
    history = sorted(
        [
            (r["date"], float(r["balance"]))
            for r in snapshots
            if name_lower in r.get("name", "").lower()
        ],
        key=lambda x: x[0],
    )
    if len(history) < 2:
        return None
    d1_str, b1 = history[-2]
    d2_str, b2 = history[-1]
    d1 = date.fromisoformat(d1_str)
    d2 = date.fromisoformat(d2_str)
    days_diff = (d2 - d1).days
    if days_diff <= 0 or b2 <= b1:
        return None
    return (b2 - b1) / days_diff * 30.0


def _accounts_monthly_rate(
    accounts: list[str], snapshots: list[dict[str, Any]]
) -> float | None:
    """Sum the monthly growth rates across all linked accounts.

    Returns None only if every account lacks growth data.
    """
    total = 0.0
    any_data = False
    for acc in accounts:
        r = _account_monthly_rate(acc, snapshots)
        if r is not None and r > 0:
            total += r
            any_data = True
    return total if any_data else None


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------


def _parse_accounts(entry: dict[str, Any]) -> list[str]:
    """Extract account list from a goal dict — handles all three shapes:

    - ``"account": "Squirrel"``               → ['Squirrel']
    - ``"account": ["KiwiSaver", "Squirrel"]`` → ['KiwiSaver', 'Squirrel']
    - ``"accounts": ["KiwiSaver", "Squirrel"]``→ ['KiwiSaver', 'Squirrel']
    """
    # Prefer "accounts" (plural) over "account" (singular) when both present
    raw = entry.get("accounts") or entry.get("account") or []
    if isinstance(raw, str):
        return [raw] if raw else []
    if isinstance(raw, list):
        return [str(a) for a in raw if a]
    return []


def _parse_owners(entry: dict[str, Any]) -> list[str] | None:
    """Extract optional owners list from a goal dict.

    Accepts:
      - ``"owners": ["edi", "tyla"]``  → ['edi', 'tyla']
      - ``"owners": "edi"``            → ['edi']
      - key absent / null              → None  (unscoped — today's behaviour)
    """
    if "owners" not in entry or entry["owners"] is None:
        return None
    raw = entry["owners"]
    if isinstance(raw, str):
        return [raw] if raw else None
    if isinstance(raw, list):
        result = [str(o) for o in raw if o]
        return result if result else None
    return None


def load_goals(path: Path = GOALS_FILE) -> list[Goal]:
    """Return a list of Goal objects from ``config/goals.json``.

    Array order determines waterfall priority (index 0 = highest priority).
    Returns ``[]`` if the file doesn't exist yet — goals are opt-in.
    """
    raw = read_json(path)
    if raw is None:
        return []
    if not isinstance(raw, dict):
        raise RuntimeError(f"{path} must be a JSON object")
    entries = raw.get("goals", [])
    if not isinstance(entries, list):
        raise RuntimeError(f"{path}: 'goals' must be an array")

    goals: list[Goal] = []
    for idx, e in enumerate(entries):
        if not isinstance(e, dict):
            continue
        deadline_str = e.get("deadline")
        goals.append(
            Goal(
                name=str(e.get("name", "")),
                target=float(e.get("target", 0)),
                accounts=_parse_accounts(e),
                deadline=date.fromisoformat(deadline_str) if deadline_str else None,
                notes=str(e.get("notes", "")),
                priority=idx,
                owners=_parse_owners(e),
            )
        )
    return goals


# ---------------------------------------------------------------------------
# Balance lookup
# ---------------------------------------------------------------------------


def current_balance_for_account(
    account_name: str,
    snapshots: list[dict[str, Any]],
    *,
    owners: list[str] | None = None,
) -> tuple[float, date | None]:
    """Return (latest_balance, snapshot_date) for a single account substring.

    Matching is case-insensitive. When *owners* is provided, only snapshot rows
    whose ``owner`` field is in that list are considered — enabling per-user
    and shared goal balance lookups.  Returns ``(0.0, None)`` when no match.
    """
    name_lower = account_name.lower()
    matches = sorted(
        [
            (r["date"], float(r["balance"]))
            for r in snapshots
            if name_lower in r.get("name", "").lower()
            and (owners is None or r.get("owner") in owners)
        ],
        key=lambda x: x[0],
        reverse=True,
    )
    if not matches:
        return 0.0, None
    d_str, balance = matches[0]
    return balance, date.fromisoformat(d_str)


def current_balance_for_accounts(
    accounts: list[str],
    snapshots: list[dict[str, Any]],
    *,
    owners: list[str] | None = None,
) -> tuple[float, date | None]:
    """Return (sum_of_balances, most_recent_snapshot_date) across all accounts.

    Each account is matched by case-insensitive substring.  When *owners* is
    provided, only snapshot rows for those owners are considered.  The returned
    date is the most recent snapshot date seen across any of the accounts.
    """
    total = 0.0
    latest: date | None = None
    for acc in accounts:
        balance, as_of = current_balance_for_account(acc, snapshots, owners=owners)
        total += balance
        if as_of is not None and (latest is None or as_of > latest):
            latest = as_of
    return round(total, 2), latest


# ---------------------------------------------------------------------------
# Waterfall status computation
# ---------------------------------------------------------------------------


def _waterfall_key(g: Goal) -> str:
    """Group key for waterfall allocation.

    Single-account goals share a key with other goals on the same account.
    Multi-account goals get a unique key so they're always independent.
    """
    if g.is_multi_account:
        # Unique per goal — never merges with any other group
        return f"\x00multi:{g.name}"
    return g.accounts[0].lower() if g.accounts else f"\x00empty:{g.name}"


def status_for_goals(
    goals: list[Goal],
    snapshots: list[dict[str, Any]],
) -> list[GoalStatus]:
    """Return a GoalStatus for every goal, applying waterfall allocation per account.

    Single-account goals sharing the same account are processed in list order
    (= priority).  The account's raw balance is distributed top-down: Goal 1
    gets min(balance, target), Goal 2 gets min(remaining_balance, target), etc.

    Multi-account goals use the sum of all linked account balances and are
    always independent of the waterfall.
    """
    # --- Collect raw balances per waterfall group ---
    group_raw: dict[str, tuple[float, date | None]] = {}
    for g in goals:
        key = _waterfall_key(g)
        if key not in group_raw:
            group_raw[key] = current_balance_for_accounts(
                g.accounts, snapshots, owners=g.owners
            )

    # Remaining balance available to allocate within each waterfall group
    group_remaining: dict[str, float] = {k: v[0] for k, v in group_raw.items()}
    # Has any incomplete goal been seen in each group? (subsequent ones wait)
    group_has_active: dict[str, bool] = {k: False for k in group_raw}

    result: list[GoalStatus] = []
    for g in goals:
        key = _waterfall_key(g)
        raw_balance = group_remaining[key]
        as_of = group_raw[key][1]

        # Allocate up to this goal's target from what's left in the group
        allocated = min(raw_balance, g.target)
        group_remaining[key] = max(0.0, raw_balance - g.target)

        complete = allocated >= g.target

        # Multi-account goals are never "waiting" (they're independent)
        if g.is_multi_account:
            waiting = False
        else:
            waiting = group_has_active[key]

        if not complete:
            group_has_active[key] = True

        result.append(
            GoalStatus(
                goal=g,
                current=round(allocated, 2),
                as_of=as_of,
                waiting=waiting,
            )
        )

    return result


def waterfall_projected_completions(
    statuses: list[GoalStatus],
    snapshots: list[dict[str, Any]],
    today: date | None = None,
) -> dict[str, date | None]:
    """Return {goal_name: projected_completion_date} for all goals.

    For single-account waterfall goals, each goal's completion is chained:
    the projected finish date for Goal N accounts for the time needed to first
    complete Goals 1…N-1.

    Multi-account and independent goals are projected normally.
    """
    today = today or date.today()

    by_group: dict[str, list[GoalStatus]] = defaultdict(list)
    for s in statuses:
        by_group[_waterfall_key(s.goal)].append(s)

    result: dict[str, date | None] = {}

    for group_key, group in by_group.items():
        cumulative_remaining = 0.0
        for s in group:
            if s.complete:
                result[s.goal.name] = None
                continue
            proj = s.projected_completion(
                snapshots,
                today=today,
                prior_goals_remaining=cumulative_remaining,
            )
            result[s.goal.name] = proj
            cumulative_remaining += s.remaining

    return result
