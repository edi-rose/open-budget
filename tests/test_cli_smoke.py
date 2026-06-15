"""End-to-end CLI smoke tests.

Each test runs a subcommand through subprocess so the full import chain,
argument parsing, and dispatch logic are exercised against real fixtures
(or minimal synthetic data written into a tmp dir).

Tests that require Akahu credentials are skipped; everything that runs
offline (categorize, spend, budget, validate, export) is exercised.
"""

from __future__ import annotations

import sys
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
REPO_ROOT = Path(__file__).resolve().parent.parent


def _run(args: list[str], cwd: Path | None = None, env_extra: dict | None = None):
    """Run `python -m finance <args>` and return a CompletedProcess."""
    import os
    import subprocess

    env = os.environ.copy()
    # Point the finance package at a fixed project root so config/data loads work.
    if env_extra:
        env.update(env_extra)

    return subprocess.run(
        [sys.executable, "-m", "finance"] + args,
        capture_output=True,
        text=True,
        cwd=str(cwd or REPO_ROOT),
        env=env,
    )


# ---------------------------------------------------------------------------
# --version / --help (always safe)
# ---------------------------------------------------------------------------


def test_version_flag():
    result = _run(["--version"])
    assert result.returncode == 0
    assert "finance" in result.stdout.lower()


def test_help_flag():
    result = _run(["--help"])
    assert result.returncode == 0
    assert "usage" in result.stdout.lower()


def test_subcommand_help_spend():
    result = _run(["spend", "--help"])
    assert result.returncode == 0


def test_subcommand_help_budget():
    result = _run(["budget", "--help"])
    assert result.returncode == 0


def test_subcommand_help_net_worth():
    result = _run(["net-worth", "--help"])
    assert result.returncode == 0


# ---------------------------------------------------------------------------
# validate — reads config/category_rules.json; no credentials needed
# ---------------------------------------------------------------------------


def test_validate_exits_zero_against_shipped_config():
    result = _run(["validate"])
    assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------------------
# categorize + spend (offline, with real derived data on disk)
# ---------------------------------------------------------------------------


def test_categorize_runs_without_error(tmp_path):
    """categorize reads raw txns, writes derived — use the real repo data if present."""
    result = _run(["categorize"])
    # If no data is on disk the command exits 1 with a warning; that's fine.
    # What we're checking is it doesn't crash with an unhandled exception.
    assert result.returncode in (0, 1), result.stderr
    assert "Traceback" not in result.stderr


def test_spend_cycle_warns_gracefully_when_no_data(tmp_path):
    """spend cycle with no categorised data should warn, not traceback."""
    # Use a fresh tmp dir with empty config/data so there's nothing categorised.
    import shutil

    # Copy just the config directory (no raw/derived data).
    cfg_src = REPO_ROOT / "config"
    cfg_dst = tmp_path / "config"
    shutil.copytree(cfg_src, cfg_dst)
    (tmp_path / "data" / "raw").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "derived").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "snapshots").mkdir(parents=True, exist_ok=True)

    result = _run(["spend", "cycle"], cwd=tmp_path)
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_spend_subcommands_no_crash():
    """All spend sub-commands should start cleanly (exit 0 or 1, no traceback)."""
    subcmds = [
        ["spend"],
        ["spend", "month"],
        ["spend", "trend"],
        ["spend", "uncategorised"],
        ["spend", "by-category"],
        ["spend", "top-merchants"],
        ["spend", "income"],
    ]
    for cmd in subcmds:
        result = _run(cmd)
        assert result.returncode in (0, 1), f"{cmd}: unexpected exit {result.returncode}\n{result.stderr}"
        assert "Traceback" not in result.stderr, f"{cmd} raised:\n{result.stderr}"


def test_budget_status_no_crash():
    result = _run(["budget"])
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_net_worth_no_crash():
    result = _run(["net-worth"])
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_net_worth_trend_no_crash():
    result = _run(["net-worth", "trend"])
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_investments_no_crash():
    result = _run(["investments"])
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


# ---------------------------------------------------------------------------
# export — writes CSV to stdout
# ---------------------------------------------------------------------------


def test_export_produces_csv_header():
    result = _run(["export"])
    if result.returncode == 0:
        # If data exists, first line must be a CSV header.
        first_line = result.stdout.splitlines()[0] if result.stdout.strip() else ""
        assert "date" in first_line and "amount" in first_line
    else:
        # No categorised data — warn and exit 1, no crash.
        assert "Traceback" not in result.stderr


def test_export_to_file(tmp_path):
    out_file = tmp_path / "out.csv"
    result = _run(["export", "--out", str(out_file)])
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr
    if result.returncode == 0:
        assert out_file.exists()
        content = out_file.read_text()
        assert "date" in content


# ---------------------------------------------------------------------------
# spend cat — requires a category argument
# ---------------------------------------------------------------------------


