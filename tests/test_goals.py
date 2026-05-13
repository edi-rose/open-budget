"""Tests for finance/goals.py — Goal/GoalStatus dataclasses, load_goals,
current_balance_for_account, waterfall status_for_goals, and projection helpers."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from finance.goals import (
    Goal,
    GoalStatus,
    current_balance_for_account,
    current_balance_for_accounts,
    load_goals,
    status_for_goals,
    waterfall_projected_completions,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _snapshot(name: str, balance: float, dt: str = "2026-05-09") -> dict:
    return {"date": dt, "name": name, "balance": balance, "type": "cash", "owner": "edi"}


def _goal(
    name: str = "Trip",
    target: float = 5000.0,
    account: str = "Savings",
    accounts: list[str] | None = None,
    deadline: date | None = None,
    notes: str = "",
    priority: int = 0,
) -> Goal:
    return Goal(
        name=name, target=target,
        accounts=accounts if accounts is not None else [account],
        deadline=deadline, notes=notes, priority=priority,
    )


# ---------------------------------------------------------------------------
# load_goals
# ---------------------------------------------------------------------------


def test_load_goals_basic(tmp_path: Path):
    data = {
        "goals": [
            {"name": "Japan Trip", "target": 5000, "account": "Squirrel", "deadline": "2027-06-01"},
            {"name": "Emergency Fund", "target": 10000, "account": "Co-op"},
        ]
    }
    p = tmp_path / "goals.json"
    p.write_text(json.dumps(data))
    goals = load_goals(p)
    assert len(goals) == 2
    assert goals[0].name == "Japan Trip"
    assert goals[0].target == 5000.0
    assert goals[0].deadline == date(2027, 6, 1)
    assert goals[1].deadline is None


def test_load_goals_priority_matches_list_order(tmp_path: Path):
    data = {"goals": [
        {"name": "First", "target": 1000, "account": "Savings"},
        {"name": "Second", "target": 2000, "account": "Savings"},
        {"name": "Third", "target": 3000, "account": "Savings"},
    ]}
    p = tmp_path / "goals.json"
    p.write_text(json.dumps(data))
    goals = load_goals(p)
    assert goals[0].priority == 0
    assert goals[1].priority == 1
    assert goals[2].priority == 2


def test_load_goals_missing_file(tmp_path: Path):
    goals = load_goals(tmp_path / "nonexistent.json")
    assert goals == []


def test_load_goals_empty_array(tmp_path: Path):
    p = tmp_path / "goals.json"
    p.write_text(json.dumps({"goals": []}))
    assert load_goals(p) == []


def test_load_goals_invalid_root(tmp_path: Path):
    p = tmp_path / "goals.json"
    p.write_text(json.dumps([1, 2, 3]))
    with pytest.raises(RuntimeError, match="must be a JSON object"):
        load_goals(p)


def test_load_goals_skips_non_dict_entries(tmp_path: Path):
    data = {"goals": [{"name": "Good", "target": 1000, "account": "Savings"}, "bad", 42]}
    p = tmp_path / "goals.json"
    p.write_text(json.dumps(data))
    goals = load_goals(p)
    assert len(goals) == 1
    assert goals[0].name == "Good"


def test_load_goals_optional_notes(tmp_path: Path):
    data = {"goals": [{"name": "Car", "target": 8000, "account": "Savings", "notes": "Second hand"}]}
    p = tmp_path / "goals.json"
    p.write_text(json.dumps(data))
    goals = load_goals(p)
    assert goals[0].notes == "Second hand"


# ---------------------------------------------------------------------------
# current_balance_for_account
# ---------------------------------------------------------------------------


def test_current_balance_exact_match():
    snaps = [_snapshot("Squirrel", 6000.0)]
    balance, as_of = current_balance_for_account("Squirrel", snaps)
    assert balance == pytest.approx(6000.0)
    assert as_of == date(2026, 5, 9)


def test_current_balance_case_insensitive_substring():
    snaps = [_snapshot("The Co-operative Bank — Savings Account", 1234.56)]
    balance, _ = current_balance_for_account("co-operative bank", snaps)
    assert balance == pytest.approx(1234.56)


def test_current_balance_uses_latest_date():
    snaps = [
        _snapshot("Squirrel", 5000.0, "2026-03-01"),
        _snapshot("Squirrel", 6200.0, "2026-05-09"),
    ]
    balance, as_of = current_balance_for_account("Squirrel", snaps)
    assert balance == pytest.approx(6200.0)
    assert as_of == date(2026, 5, 9)


def test_current_balance_no_match():
    snaps = [_snapshot("Other Account", 500.0)]
    balance, as_of = current_balance_for_account("Squirrel", snaps)
    assert balance == pytest.approx(0.0)
    assert as_of is None


def test_current_balance_empty_snapshots():
    balance, as_of = current_balance_for_account("Squirrel", [])
    assert balance == 0.0
    assert as_of is None


# ---------------------------------------------------------------------------
# GoalStatus properties
# ---------------------------------------------------------------------------


def test_goal_status_pct_zero():
    gs = GoalStatus(goal=_goal(target=5000), current=0.0, as_of=None)
    assert gs.pct == pytest.approx(0.0)
    assert gs.remaining == pytest.approx(5000.0)
    assert not gs.complete
    assert gs.status_label == "active"


def test_goal_status_pct_half():
    gs = GoalStatus(goal=_goal(target=5000), current=2500.0, as_of=None)
    assert gs.pct == pytest.approx(50.0)
    assert gs.remaining == pytest.approx(2500.0)


def test_goal_status_pct_over_100_capped():
    gs = GoalStatus(goal=_goal(target=1000), current=1500.0, as_of=None)
    assert gs.pct == pytest.approx(100.0)
    assert gs.remaining == pytest.approx(0.0)
    assert gs.complete
    assert gs.status_label == "done"


def test_goal_status_zero_target():
    gs = GoalStatus(goal=_goal(target=0), current=0.0, as_of=None)
    assert gs.pct == pytest.approx(100.0)


def test_goal_status_waiting_label():
    gs = GoalStatus(goal=_goal(target=5000), current=0.0, as_of=None, waiting=True)
    assert gs.status_label == "waiting"


# ---------------------------------------------------------------------------
# Waterfall allocation — status_for_goals
# ---------------------------------------------------------------------------


def test_waterfall_two_goals_first_incomplete():
    """Account has $4000; Goal 1 needs $6000, Goal 2 needs $5000.
    Goal 1 gets $4000 (all of it), Goal 2 gets $0 and is waiting."""
    goals = [
        Goal(name="G1", target=6000.0, accounts=["Squirrel"], priority=0),
        Goal(name="G2", target=5000.0, accounts=["Squirrel"], priority=1),
    ]
    snaps = [_snapshot("Squirrel", 4000.0)]
    statuses = status_for_goals(goals, snaps)

    assert statuses[0].current == pytest.approx(4000.0)
    assert not statuses[0].complete
    assert not statuses[0].waiting

    assert statuses[1].current == pytest.approx(0.0)
    assert statuses[1].waiting is True


def test_waterfall_first_goal_complete():
    """Account has $7000; Goal 1 needs $6000 (done), Goal 2 gets $1000 surplus."""
    goals = [
        Goal(name="G1", target=6000.0, accounts=["Squirrel"], priority=0),
        Goal(name="G2", target=5000.0, accounts=["Squirrel"], priority=1),
    ]
    snaps = [_snapshot("Squirrel", 7000.0)]
    statuses = status_for_goals(goals, snaps)

    assert statuses[0].current == pytest.approx(6000.0)
    assert statuses[0].complete
    assert not statuses[0].waiting

    assert statuses[1].current == pytest.approx(1000.0)
    assert not statuses[1].waiting  # G1 is complete, so G2 is active


def test_waterfall_both_complete():
    """Account has $12000; both goals complete."""
    goals = [
        Goal(name="G1", target=6000.0, accounts=["Squirrel"], priority=0),
        Goal(name="G2", target=5000.0, accounts=["Squirrel"], priority=1),
    ]
    snaps = [_snapshot("Squirrel", 12000.0)]
    statuses = status_for_goals(goals, snaps)

    assert statuses[0].complete
    assert statuses[1].complete
    assert not statuses[1].waiting


def test_waterfall_three_goals_queue():
    """$8000 across three $5000 goals: G1 done, G2 active with $3000, G3 waiting."""
    goals = [
        Goal(name="G1", target=5000.0, accounts=["Squirrel"], priority=0),
        Goal(name="G2", target=5000.0, accounts=["Squirrel"], priority=1),
        Goal(name="G3", target=5000.0, accounts=["Squirrel"], priority=2),
    ]
    snaps = [_snapshot("Squirrel", 8000.0)]
    statuses = status_for_goals(goals, snaps)

    assert statuses[0].complete and not statuses[0].waiting
    assert statuses[1].current == pytest.approx(3000.0) and not statuses[1].waiting
    assert statuses[2].current == pytest.approx(0.0) and statuses[2].waiting


def test_waterfall_independent_accounts():
    """Goals on different accounts are independent — no waterfall."""
    goals = [
        Goal(name="G1", target=5000.0, accounts=["Squirrel"], priority=0),
        Goal(name="G2", target=10000.0, accounts=["Co-op"], priority=1),
    ]
    snaps = [
        _snapshot("Squirrel", 3000.0),
        _snapshot("The Co-operative Bank Account", 8000.0),
    ]
    statuses = status_for_goals(goals, snaps)

    assert statuses[0].current == pytest.approx(3000.0)
    assert not statuses[0].waiting
    assert statuses[1].current == pytest.approx(8000.0)
    assert not statuses[1].waiting   # different account — not affected by G1


def test_waterfall_zero_balance():
    goals = [
        Goal(name="G1", target=6000.0, accounts=["Squirrel"], priority=0),
        Goal(name="G2", target=5000.0, accounts=["Squirrel"], priority=1),
    ]
    statuses = status_for_goals(goals, [_snapshot("Squirrel", 0.0)])
    assert statuses[0].current == pytest.approx(0.0)
    assert statuses[1].current == pytest.approx(0.0)
    assert statuses[1].waiting


def test_status_for_goals_empty():
    assert status_for_goals([], []) == []


def test_status_for_goals_no_matching_account():
    goals = [Goal(name="X", target=1000.0, accounts=["NoSuchBank"], deadline=None)]
    statuses = status_for_goals(goals, [_snapshot("Different Bank", 9000.0)])
    assert statuses[0].current == pytest.approx(0.0)
    assert statuses[0].pct == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# monthly_rate_needed — waiting goals return None
# ---------------------------------------------------------------------------


def test_monthly_rate_needed_with_deadline():
    g = _goal(target=5000, deadline=date(2026, 11, 1))
    gs = GoalStatus(goal=g, current=2000.0, as_of=None)
    rate = gs.monthly_rate_needed(today=date(2026, 5, 1))
    assert rate == pytest.approx(500.0)


def test_monthly_rate_needed_no_deadline():
    gs = GoalStatus(goal=_goal(target=5000, deadline=None), current=1000.0, as_of=None)
    assert gs.monthly_rate_needed() is None


def test_monthly_rate_needed_already_complete():
    g = _goal(target=5000, deadline=date(2027, 1, 1))
    gs = GoalStatus(goal=g, current=5000.0, as_of=None)
    assert gs.monthly_rate_needed() is None


def test_monthly_rate_needed_waiting_goal_returns_none():
    """Waiting goals shouldn't show a rate — they can't receive contributions yet."""
    g = _goal(target=5000, deadline=date(2027, 6, 1))
    gs = GoalStatus(goal=g, current=0.0, as_of=None, waiting=True)
    assert gs.monthly_rate_needed() is None


def test_monthly_rate_needed_deadline_passed():
    g = _goal(target=5000, deadline=date(2025, 1, 1))
    gs = GoalStatus(goal=g, current=2000.0, as_of=None)
    assert gs.monthly_rate_needed(today=date(2026, 5, 1)) is None


# ---------------------------------------------------------------------------
# projected_completion (single goal)
# ---------------------------------------------------------------------------


def test_projected_completion_basic():
    g = _goal(target=12000, account="Savings")
    snaps = [
        _snapshot("Savings Account", 6000.0, "2026-03-01"),
        _snapshot("Savings Account", 7000.0, "2026-04-01"),   # +$1000/mo
    ]
    gs = GoalStatus(goal=g, current=7000.0, as_of=date(2026, 4, 1))
    proj = gs.projected_completion(snaps, today=date(2026, 4, 1))
    assert proj is not None
    assert proj <= date(2026, 10, 1)


def test_projected_completion_already_complete():
    g = _goal(target=5000)
    gs = GoalStatus(goal=g, current=5500.0, as_of=None)
    assert gs.projected_completion([]) is None


def test_projected_completion_no_snapshots():
    g = _goal(target=5000, account="Savings")
    gs = GoalStatus(goal=g, current=1000.0, as_of=None)
    assert gs.projected_completion([]) is None


def test_projected_completion_flat_balance():
    g = _goal(target=5000, account="Savings")
    snaps = [
        _snapshot("Savings Account", 3000.0, "2026-03-01"),
        _snapshot("Savings Account", 3000.0, "2026-04-01"),
    ]
    gs = GoalStatus(goal=g, current=3000.0, as_of=None)
    assert gs.projected_completion(snaps) is None


def test_projected_completion_declining_balance():
    g = _goal(target=5000, account="Savings")
    snaps = [
        _snapshot("Savings Account", 4000.0, "2026-03-01"),
        _snapshot("Savings Account", 3500.0, "2026-04-01"),
    ]
    gs = GoalStatus(goal=g, current=3500.0, as_of=None)
    assert gs.projected_completion(snaps) is None


def test_projected_completion_with_prior_remaining():
    """prior_goals_remaining pushes out the completion date."""
    g = _goal(target=5000, account="Savings")
    snaps = [
        _snapshot("Savings Account", 3000.0, "2026-03-01"),
        _snapshot("Savings Account", 4000.0, "2026-04-01"),   # $1000/mo
    ]
    gs = GoalStatus(goal=g, current=0.0, as_of=None)

    # Without prior: 5000 remaining / $1000/mo = 5 months
    proj_no_prior = gs.projected_completion(snaps, today=date(2026, 5, 1), prior_goals_remaining=0)

    # With $3000 of prior goals ahead: (3000 + 5000) / $1000 = 8 months
    proj_with_prior = gs.projected_completion(snaps, today=date(2026, 5, 1), prior_goals_remaining=3000)

    assert proj_with_prior is not None and proj_no_prior is not None
    assert proj_with_prior > proj_no_prior


# ---------------------------------------------------------------------------
# waterfall_projected_completions (chained)
# ---------------------------------------------------------------------------


def test_waterfall_projected_completions_chains_correctly():
    """Goal 1 active (2000 remaining), Goal 2 waiting (5000 remaining).
    At $1000/mo: G1 completes in ~2 months, G2 in ~7 months total."""
    goals = [
        Goal(name="G1", target=6000.0, accounts=["Squirrel"], priority=0),
        Goal(name="G2", target=5000.0, accounts=["Squirrel"], priority=1),
    ]
    snaps_trajectory = [
        _snapshot("Squirrel", 3000.0, "2026-03-01"),
        _snapshot("Squirrel", 4000.0, "2026-04-01"),   # $1000/mo growth
    ]
    # Allocated: G1 gets 4000, G2 gets 0
    statuses = status_for_goals(goals, snaps_trajectory)
    assert not statuses[0].complete
    assert statuses[1].waiting

    projs = waterfall_projected_completions(statuses, snaps_trajectory, today=date(2026, 4, 1))

    g1_proj = projs["G1"]
    g2_proj = projs["G2"]

    assert g1_proj is not None
    assert g2_proj is not None
    # G2 must finish after G1
    assert g2_proj > g1_proj


def test_waterfall_projected_completions_complete_goal_returns_none():
    goals = [
        Goal(name="G1", target=3000.0, accounts=["Squirrel"], priority=0),
    ]
    snaps = [_snapshot("Squirrel", 5000.0)]
    statuses = status_for_goals(goals, snaps)
    projs = waterfall_projected_completions(statuses, snaps)
    assert projs["G1"] is None  # already done


# ---------------------------------------------------------------------------
# load_goals — multi-account JSON shapes
# ---------------------------------------------------------------------------


def test_load_goals_accounts_list(tmp_path: Path):
    """'accounts' key with a list is loaded correctly."""
    data = {"goals": [
        {"name": "House Deposit", "target": 150000,
         "accounts": ["KiwiSaver", "Whai Rawa", "Squirrel"]},
    ]}
    p = tmp_path / "goals.json"
    p.write_text(json.dumps(data))
    goals = load_goals(p)
    assert goals[0].accounts == ["KiwiSaver", "Whai Rawa", "Squirrel"]
    assert goals[0].is_multi_account


def test_load_goals_account_as_list(tmp_path: Path):
    """'account' key that is already a list is normalised correctly."""
    data = {"goals": [
        {"name": "House Deposit", "target": 150000,
         "account": ["KiwiSaver", "Whai Rawa"]},
    ]}
    p = tmp_path / "goals.json"
    p.write_text(json.dumps(data))
    goals = load_goals(p)
    assert goals[0].accounts == ["KiwiSaver", "Whai Rawa"]
    assert goals[0].is_multi_account


def test_load_goals_single_account_string(tmp_path: Path):
    """Original 'account' string format is still accepted."""
    data = {"goals": [{"name": "Trip", "target": 5000, "account": "Squirrel"}]}
    p = tmp_path / "goals.json"
    p.write_text(json.dumps(data))
    goals = load_goals(p)
    assert goals[0].accounts == ["Squirrel"]
    assert not goals[0].is_multi_account


# ---------------------------------------------------------------------------
# current_balance_for_accounts — multi-account summing
# ---------------------------------------------------------------------------


def test_current_balance_for_accounts_single():
    snaps = [_snapshot("Squirrel", 6000.0)]
    balance, as_of = current_balance_for_accounts(["Squirrel"], snaps)
    assert balance == pytest.approx(6000.0)
    assert as_of == date(2026, 5, 9)


def test_current_balance_for_accounts_sum():
    snaps = [
        _snapshot("KiwiSaver Account", 60000.0, "2026-05-09"),
        _snapshot("Whai Rawa", 40000.0, "2026-05-01"),
        _snapshot("Squirrel", 6000.0, "2026-05-09"),
    ]
    balance, as_of = current_balance_for_accounts(
        ["KiwiSaver", "Whai Rawa", "Squirrel"], snaps
    )
    assert balance == pytest.approx(106000.0)
    assert as_of == date(2026, 5, 9)   # most recent across all accounts


def test_current_balance_for_accounts_partial_match():
    """Missing account contributes $0 — doesn't break the sum."""
    snaps = [_snapshot("KiwiSaver Account", 60000.0)]
    balance, as_of = current_balance_for_accounts(
        ["KiwiSaver", "NoSuchAccount"], snaps
    )
    assert balance == pytest.approx(60000.0)
    assert as_of == date(2026, 5, 9)


