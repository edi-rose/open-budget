"""Configuration loader.

Loads `.env` for secrets and `config/*.json` for hand-edited state.
Also defines all canonical paths so every other module agrees on
where state lives.

Failures here are loud and early — missing tokens, malformed JSON, etc.
should crash on startup rather than mid-pipeline.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

# Load .env once on import. Safe to call multiple times.
load_dotenv()


# ---------------------------------------------------------------------------
# Paths — the single source of truth for "where does X live"
# ---------------------------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parent.parent

CONFIG_DIR = PROJECT_ROOT / "config"
DATA_DIR = PROJECT_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
TRANSACTIONS_DIR = RAW_DIR / "transactions"
BALANCES_DIR = RAW_DIR / "balances"
ACCOUNTS_FILE = RAW_DIR / "accounts.json"
DERIVED_DIR = DATA_DIR / "derived"
SNAPSHOTS_DIR = DATA_DIR / "snapshots"
CATEGORISED_FILE = DERIVED_DIR / "transactions_categorised.json"

# Config files
ACCOUNTS_CONFIG_FILE = CONFIG_DIR / "accounts.json"
CATEGORIES_FILE = CONFIG_DIR / "categories.json"
CATEGORY_RULES_FILE = CONFIG_DIR / "category_rules.json"
AKAHU_CATEGORY_MAP_FILE = CONFIG_DIR / "akahu_category_map.json"
BUDGETS_FILE = CONFIG_DIR / "budgets.json"
GOALS_FILE = CONFIG_DIR / "goals.json"
CONTRIBUTIONS_MAP_FILE = CONFIG_DIR / "contributions_map.json"
MANUAL_CONTRIBUTIONS_FILE = CONFIG_DIR / "manual_contributions.json"


# ---------------------------------------------------------------------------
# Runtime config (env vars)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Config:
    akahu_user_token: str
    akahu_app_token: str
    log_level: str

    @property
    def akahu_base_url(self) -> str:
        return "https://api.akahu.io/v1"

    @property
    def akahu_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.akahu_user_token}",
            "X-Akahu-Id": self.akahu_app_token,
        }


def load_config() -> Config:
    """Load config from env vars. Raises on missing required values."""

    def required(name: str) -> str:
        value = os.environ.get(name)
        if not value:
            raise RuntimeError(
                f"Missing required env var: {name}. "
                "Copy .env.example to .env and fill it in."
            )
        return value

    return Config(
        akahu_user_token=required("AKAHU_USER_ACCESS_TOKEN"),
        akahu_app_token=required("AKAHU_APP_ID_TOKEN"),
        log_level=os.environ.get("LOG_LEVEL", "INFO"),
    )


def setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


# ---------------------------------------------------------------------------
# Account → owner mapping (config/accounts.json)
# ---------------------------------------------------------------------------
#
# Shape:
#   {
#     "acc_xxxxxxxxxxxxxx": {"owner": "edi",   "display_name": "Co-op Everyday"},
#     "acc_yyyyyyyyyyyyyy": {"owner": "edi",   "display_name": "Co-op Savings"},
#     "acc_zzzzzzzzzzzzzz": {"owner": "joint", "display_name": "Joint Account"}
#   }
#
# Run `finance accounts` to discover IDs, then edit this file.

def _default_owner() -> str:
    """Return the default owner, configurable via FINANCE_DEFAULT_OWNER env var."""
    import os
    return os.environ.get("FINANCE_DEFAULT_OWNER", "edi")


OWNER_DEFAULT = _default_owner()


def load_account_map() -> dict[str, dict[str, str]]:
    """Return {account_id: {owner, display_name}}. Empty dict if file missing."""
    if not ACCOUNTS_CONFIG_FILE.exists():
        return {}
    try:
        with ACCOUNTS_CONFIG_FILE.open() as f:
            data = json.load(f)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Could not parse {ACCOUNTS_CONFIG_FILE}: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise RuntimeError(
            f"{ACCOUNTS_CONFIG_FILE} must be a JSON object keyed by account_id"
        )
    return data


def owner_for_account(account_id: str, account_map: dict[str, dict[str, str]] | None = None) -> str:
    if account_map is None:
        account_map = load_account_map()
    entry = account_map.get(account_id) or {}
    # Use _default_owner() at call time so FINANCE_DEFAULT_OWNER is respected
    # even if the env var is set after the module was first imported.
    return entry.get("owner", _default_owner())


def display_name_for_account(account_id: str, fallback: str, account_map: dict[str, dict[str, str]] | None = None) -> str:
    if account_map is None:
        account_map = load_account_map()
    entry = account_map.get(account_id) or {}
    return entry.get("display_name") or fallback


# ---------------------------------------------------------------------------
# Pay-cycle helpers — used by transform, spending, budgets
# ---------------------------------------------------------------------------


def to_pay_cycle(d: date | datetime) -> str:
    """Map a date to its pay-cycle label (YYYY-MM, end-month-labelled).

    Pay cycle = 20th of month → 19th of next month. Labelled by the end month.

    Examples:
        2026-04-19 → "2026-04"
        2026-04-20 → "2026-05"
        2026-04-15 → "2026-04"
    """
    if isinstance(d, datetime):
        d = d.date()
    if d.day >= 20:
        next_month = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
        return next_month.strftime("%Y-%m")
    return d.strftime("%Y-%m")


def current_pay_cycle() -> str:
    return to_pay_cycle(date.today())


def to_calendar_month(d: date | datetime) -> str:
    if isinstance(d, datetime):
        d = d.date()
    return d.strftime("%Y-%m")


# ---------------------------------------------------------------------------
# Generic JSON read/write — pretty-printed, stable ordering for clean diffs
# ---------------------------------------------------------------------------


def read_json(path: Path) -> Any:
    if not path.exists():
        return None
    with path.open() as f:
        return json.load(f)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, sort_keys=False)
        f.write("\n")