def test_spend_cat_no_crash():
    result = _run(["spend", "cat", "Groceries"])
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


# ---------------------------------------------------------------------------
# Unknown subcommand returns non-zero
# ---------------------------------------------------------------------------


def test_unknown_subcommand_exits_nonzero():
    result = _run(["not-a-real-command"])
    assert result.returncode != 0


# ---------------------------------------------------------------------------
# --ai flag — argument parsing and graceful degradation
# ---------------------------------------------------------------------------


def test_ai_flag_accepted_by_spend():
    """--ai is a valid flag on `spend`; without a key it should warn, not crash."""
    result = _run(["spend", "--ai"], env_extra={"ANTHROPIC_API_KEY": ""})
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_ai_flag_accepted_by_budget():
    result = _run(["budget", "--ai"], env_extra={"ANTHROPIC_API_KEY": ""})
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_ai_flag_accepted_by_investments():
    result = _run(["investments", "--ai"], env_extra={"ANTHROPIC_API_KEY": ""})
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_ai_flag_accepted_by_net_worth():
    result = _run(["net-worth", "--ai"], env_extra={"ANTHROPIC_API_KEY": ""})
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_ai_message_flag_accepted():
    """-m / --message is accepted alongside --ai."""
    result = _run(
        ["spend", "--ai", "-m", "how is my eating out spending?"],
        env_extra={"ANTHROPIC_API_KEY": ""},
    )
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_ai_without_key_warns_not_crashes():
    """When ANTHROPIC_API_KEY is absent, --ai emits a warning and falls through."""
    result = _run(["spend", "--ai"], env_extra={"ANTHROPIC_API_KEY": ""})
    assert "Traceback" not in result.stderr
    # Should emit the "ignored" warning.
    assert "ANTHROPIC_API_KEY" in result.stdout or "ANTHROPIC_API_KEY" in result.stderr


def test_ai_spend_subcommands_accept_flag():
    """Spot-check that each spend subcommand also accepts --ai."""
    subcmds = [
        ["spend", "month", "--ai"],
        ["spend", "cycle", "--ai"],
        ["spend", "trend", "--ai"],
        ["spend", "income", "--ai"],
    ]
    for cmd in subcmds:
        result = _run(cmd, env_extra={"ANTHROPIC_API_KEY": ""})
        assert result.returncode in (0, 1), f"{cmd} crashed: {result.stderr}"
        assert "Traceback" not in result.stderr, f"{cmd} raised:\n{result.stderr}"


# ---------------------------------------------------------------------------
# finance debt — smoke tests (no debts configured path)
# ---------------------------------------------------------------------------


def test_debt_command_no_debts_exits_gracefully():
    """finance debt with empty debts.json should warn and exit 1, not crash."""
    result = _run(["debt"])
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_debt_payoff_no_debts_exits_gracefully():
    """finance debt payoff <name> with empty debts.json should warn, not crash."""
    result = _run(["debt", "payoff", "Home Loan"])
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_debt_help_flag():
    result = _run(["debt", "--help"])
    assert result.returncode == 0
    assert "debt" in result.stdout.lower()


def test_debt_payoff_help_flag():
    result = _run(["debt", "payoff", "--help"])
    assert result.returncode == 0
    assert "payoff" in result.stdout.lower() or "name" in result.stdout.lower()


# ---------------------------------------------------------------------------
# savings command
# ---------------------------------------------------------------------------


def test_savings_help_flag():
    result = _run(["savings", "--help"])
    assert result.returncode == 0
    assert "savings" in result.stdout.lower()


def test_savings_subcommand_help_flags():
    for sub in ("cycle", "trend", "bucket", "reconcile", "goals"):
        result = _run(["savings", sub, "--help"])
        assert result.returncode == 0, f"savings {sub} --help failed:\n{result.stderr}"
        assert "Traceback" not in result.stderr


def test_savings_no_data_warns_gracefully():
    """finance savings with no categorised data should warn and exit cleanly."""
    result = _run(["savings"])
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_savings_goals_no_crash():
    """finance savings goals should list bucket goals without crashing."""
    result = _run(["savings", "goals"])
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_savings_trend_no_crash():
    result = _run(["savings", "trend", "--months", "3"])
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_savings_bucket_unknown_exits_gracefully():
    result = _run(["savings", "bucket", "nonexistent-bucket-xyz"])
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_savings_reconcile_no_crash():
    result = _run(["savings", "reconcile"])
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_savings_plan_no_crash():
    """finance savings plan should render a plan table without crashing."""
    result = _run(["savings", "plan"])
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr


def test_savings_plan_owner_no_crash():
    """finance savings plan --owner edi should not crash."""
    result = _run(["savings", "plan", "--owner", "edi"])
    assert result.returncode in (0, 1)
    assert "Traceback" not in result.stderr
