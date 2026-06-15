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
TRANSFER_RULES_FILE = CONFIG_DIR / "transfer_rules.json"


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


# ---------------------------------------------------------------------------
# Per-user Akahu credentials — for multi-user sync
# ---------------------------------------------------------------------------
#
# Each configured user gets a UserConfig with the same interface as Config
# (akahu_headers, akahu_base_url) so AkahuClient accepts either.
#
# Discovery rules (in priority order):
#
#   1. AKAHU_USER_ACCESS_TOKEN_<NAME>  →  owner = name.lower()
#      e.g. AKAHU_USER_ACCESS_TOKEN_TYLA → owner "tyla"
#          AKAHU_USER_ACCESS_TOKEN_EDI  → owner "edi"
#
#   2. AKAHU_USER_ACCESS_TOKEN (bare, no suffix)
#      → owner = FINANCE_DEFAULT_OWNER env var (default "edi")
#      Only used if no suffixed token exists for that owner already.
#
# The app token (AKAHU_APP_ID_TOKEN) is shared across all users.


@dataclass(frozen=True)
class UserConfig:
    """Per-user Akahu credentials. Duck-type compatible with Config for AkahuClient."""

    owner: str
    user_token: str
    app_token: str

    @property
    def akahu_base_url(self) -> str:
        return "https://api.akahu.io/v1"

    @property
    def akahu_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.user_token}",
            "X-Akahu-Id": self.app_token,
        }


def load_all_user_configs() -> list[UserConfig]:
    """Return a UserConfig for every Akahu user found in the environment.

    Each Akahu Personal App user has their own *paired* user token + app token.
    You cannot mix one person's app token with another's user token.

    Discovery rules
    ---------------
    Suffixed (multi-user, preferred):
        AKAHU_USER_ACCESS_TOKEN_<NAME>  →  user token for owner <name>
        AKAHU_APP_ID_TOKEN_<NAME>       →  app token for owner <name>

    Bare (single-user, backward-compatible):
        AKAHU_USER_ACCESS_TOKEN         →  user token for default owner ("edi")
        AKAHU_APP_ID_TOKEN              →  app token for default owner

    If a suffixed AKAHU_APP_ID_TOKEN_<NAME> is not set, the bare
    AKAHU_APP_ID_TOKEN is used as a fallback for that user.

    Raises RuntimeError when no user tokens are found, or when a user token
    exists but no app token can be resolved for that user.
    """
    users: dict[str, str] = {}       # owner → user_token
    app_tokens: dict[str, str] = {}  # owner → app_token

    # --- Pass 1: suffixed tokens -------------------------------------------
    user_prefix = "AKAHU_USER_ACCESS_TOKEN_"
    app_prefix = "AKAHU_APP_ID_TOKEN_"

    for key, value in os.environ.items():
        if not value.strip():
            continue
        if key.startswith(user_prefix):
            owner = key[len(user_prefix):].lower()
            if owner:
                users[owner] = value.strip()
        elif key.startswith(app_prefix):
            owner = key[len(app_prefix):].lower()
            if owner:
                app_tokens[owner] = value.strip()

    # --- Pass 2: bare tokens (backward-compat) ------------------------------
    bare_user = os.environ.get("AKAHU_USER_ACCESS_TOKEN", "").strip()
    bare_app = os.environ.get("AKAHU_APP_ID_TOKEN", "").strip()
    default_owner = os.environ.get("FINANCE_DEFAULT_OWNER", "edi")

    if bare_user and default_owner not in users:
        users[default_owner] = bare_user
    if bare_app and default_owner not in app_tokens:
        app_tokens[default_owner] = bare_app

    if not users:
        raise RuntimeError(
            "No Akahu user tokens found in environment. "
            "Set AKAHU_USER_ACCESS_TOKEN (single user) or "
            "AKAHU_USER_ACCESS_TOKEN_<NAME> (multi-user) in .env."
        )

    # --- Build configs, resolving each user's app token ---------------------
    configs: list[UserConfig] = []
    for owner in sorted(users):
        user_token = users[owner]
        # Per-user app token takes precedence; fall back to bare app token
        app_token = app_tokens.get(owner) or bare_app
        if not app_token:
            raise RuntimeError(
                f"No app token found for owner '{owner}'. "
                f"Set AKAHU_APP_ID_TOKEN_{owner.upper()} in .env."
            )
        configs.append(UserConfig(owner=owner, user_token=user_token, app_token=app_token))

    return configs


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
# Schema v2 shape (role + bucket added):
#   {
#     "_schema": 2,
#     "acc_xxxxxxxxxxxxxx": {
#         "owner": "edi",
#         "display_name": "Co-op Everyday",
#         "role": "spending",   # spending|savings|investment|retirement|liability
#         "bucket": null        # bucket id from config/buckets.json, or null
#     },
#     ...
#   }
#
# Schema v1 (owner + display_name only) is still accepted — role and bucket
# default to None when absent so existing consumers are unaffected.
#
# Run `finance accounts` to discover IDs, then edit this file.