def test_current_balance_for_accounts_uses_most_recent_date():
    snaps = [
        _snapshot("KiwiSaver Account", 60000.0, "2026-04-01"),
        _snapshot("Squirrel", 6000.0, "2026-05-09"),
    ]
    _, as_of = current_balance_for_accounts(["KiwiSaver", "Squirrel"], snaps)
    assert as_of == date(2026, 5, 9)


# ---------------------------------------------------------------------------
# status_for_goals — multi-account goal is independent (no waterfall)
# ---------------------------------------------------------------------------


def test_multi_account_goal_not_waiting():
    """A multi-account goal is never marked 'waiting', even after a single-account goal."""
    goals = [
        Goal(name="Trip",         target=5000.0,   accounts=["Squirrel"],                           priority=0),
        Goal(name="House",        target=150000.0,  accounts=["KiwiSaver", "Whai Rawa", "Squirrel"], priority=1),
    ]
    snaps = [
        _snapshot("Squirrel",          2000.0),
        _snapshot("KiwiSaver Account", 60000.0),
        _snapshot("Whai Rawa",         40000.0),
    ]
    statuses = status_for_goals(goals, snaps)

    # Trip: single-account, gets $2000 from Squirrel (active, not complete)
    assert statuses[0].current == pytest.approx(2000.0)
    assert not statuses[0].waiting

    # House: multi-account — always independent, never waiting
    assert not statuses[1].waiting
    # Balance = KiwiSaver + Whai Rawa + Squirrel (full raw balance, not waterfall leftover)
    assert statuses[1].current == pytest.approx(102000.0)


