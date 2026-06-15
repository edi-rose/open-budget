"""Rules-based categoriser.

Reads `config/category_rules.json`, applies them to a list of
transactions, returns the same shape with `final_category`,
`final_category_top` and `category_source` added.

Rules schema (one per entry):
    {
        "pattern": str,            # Python regex, matched case-insensitively
        "category": str?,          # canonical category — required unless `ignore` is true
        "ignore":   bool?,         # true → matched txns are excluded from all spend rollups
        "owner":    str?,          # optional: rule applies only when owner matches
        "priority": int            # higher wins; ties broken by file order
    }

Match target: `merchant` (preferred) then `description`.

Outcomes (in priority order):
    Match with category:    final_category = rule.category,    source = "rule"
    Match with ignore:      final_category = "Ignored",        source = "ignore"
    Akahu map hit:          final_category = mapped category,  source = "akahu_map"
    Akahu map ignore:       final_category = "Ignored",        source = "ignore"
    No match, has akahu:    final_category = akahu_category,   source = "akahu"
    No match, blank akahu:  final_category = "Uncategorised",  source = "default"
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import AKAHU_CATEGORY_MAP_FILE, CATEGORIES_FILE, CATEGORY_RULES_FILE, read_json

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Rule loading + validation
# ---------------------------------------------------------------------------


IGNORED_LABEL = "Ignored"


@dataclass
class Rule:
    pattern: str
    category: str = ""
    priority: int = 0
    owner: str | None = None
    ignore: bool = False
    _re: re.Pattern[str] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        try:
            self._re = re.compile(self.pattern, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"Invalid regex in rule {self.pattern!r}: {exc}") from exc
        if not self.ignore and not self.category:
            raise ValueError(
                f"Rule {self.pattern!r} must have either `category` or `ignore: true`."
            )

    def matches(self, *fields: str) -> bool:
        return any(self._re.search(f) for f in fields if f)


def load_akahu_map(path: Path = AKAHU_CATEGORY_MAP_FILE) -> dict[str, str | None]:
    """Load config/akahu_category_map.json.

    Returns a dict mapping Akahu category name → taxonomy path (or None to ignore).
    Missing file returns an empty dict (safe default — no mapping applied).
    """
    raw = read_json(path)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RuntimeError(f"{path} must be a JSON object")
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def load_rules(path: Path = CATEGORY_RULES_FILE) -> list[Rule]:
    """Read rules from disk. Skips entries whose only field is `_comment`."""
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Could not parse {path}: {exc}") from exc
    if not isinstance(raw, list):
        raise RuntimeError(f"{path} must be a JSON array")

    rules: list[Rule] = []
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise RuntimeError(f"{path} entry #{i} is not an object: {entry!r}")
        # Skip pure-comment entries
        if set(entry.keys()) <= {"_comment"}:
            continue
        try:
            rules.append(Rule(
                pattern=entry["pattern"],
                category=entry.get("category", ""),
                priority=int(entry.get("priority", 0)),
                owner=entry.get("owner"),
                ignore=bool(entry.get("ignore", False)),
            ))
        except KeyError as exc:
            raise RuntimeError(
                f"{path} entry #{i} missing required field {exc}: {entry!r}"
            ) from exc
        except ValueError as exc:
            raise RuntimeError(f"{path} entry #{i}: {exc}") from exc
    return rules


def load_taxonomy(path: Path = CATEGORIES_FILE) -> set[str]:
    """Return the set of all valid category paths (e.g. 'Eating Out > Coffee')."""
    raw = read_json(path)
    if raw is None:
        return set()
    if not isinstance(raw, dict):
        raise RuntimeError(f"{path} must be a JSON object")

    out: set[str] = set()

    def walk(prefix: str, node: dict[str, Any]) -> None:
        for key, child in node.items():
            if key == "_comment":
                continue
            full = f"{prefix} > {key}" if prefix else key
            out.add(full)
            if isinstance(child, dict):
                walk(full, child)

    walk("", raw)
    return out


def validate_rules(rules: list[Rule], taxonomy: set[str]) -> list[str]:
    """Return a list of human-readable warnings (unknown categories, etc.)."""
    if not taxonomy:
        return []
    warnings: list[str] = []
    for r in rules:
        if r.ignore:
            continue
        if r.category not in taxonomy:
            warnings.append(
                f"Rule pattern={r.pattern!r} → category {r.category!r} not in taxonomy"
            )
    return warnings


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------


def apply_rules(
    transactions: list[dict[str, Any]],
    rules: list[Rule],
    akahu_map: dict[str, str | None] | None = None,
) -> list[dict[str, Any]]:
    """Return a new list of transactions with `final_category` etc. populated.

    Doesn't mutate input. Stable: same inputs → identical output.

    `akahu_map` (from load_akahu_map) is checked after regex rules but before
    the raw Akahu category fallback, so it can normalise Akahu category names
    into your own taxonomy without requiring a regex rule per merchant.
    """
    if akahu_map is None:
        akahu_map = load_akahu_map()

    # Sort rules by priority desc; preserve original order on ties.
    ordered = sorted(enumerate(rules), key=lambda ir: (-ir[1].priority, ir[0]))

    out: list[dict[str, Any]] = []
    for txn in transactions:
        merchant = txn.get("merchant", "") or ""
        description = txn.get("description", "") or ""
        owner = txn.get("owner", "")
        akahu_cat = txn.get("akahu_category", "") or ""

        matched: Rule | None = None
        for _, rule in ordered:
            if rule.owner and rule.owner != owner:
                continue
            if rule.matches(merchant, description):
                matched = rule
                break

        if matched is not None:
            if matched.ignore:
                final = IGNORED_LABEL
                source = "ignore"
            else:
                final = matched.category
                source = "rule"
        elif akahu_cat and akahu_cat in akahu_map:
            mapped = akahu_map[akahu_cat]
            if mapped is None:
                final = IGNORED_LABEL
                source = "ignore"
            else:
                final = mapped
                source = "akahu_map"
        elif akahu_cat:
            final = akahu_cat
            source = "akahu"
        else:
            final = "Uncategorised"
            source = "default"

        new = dict(txn)
        new["final_category"] = final
        new["final_category_top"] = final.split(" > ", 1)[0]
        new["category_source"] = source
        out.append(new)
    return out


SALARY_CATEGORY = "Income > Salary"


def _cycles_for_owner(
    transactions: list[dict[str, Any]],
    owner: str,
    salary_category: str,
) -> list[tuple[str, str]] | None:
    """Return sorted [(pay_date, cycle_label)] for one owner, or None if no salary."""
    pay_dates = sorted(
        t["date"][:10]
        for t in transactions
        if (
            t.get("final_category") == salary_category
            and t.get("date")
            and t.get("owner") == owner
        )
    )
    if not pay_dates:
        return None
    return [(pd, pd[:7]) for pd in pay_dates]


def _stamp_cycle(txn: dict[str, Any], cycles: list[tuple[str, str]]) -> dict[str, Any]:
    """Return a copy of *txn* with pay_cycle set from *cycles*."""
    date_str = (txn.get("date") or "")[:10]
    label = cycles[0][1]   # default: before first pay → first cycle
    for pay_date, cycle_label in cycles:
        if date_str >= pay_date:
            label = cycle_label
        else:
            break
    new = dict(txn)
    new["pay_cycle"] = label
    return new


def assign_pay_cycles_from_salary(
    transactions: list[dict[str, Any]],
    salary_category: str = SALARY_CATEGORY,
) -> list[dict[str, Any]]:
    """Re-stamp pay_cycle on every transaction using actual salary pay dates.

    Each owner's salary stream is processed independently, so two people with
    different pay rhythms (e.g. fortnightly on different schedules) each get
    their own cycle boundaries.

    Rather than a fixed day-of-month rule, each cycle starts the day salary
    lands in the account (determined by transactions categorised as
    `salary_category`). The cycle is labelled "YYYY-MM" matching the pay date.

    Example: paid 2026-04-18 → all transactions from 2026-04-18 up to (but not
    including) the next pay date belong to cycle "2026-04".

    Transactions before the first pay date on record for an owner are assigned
    to that owner's earliest known cycle.

    If no salary transactions are found for any owner, the input is returned
    unchanged so the fixed-date fallback from transform.py remains in effect.
    """
    owners = sorted({t.get("owner", "") for t in transactions if t.get("owner")})

    # Build per-owner cycle maps; skip owners without salary data.
    owner_cycles: dict[str, list[tuple[str, str]]] = {}
    for owner in owners:
        cycles = _cycles_for_owner(transactions, owner, salary_category)
        if cycles:
            owner_cycles[owner] = cycles

    if not owner_cycles:
        logger.debug("assign_pay_cycles_from_salary: no salary transactions found, skipping.")
        return transactions

    for owner, cycles in owner_cycles.items():
        logger.debug(
            "assign_pay_cycles_from_salary: owner=%s, %d pay events → cycles %s",
            owner, len(cycles), [c[1] for c in cycles],
        )

    out: list[dict[str, Any]] = []
    for txn in transactions:
        owner = txn.get("owner", "")
        if not txn.get("date") or owner not in owner_cycles:
            out.append(txn)
            continue
        out.append(_stamp_cycle(txn, owner_cycles[owner]))

    return out


def coverage_summary(transactions: list[dict[str, Any]]) -> dict[str, int]:
    """Count transactions by classification source.

    Counts are mutually exclusive and sum to len(transactions):

      internal   — transfer_role == "internal" with confidence "paired" or "rule"
                   (pair-matched or transfer_rules.json matched; NOT from legacy ignore rules)
      rule       — category_source == "rule"  (spend/income category assigned by rules)
      akahu_map  — category_source == "akahu_map"
      ignore     — category_source == "ignore" (legacy ignore: true rules still in use)
      akahu      — category_source == "akahu"
      default    — category_source == "default" (uncategorised)
    """
    counts: dict[str, int] = {
        "internal": 0,
        "rule": 0,
        "akahu_map": 0,
        "akahu": 0,
        "default": 0,
        "ignore": 0,
    }
    for t in transactions:
        # Transfer-classified internals (pair-matched or rule-matched by transfers.py)
        # take priority over the category_source bucket so they're visible in reporting.
        if (
            t.get("transfer_role") == "internal"
            and t.get("transfer_confidence") in ("paired", "rule")
        ):
            counts["internal"] += 1
        else:
            src = t.get("category_source", "default")
            counts[src] = counts.get(src, 0) + 1
    return counts
