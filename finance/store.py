"""JSON store for raw + derived data.

All reads and writes against `data/` flow through here. Public functions
deal in plain lists/dicts; we never reach into the filesystem from
outside this module.

Layout (under `data/`):
    raw/
        accounts.json                       # list[Account]
        transactions/
            YYYY-MM.json                    # list[Transaction], one file per calendar month
        balances/
            YYYY-MM-DD.json                 # list[BalanceSnapshot]
    derived/
        transactions_categorised.json       # list[Transaction] with `final_category`
"""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Any, Iterable

from .config import (
    ACCOUNTS_FILE,
    BALANCES_DIR,
    CATEGORISED_FILE,
    DERIVED_DIR,
    RAW_DIR,
    TRANSACTIONS_DIR,
    read_json,
    write_json,
)
from .transform import group_transactions_by_month

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------


def save_accounts(accounts: list[dict[str, Any]]) -> None:
    write_json(ACCOUNTS_FILE, accounts)
    logger.info("Wrote %d accounts → %s", len(accounts), ACCOUNTS_FILE)


def load_accounts() -> list[dict[str, Any]]:
    data = read_json(ACCOUNTS_FILE)
    if data is None:
        return []
    if not isinstance(data, list):
        raise RuntimeError(f"{ACCOUNTS_FILE} must be a JSON list")
    return data


# ---------------------------------------------------------------------------
# Transactions — one file per calendar month
# ---------------------------------------------------------------------------


def save_transactions_for_month(yyyymm: str, transactions: list[dict[str, Any]]) -> Path:
    """Overwrite `data/raw/transactions/{yyyymm}.json` with `transactions`.

    Caller is responsible for stable sorting.
    """
    path = TRANSACTIONS_DIR / f"{yyyymm}.json"
    write_json(path, transactions)
    logger.info("Wrote %d transactions → %s", len(transactions), path.name)
    return path


def save_transactions_grouped(transactions: list[dict[str, Any]]) -> list[Path]:
    """Bucket transactions by calendar_month and write each bucket to its file."""
    written: list[Path] = []
    for yyyymm, bucket in sorted(group_transactions_by_month(transactions).items()):
        if yyyymm == "unknown":
            logger.warning("Skipping %d transactions with no parseable date", len(bucket))
            continue
        written.append(save_transactions_for_month(yyyymm, bucket))
    return written


def load_transactions(months: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """Load transactions across some or all months.

    Args:
        months: iterable of YYYY-MM strings, or None to load every month.
    """
    if not TRANSACTIONS_DIR.exists():
        return []

    if months is None:
        files = sorted(TRANSACTIONS_DIR.glob("*.json"))
    else:
        files = [TRANSACTIONS_DIR / f"{m}.json" for m in months]

    out: list[dict[str, Any]] = []
    for path in files:
        if not path.exists():
            continue
        data = read_json(path)
        if not isinstance(data, list):
            raise RuntimeError(f"{path} must be a JSON list")
        out.extend(data)

    out.sort(key=lambda t: (t.get("date", ""), t.get("id", "")))
    return out


def list_available_months() -> list[str]:
    if not TRANSACTIONS_DIR.exists():
        return []
    return sorted(p.stem for p in TRANSACTIONS_DIR.glob("*.json"))


def upsert_transactions_in_month(
    yyyymm: str,
    new_transactions: list[dict[str, Any]],
) -> int:
    """Merge `new_transactions` into `{yyyymm}.json`, deduping by `id`.

    Returns the number of rows in the file after the merge.
    """
    path = TRANSACTIONS_DIR / f"{yyyymm}.json"
    existing = read_json(path) or []
    if not isinstance(existing, list):
        raise RuntimeError(f"{path} must be a JSON list")

    by_id = {t["id"]: t for t in existing if t.get("id")}
    for t in new_transactions:
        if t.get("id"):
            by_id[t["id"]] = t

    merged = sorted(by_id.values(), key=lambda t: (t.get("date", ""), t.get("id", "")))
    save_transactions_for_month(yyyymm, merged)
    return len(merged)


# ---------------------------------------------------------------------------
# Balances (Phase 2)
# ---------------------------------------------------------------------------


def save_balance_snapshot(snapshot_date: date, snapshot: list[dict[str, Any]]) -> Path:
    path = BALANCES_DIR / f"{snapshot_date.isoformat()}.json"
    write_json(path, snapshot)
    logger.info("Wrote %d balance rows → %s", len(snapshot), path.name)
    return path


def load_all_balance_snapshots() -> list[dict[str, Any]]:
    if not BALANCES_DIR.exists():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(BALANCES_DIR.glob("*.json")):
        data = read_json(path)
        if isinstance(data, list):
            out.extend(data)
    return out


# ---------------------------------------------------------------------------
# Derived: categorised transactions
# ---------------------------------------------------------------------------


def save_categorised(transactions: list[dict[str, Any]]) -> None:
    write_json(CATEGORISED_FILE, transactions)
    logger.info("Wrote %d categorised transactions → %s", len(transactions), CATEGORISED_FILE)


def load_categorised() -> list[dict[str, Any]]:
    data = read_json(CATEGORISED_FILE)
    if data is None:
        return []
    if not isinstance(data, list):
        raise RuntimeError(f"{CATEGORISED_FILE} must be a JSON list")
    return data


# ---------------------------------------------------------------------------
# Bootstrap — make sure all directories exist
# ---------------------------------------------------------------------------


def ensure_dirs() -> None:
    for d in (RAW_DIR, TRANSACTIONS_DIR, BALANCES_DIR, DERIVED_DIR):
        d.mkdir(parents=True, exist_ok=True)