def test_multi_account_goal_balance_is_full_sum():
    """Multi-account goals see the raw sum of all accounts — no waterfall deduction."""
    goals = [
        Goal(name="House", target=150000.0,
             accounts=["KiwiSaver", "Whai Rawa"], priority=0),
    ]
    snaps = [
        _snapshot("KiwiSaver Account", 60000.0),
        _snapshot("Whai Rawa",         40000.0),
    ]
    statuses = status_for_goals(goals, snaps)
    assert statuses[0].current == pytest.approx(100000.0)
    assert statuses[0].pct == pytest.approx(100 * 100000 / 150000, rel=1e-3)


def test_multi_account_goal_account_display():
    g = Goal(name="House", target=150000.0,
             accounts=["KiwiSaver", "Whai Rawa", "Squirrel"])
    assert g.account_display() == "KiwiSaver, Whai Rawa, Squirrel"


def test_single_account_goal_account_display():
    g = Goal(name="Trip", target=5000.0, accounts=["Squirrel"])
    assert g.account_display() == "Squirrel"
    assert g.account == "Squirrel"
    assert not g.is_multi_account


def test_multi_account_goal_projected_completion_ignores_prior_remaining():
    """Multi-account projected_completion should not be pushed out by waterfall priors."""
    g = Goal(name="House", target=150000.0,
             accounts=["KiwiSaver", "Whai Rawa"], priority=0)
    snaps = [
        _snapshot("KiwiSaver Account", 55000.0, "2026-03-01"),
        _snapshot("KiwiSaver Account", 60000.0, "2026-04-01"),  # +$5000/mo
        _snapshot("Whai Rawa", 39000.0, "2026-03-01"),
        _snapshot("Whai Rawa", 40000.0, "2026-04-01"),           # +$1000/mo
    ]
    gs = GoalStatus(goal=g, current=100000.0, as_of=date(2026, 4, 1))

    proj_no_prior = gs.projected_completion(snaps, today=date(2026, 4, 1),
                                            prior_goals_remaining=0)
    proj_with_prior = gs.projected_completion(snaps, today=date(2026, 4, 1),
                                              prior_goals_remaining=10000)

    # Multi-account goals ignore prior_goals_remaining
    assert proj_no_prior == proj_with_prior
