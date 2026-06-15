"""Savings bucket model — config/buckets.json reader and validator.

A *bucket* is a named savings/investment vehicle that spans one or more
accounts.  Bucket membership is the authoritative classification for
whether a transaction is a savings or investment contribution — not the
legacy ``transfer_kind`` enum values ``savings_in`` / ``savings_out``.

Public API
----------
    load_buckets(path)              → list[Bucket]
    resolve_bucket_accounts(...)    → dict[str, str]   # account_name → bucket_id
    build_name_to_bucket_id(...)    → dict[str, str]   # display_name → bucket_id
    validate_buckets(...)           → list[str]         # human-readable warnings

Bucket shape (config/buckets.json)
-----------------------------------
::

    {
        "id":               "emergency_fund",
        "name":             "Emergency Fund",
        "owners":           ["edi"],
        "accounts":         ["Squirrel"],          # display_name or manual name
        "target":           10000,                 # NZD goal, optional
        "deadline":         "2027-06-30",          # ISO date, optional
        "cadence_per_cycle": 500,                  # expected NZD/cycle, optional
        "notes":            "3-6 months expenses"  # optional
    }
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from .config import CONFIG_DIR, read_json

logger = logging.getLogger(__name__)

BUCKETS_FILE = CONFIG_DIR / "buckets.json"

VALID_BUCKET_FIELDS = frozenset(
    {
        "id", "name", "owners", "accounts",
        "target", "deadline", "cadence_per_cycle", "notes",
    }
)


# ---------------------------------------------------------------------------
# Data class
# ---------------------------------------------------------------------------


@dataclass
class Bucket:
    id: str
    name: str
    owners: list[str]
    accounts: list[str]
    target: float | None = None
    deadline: date | None = None
    cadence_per_cycle: float | None = None
    notes: str = ""

    @property
    def is_shared(self) -> bool:
        return len(self.owners) > 1

    @property
    def is_goal(self) -> bool:
        return self.target is not None

    def owner_display(self) -> str:
        if not self.owners:
            return "all"
        if len(self.owners) > 1:
            return "shared"
        return self.owners[0]


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------


def load_buckets(path: Path = BUCKETS_FILE) -> list[Bucket]:
    """Return all buckets from ``config/buckets.json``.

    Returns an empty list if the file doesn't exist — buckets are opt-in.
    Raises ``RuntimeError`` for structural errors (not a dict / missing id).
    """
    raw = read_json(path)
    if raw is None:
        return []
    if not isinstance(raw, dict):
        raise RuntimeError(f"{path} must be a JSON object")
    entries = raw.get("buckets", [])
    if not isinstance(entries, list):
        raise RuntimeError(f"{path}: 'buckets' must be an array")

    schema = raw.get("_schema", 1)
    if schema != 1:
        logger.warning("%s: unknown _schema version %r; attempting to parse", path.name, schema)

    buckets: list[Bucket] = []
    seen_ids: set[str] = set()

    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            logger.warning("%s: entry %d is not an object, skipping", path.name, i)
            continue
        bucket_id = entry.get("id")
        if not bucket_id or not isinstance(bucket_id, str):
            logger.warning("%s: entry %d missing 'id', skipping", path.name, i)
            continue
        if bucket_id in seen_ids:
            raise RuntimeError(f"{path}: duplicate bucket id {bucket_id!r}")
        seen_ids.add(bucket_id)

        # owners
        raw_owners = entry.get("owners", [])
        if isinstance(raw_owners, str):
            owners = [raw_owners]
        elif isinstance(raw_owners, list):
            owners = [str(o) for o in raw_owners if o]
        else:
            owners = []

        # accounts
        raw_accounts = entry.get("accounts", [])
        if isinstance(raw_accounts, str):
            accounts = [raw_accounts]
        elif isinstance(raw_accounts, list):
            accounts = [str(a) for a in raw_accounts if a]
        else:
            accounts = []

        # deadline
        deadline_str = entry.get("deadline")
        deadline: date | None = None
        if deadline_str:
            try:
                deadline = date.fromisoformat(deadline_str)
            except ValueError:
                logger.warning(
                    "%s: bucket %r has invalid deadline %r, ignoring",
                    path.name, bucket_id, deadline_str,
                )

        # numeric fields
        target = entry.get("target")
        target_f: float | None = None if target is None else float(target)

        cadence = entry.get("cadence_per_cycle")
        cadence_f: float | None = None if cadence is None else float(cadence)

        buckets.append(
            Bucket(
                id=bucket_id,
                name=str(entry.get("name", bucket_id)),
                owners=owners,
                accounts=accounts,
                target=target_f,
                deadline=deadline,
                cadence_per_cycle=cadence_f,
                notes=str(entry.get("notes", "")),
            )
        )

    return buckets


# ---------------------------------------------------------------------------
# Account-name → bucket-id mapping helpers
# ---------------------------------------------------------------------------


def build_name_to_bucket_id(buckets: list[Bucket]) -> dict[str, str]:
    """Return {account_display_name_lower: bucket_id} for all bucket accounts.

    When the same account name appears in multiple buckets (e.g. a shared
    bucket that overlaps with an individual bucket), the first bucket in list
    order wins.  An ``emergency_fund`` bucket appearing before
    ``joint_house_deposit`` in config will therefore be the authoritative
    mapping for "Squirrel".

    The returned dict uses lower-cased keys for case-insensitive lookups.
    """
    mapping: dict[str, str] = {}
    for bucket in buckets:
        for account_name in bucket.accounts:
            key = account_name.lower()
            if key not in mapping:
                mapping[key] = bucket.id
    return mapping


def resolve_bucket_accounts(
    buckets: list[Bucket],
    account_map: dict[str, dict[str, Any]],
    manual_accounts: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    """Return {account_id: bucket_id} by matching bucket account names
    against the accounts config and manual_balances entries.

    Matching is case-insensitive and checks both exact equality and substring
    containment (the bucket's account name is a substring of the display_name
    and vice-versa).

    ``account_map``   — {account_id: {owner, display_name, ...}} from config/accounts.json
    ``manual_accounts`` — list of {name, ...} from config/manual_balances.json
    """
    # Build lookup tables
    id_to_display: dict[str, str] = {
        acc_id: info.get("display_name", "").lower()
        for acc_id, info in account_map.items()
    }
    manual_name_lower: list[tuple[str, str]] = []
    if manual_accounts:
        for m in manual_accounts:
            name = m.get("name", "")
            if name:
                manual_name_lower.append((name.lower(), name))

    result: dict[str, str] = {}

    for bucket in buckets:
        for bucket_acc_name in bucket.accounts:
            needle = bucket_acc_name.lower()

            # Check Akahu accounts
            for acc_id, display_lower in id_to_display.items():
                if display_lower == needle or needle in display_lower or display_lower in needle:
                    if acc_id not in result:
                        result[acc_id] = bucket.id

            # Check manual accounts (keyed by display_name string, not an ID)
            for name_lower, orig_name in manual_name_lower:
                if name_lower == needle or needle in name_lower or name_lower in needle:
                    key = f"manual:{orig_name}"
                    if key not in result:
                        result[key] = bucket.id

    return result


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def validate_buckets(
    buckets: list[Bucket],
    account_map: dict[str, dict[str, Any]],
    manual_accounts: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Return a list of human-readable validation warnings for the bucket config.

    Checks:
    - Every bucket has at least one account.
    - Every bucket has at least one owner.
    - No duplicate bucket ids (caught at load time, but re-checked here).
    - Every bucket account name resolves to at least one known account (Akahu
      or manual).  Unresolvable names are warnings, not errors.
    - Every bucket owner appears in the set of owners present in account_map.

    Returns an empty list when everything is consistent.
    """
    warnings: list[str] = []

    known_owners: set[str] = {
        v.get("owner", "")
        for v in account_map.values()
        if isinstance(v, dict) and v.get("owner")
    }

    # Build display name + manual name sets for resolution check
    all_display_names_lower: set[str] = {
        info.get("display_name", "").lower()
        for info in account_map.values()
        if isinstance(info, dict)
    }
    manual_names_lower: set[str] = set()
    if manual_accounts:
        for m in manual_accounts:
            name = m.get("name", "")
            if name:
                manual_names_lower.add(name.lower())

    seen_ids: set[str] = set()

    for bucket in buckets:
        prefix = f"buckets.json bucket {bucket.id!r}"

        # Duplicate id
        if bucket.id in seen_ids:
            warnings.append(f"{prefix}: duplicate bucket id")
        seen_ids.add(bucket.id)

        # Empty accounts list
        if not bucket.accounts:
            warnings.append(f"{prefix}: no accounts listed")

        # Empty owners list
        if not bucket.owners:
            warnings.append(f"{prefix}: no owners listed")

        # Each owner must be known
        for owner in bucket.owners:
            if owner not in known_owners:
                warnings.append(
                    f"{prefix}: owner {owner!r} not found in any account in accounts.json"
                )

        # Each account name must resolve
        for acc_name in bucket.accounts:
            needle = acc_name.lower()
            resolved = any(needle in dn or dn in needle for dn in all_display_names_lower) or \
                       any(needle in mn or mn in needle for mn in manual_names_lower)
            if not resolved:
                warnings.append(
                    f"{prefix}: account {acc_name!r} not found in accounts.json or manual_balances.json"
                )

    return warnings
