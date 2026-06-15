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

Schema versioning
-----------------
Every file this module writes is wrapped in an envelope::

    {"_schema": 1, "records": [...]}

The ``_load_records`` helper unwraps the envelope on read and also accepts
legacy plain-list files (schema 0) so existing data continues to load
without a migration step.  If a future schema change is incompatible, bump
``SCHEMA_VERSION`` and add a migration branch in ``_load_records``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any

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

SCHEMA_VERSION = 2


# ---------------------------------------------------------------------------
# Schema envelope helpers
# ---------------------------------------------------------------------------


def _wrap(records: list[Any]) -> dict[str, Any]:
    """Wrap a list of records in the versioned envelope."""
    return {"_schema": SCHEMA_VERSION, "records": records}


def _load_records(path: Path) -> list[Any] | None:
    """Read a JSON file and return the inner record list.

    Handles:
    - Missing file → None
    - Legacy plain list (schema 0) → returned as-is with a debug log
    - Versioned envelope ``{"_schema": N, "records": [...]}`` → inner list
    - Unknown shape → RuntimeError
    """
    raw = read_json(path)
    if raw is None:
        return None

    if isinstance(raw, list):
        # Legacy plain-list file written before schema versioning.
        logger.debug("_load_records: %s has no schema stamp (treating as schema 0)", path.name)
        return raw

    if isinstance(raw, dict):
        schema = raw.get("_schema")
        records = raw.get("records")
        if not isinstance(records, list):
            raise RuntimeError(
                f"{path}: expected 'records' list in schema envelope, got {type(records).__name__}"
            )
        if schema != SCHEMA_VERSION:
            logger.warning(
                "_load_records: %s has schema %s, expected %s — loading anyway",
                path.name, schema, SCHEMA_VERSION,
            )
        return records

    raise RuntimeError(f"{path}: unexpected top-level type {type(raw).__name__}, expected list or dict")


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------


def save_accounts(accounts: list[dict[str, Any]]) -> None:
    write_json(ACCOUNTS_FILE, _wrap(accounts))
    logger.info("Wrote %d accounts → %s", len(accounts), ACCOUNTS_FILE)


def load_accounts() -> list[dict[str, Any]]:
    records = _load_records(ACCOUNTS_FILE)
    if records is None:
        return []
    return records


# ---------------------------------------------------------------------------
# Transactions — one file per calendar month
# ---------------------------------------------------------------------------


def save_transactions_for_month(yyyymm: str, transactions: list[dict[str, Any]]) -> Path:
    """Overwrite `data/raw/transactions/{yyyymm}.json` with `transactions`.

    Caller is responsible for stable sorting.
    """
    path = TRANSACTIONS_DIR / f"{yyyymm}.json"
    write_json(path, _wrap(transactions))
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
        records = _load_records(path)
        if records is None:
            continue
        out.extend(records)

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
    existing = _load_records(path) or []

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
    write_json(path, _wrap(snapshot))
    logger.info("Wrote %d balance rows → %s", len(snapshot), path.name)
    return path


def load_all_balance_snapshots() -> list[dict[str, Any]]:
    if not BALANCES_DIR.exists():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(BALANCES_DIR.glob("*.json")):
        records = _load_records(path)
        if records is not None:
            out.extend(records)
    return out


def load_latest_balance_snapshot() -> list[dict[str, Any]]:
    """Return all balance rows from the most recent snapshot file, or [].

    Unlike ``load_all_balance_snapshots`` (which flattens every date into one
    list), this returns only the rows from the newest dated file — which is
    what callers that need a point-in-time view (e.g. debt balance lookup)
    actually want.
    """
    if not BALANCES_DIR.exists():
        return []
    paths = sorted(BALANCES_DIR.glob("*.json"))
    if not paths:
        return []
    records = _load_records(paths[-1])
    return records if records is not None else []


# ---------------------------------------------------------------------------
# Derived: categorised transactions
# ---------------------------------------------------------------------------


def save_categorised(transactions: list[dict[str, Any]]) -> None:
    write_json(CATEGORISED_FILE, _wrap(transactions))
    logger.info("Wrote %d categorised transactions → %s", len(transactions), CATEGORISED_FILE)


def load_categorised() -> list[dict[str, Any]]:
    records = _load_records(CATEGORISED_FILE)
    if records is None:
        return []
    return records


# ---------------------------------------------------------------------------
# Bootstrap — make sure all directories exist
# ---------------------------------------------------------------------------


def ensure_dirs() -> None:
    for d in (RAW_DIR, TRANSACTIONS_DIR, BALANCES_DIR, DERIVED_DIR):
        d.mkdir(parents=True, exist_ok=True)