VALID_ACCOUNT_ROLES = frozenset(
    {"spending", "savings", "investment", "retirement", "liability"}
)


def _default_owner() -> str:
    """Return the default owner, configurable via FINANCE_DEFAULT_OWNER env var."""
    import os
    return os.environ.get("FINANCE_DEFAULT_OWNER", "edi")


OWNER_DEFAULT = _default_owner()


def load_account_map() -> dict[str, dict[str, Any]]:
    """Return {account_id: {owner, display_name, role?, bucket?}}. Empty dict if file missing.

    Schema v2 entries include optional ``role`` and ``bucket`` fields.
    Schema v1 entries (without those fields) are returned as-is; consumers
    should treat absent ``role``/``bucket`` as None.
    """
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
    # Filter out metadata keys (_comment, _schema)
    result: dict[str, dict[str, Any]] = {}
    for k, v in data.items():
        if k.startswith("_"):
            continue
        if not isinstance(v, dict):
            continue
        # Validate role if present
        role = v.get("role")
        if role is not None and role not in VALID_ACCOUNT_ROLES:
            logging.getLogger(__name__).warning(
                "accounts.json: account %r has unknown role %r (valid: %s)",
                k, role, ", ".join(sorted(VALID_ACCOUNT_ROLES)),
            )
        result[k] = v
    return result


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


def get_all_owners(exclude: tuple[str, ...] = ("joint",)) -> list[str]:
    """Return a sorted list of distinct person owners from accounts.json.

    Reads the ``owner`` field from every entry in ``config/accounts.json``,
    drops special labels like ``"joint"``, and returns the remainder sorted.
    Falls back to ``[OWNER_DEFAULT]`` when no owner data is found so callers
    always get at least one entry.
    """
    acct_map = load_account_map()
    owners = sorted(
        {v.get("owner", "") for v in acct_map.values()
         if isinstance(v, dict) and v.get("owner") and v.get("owner") not in exclude}
    )
    return owners or [OWNER_DEFAULT]


def get_owner_periods() -> dict[str, str]:
    """Return per-owner period preferences from budgets.json.

    Reads ``_period:<owner>`` keys (e.g. ``"_period:tyla": "calendar"``).
    Returns an empty dict if ``budgets.json`` is missing or has no such keys.
    """
    raw = read_json(BUDGETS_FILE)
    if not raw or not isinstance(raw, dict):
        return {}
    prefix = "_period:"
    return {
        k[len(prefix):]: v
        for k, v in raw.items()
        if k.startswith(prefix) and isinstance(v, str) and k[len(prefix):]
    }


def to_pay_cycle(d: date | datetime) -> str:
    """Map a date to its pay-cycle label (YYYY-MM, end-month-labelled).

    Pay cycle = 19th of month → 18th of next month. Labelled by the end month.

    Examples:
        2026-04-18 → "2026-04"   (last day of April cycle)
        2026-04-19 → "2026-05"   (pay day — first day of May cycle)
        2026-04-15 → "2026-04"
    """
    if isinstance(d, datetime):
        d = d.date()
    if d.day >= 19:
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
