"""Debt tracking — pure business logic, no I/O, no rendering.

Reads ``config/debts.json`` and (optionally) ``config/debt_payments_map.json``
to model every tracked debt: balance, interest rate, scheduled payment, and
projected payoff.

Debt shape (config/debts.json)
-------------------------------
Each entry in the array::

    {
        "name": "Home Loan",
        "type": "home_loan",
        "owner": "edi",
        "lender": "Example Bank",
        "balance": 412500.00,
        "rate": 0.0649,
        "monthly_payment": 2680.00,
        "term_months_remaining": 312,
        "start_date": "2022-08-15",
        "notes": "Fixed until 2027-08"
    }

Or with live Akahu balance::

    {
        "name": "Visa",
        "type": "credit_card",
        "akahu_account_id": "acc_xxx",
        "rate": 0.2095,
        "credit_limit": 8000,
        "monthly_payment": 0
    }

Type values: home_loan, student_loan, credit_card, personal_loan, auto_loan, other.

Balance is always stored *positive* (the debt amount).
rate is annual decimal (0.0649 = 6.49%).
monthly_payment is the scheduled minimum; actuals come from transactions.
auto_deducted = True means the payment never appears as a bank transaction (e.g. PAYE).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from .config import CONFIG_DIR, read_json

DEBTS_FILE = CONFIG_DIR / "debts.json"
DEBT_PAYMENTS_MAP_FILE = CONFIG_DIR / "debt_payments_map.json"

VALID_TYPES = frozenset(
    {"home_loan", "student_loan", "credit_card", "personal_loan", "auto_loan", "other"}
)


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class Debt:
    name: str
    type: str                       # one of VALID_TYPES
    balance: float                  # positive; may be 0 if akahu_account_id will resolve
    rate: float                     # annual decimal
    monthly_payment: float          # scheduled minimum
    owner: str = ""
    lender: str = ""
    akahu_account_id: str = ""
    term_months_remaining: int | None = None
    start_date: date | None = None
    credit_limit: float | None = None
    auto_deducted: bool = False
    notes: str = ""


@dataclass
class DebtStatus:
    debt: Debt
    current_balance: float           # resolved from snapshot or static
    paid_this_cycle: float           # from transactions + payments map
    months_left: int | None          # None when payment ≤ interest (never amortises)
    payoff_date: date | None         # projected payoff date

    @property
    def monthly_interest(self) -> float:
        """Current monthly interest charge at the current balance."""
        return round(self.current_balance * self.debt.rate / 12, 2)

    @property
    def pct_original_paid(self) -> float | None:
        """Percentage of original balance paid, if start_date + original balance can be inferred."""
        # We can infer original balance if we have both current balance and term/start_date.
        # For now surface None — the HTML renderer will skip the column when None.
        return None


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------


def load_debts(path: Path = DEBTS_FILE) -> list[Debt]:
    """Return a list of Debt objects from ``config/debts.json``.

    Skips ``_comment`` entries. Returns an empty list when the file doesn't
    exist or contains only comment entries — this is the normal zero-debts case.
    """
    raw = read_json(path)
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise RuntimeError(f"{path} must be a JSON array")

    debts: list[Debt] = []
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            continue
        if "_comment" in entry and len(entry) == 1:
            continue  # template comment entry
        if "_comment" in entry and "name" not in entry:
            continue  # comment-only entry
        name = str(entry.get("name", "")).strip()
        if not name:
            continue
        dtype = str(entry.get("type", "other")).lower()
        if dtype not in VALID_TYPES:
            raise RuntimeError(
                f"{path} entry #{idx}: unknown type {dtype!r}. "
                f"Valid types: {', '.join(sorted(VALID_TYPES))}"
            )
        balance = float(entry.get("balance", 0.0))
        rate = float(entry.get("rate", 0.0))
        monthly_payment = float(entry.get("monthly_payment", 0.0))
        term_raw = entry.get("term_months_remaining")
        term = int(term_raw) if term_raw is not None else None
        start_raw = entry.get("start_date")
        start = date.fromisoformat(start_raw) if start_raw else None
        credit_limit_raw = entry.get("credit_limit")
        credit_limit = float(credit_limit_raw) if credit_limit_raw is not None else None
        debts.append(
            Debt(
                name=name,
                type=dtype,
                balance=abs(balance),
                rate=rate,
                monthly_payment=monthly_payment,
                owner=str(entry.get("owner", "")),
                lender=str(entry.get("lender", "")),
                akahu_account_id=str(entry.get("akahu_account_id", "")),
                term_months_remaining=term,
                start_date=start,
                credit_limit=credit_limit,
                auto_deducted=bool(entry.get("auto_deducted", False)),
                notes=str(entry.get("notes", "")),
            )
        )
    return debts


def load_debt_payments_map(path: Path = DEBT_PAYMENTS_MAP_FILE) -> list[dict[str, str]]:
    """Return payment-map entries (skips ``_comment`` entries).

    Each entry: ``{"debt": "<debt name>", "pattern": "<regex>"}``.
    """
    raw = read_json(path)
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise RuntimeError(f"{path} must be a JSON array")
    return [
        r for r in raw
        if isinstance(r, dict) and "debt" in r and "pattern" in r
    ]


# ---------------------------------------------------------------------------
# Balance resolution
# ---------------------------------------------------------------------------


def resolve_current_balance(
    debt: Debt,
    latest_snapshot: list[dict[str, Any]],
) -> float:
    """Return the best-available current balance for a debt.

    If the debt has an ``akahu_account_id``, look it up in the latest snapshot
    and return the absolute value of the matched row's balance.  Falls back to
    ``debt.balance`` (or 0) when no snapshot row matches.

    If no ``akahu_account_id``, returns ``debt.balance`` directly.
    """
    if not debt.akahu_account_id:
        return abs(debt.balance)
    for row in latest_snapshot:
        if row.get("akahu_id") == debt.akahu_account_id or row.get("name", "").lower() in debt.name.lower():
            return abs(float(row.get("balance", debt.balance)))
    # Fallback to static balance
    return abs(debt.balance)


# ---------------------------------------------------------------------------
# Amortisation math
# ---------------------------------------------------------------------------


def months_to_payoff(
    balance: float,
    rate: float,
    monthly_payment: float,
) -> int | None:
    """Calculate months until a debt is paid off via standard amortisation.

    Parameters
    ----------
    balance:         current remaining balance (positive)
    rate:            annual interest rate as a decimal (0.065 = 6.5%)
    monthly_payment: scheduled monthly payment amount

    Returns
    -------
    int    — number of months until balance reaches zero
    None   — when payment can never retire the debt (payment ≤ monthly interest)
             or when no payment is scheduled

    Special cases
    -------------
    * rate == 0 (interest-free): ceiling division of balance / payment.
    * balance <= 0: returns 0 immediately.
    * monthly_payment <= 0: returns None.
    """
    if balance <= 0:
        return 0
    if monthly_payment <= 0:
        return None
    if rate == 0.0:
        return math.ceil(balance / monthly_payment)
    monthly_rate = rate / 12
    monthly_interest = balance * monthly_rate
    if monthly_payment <= monthly_interest:
        return None  # payment doesn't cover interest — will never amortise
    # Standard formula: n = -log(1 - r*P/c) / log(1+r)
    n = -math.log(1 - monthly_rate * balance / monthly_payment) / math.log(1 + monthly_rate)
    return math.ceil(n)


def amortise(
    balance: float,
    rate: float,
    monthly_payment: float,
    months: int,
) -> list[float]:
    """Return month-by-month remaining balance over ``months`` months.

    The list has length ``months + 1``:
        index 0 → starting balance
        index k → remaining balance after k payments

    Once the balance reaches zero it stays at zero.  If the payment doesn't
    cover the monthly interest, the balance grows each month (negative
    amortisation) — the list still returns the real numbers so the caller can
    detect and warn.
    """
    result: list[float] = [round(balance, 2)]
    b = balance
    monthly_rate = rate / 12
    for _ in range(months):
        if b <= 0:
            result.append(0.0)
            continue
        interest = b * monthly_rate
        b = b + interest - monthly_payment
        result.append(round(max(b, 0.0), 2) if monthly_payment > interest else round(b, 2))
    return result


def payoff_date_from_months(months_left: int, today: date | None = None) -> date:
    """Return the calendar date when a debt will be paid off.

    Advances ``today`` by ``months_left`` months, rounding to the first of
    the landing month.
    """
    today = today or date.today()
    total_months = (today.year * 12 + today.month - 1) + months_left
    year = total_months // 12
    month = total_months % 12 + 1
    return date(year, month, 1)


# ---------------------------------------------------------------------------
# Transaction linkage — "paid this cycle"
# ---------------------------------------------------------------------------


def payments_in_period(
    transactions: list[dict[str, Any]],
    debt_payments_map: list[dict[str, str]],
    debt: Debt,
    start: str,
    end: str,
) -> float:
    """Sum real paydown transactions for ``debt`` between ``start`` and ``end``.

    Schema v2 path (preferred): matches transactions where
        transfer_role == "internal"
        transfer_kind in ("debt_payment", "cc_purchase_clearing")
        counter_account_id matches debt.akahu_account_id or debt.name

    Legacy path (fallback): when a transaction has no transfer_role,
    falls back to regex matching via debt_payments_map patterns.

    Parameters
    ----------
    transactions:      list of categorised transaction dicts (need 'date',
                       'description', 'amount')
    debt_payments_map: from load_debt_payments_map() — used for legacy fallback
    debt:              the Debt to look up
    start, end:        ISO date strings (inclusive)
    """
    if debt.auto_deducted:
        return 0.0  # payment never appears as a transaction

    # Compile legacy fallback patterns (used only when transfer_role absent)
    legacy_patterns: list[re.Pattern[str]] = []
    for entry in debt_payments_map:
        if entry.get("debt", "") == debt.name:
            try:
                legacy_patterns.append(re.compile(entry["pattern"], re.IGNORECASE))
            except re.error:
                pass

    total = 0.0
    for txn in transactions:
        txn_date = txn.get("date", "")
        if not (start <= txn_date <= end):
            continue

        matched = False

        # --- Schema v2 path ---
        if txn.get("transfer_role") is not None:
            role = txn.get("transfer_role")
            kind = txn.get("transfer_kind")
            counter = txn.get("counter_account_id") or ""
            if role == "internal" and kind in ("debt_payment", "cc_purchase_clearing"):
                # Match on akahu_account_id first, then fall back to name substring
                if debt.akahu_account_id and counter == debt.akahu_account_id:
                    matched = True
                elif debt.name and counter and (
                    debt.name.lower() in counter.lower()
                    or counter.lower() in debt.name.lower()
                ):
                    matched = True

        # --- Legacy fallback path ---
        else:
            if legacy_patterns:
                desc = str(txn.get("description", "") or txn.get("merchant", "") or "")
                if any(p.search(desc) for p in legacy_patterns):
                    matched = True

        if matched:
            total += abs(float(txn.get("amount", 0.0)))

    return round(total, 2)


# ---------------------------------------------------------------------------
# Debt summary — the main entry point for all downstream renderers
# ---------------------------------------------------------------------------


def debt_summary(
    debts: list[Debt],
    latest_snapshot: list[dict[str, Any]],
    transactions: list[dict[str, Any]],
    debt_payments_map: list[dict[str, str]],
    cycle_start: str = "",
    cycle_end: str = "",
    today: date | None = None,
) -> dict[str, Any]:
    """Compose a complete debt summary dict for CLI and HTML rendering.

    Returns a well-formed dict even when ``debts`` is empty — every
    downstream renderer can treat "no debts" as the normal case.

    Keys
    ----
    has_debts:           bool — False when debts list is empty
    total_owed:          float
    weighted_avg_rate:   float (weighted by balance)
    total_min_payments:  float (sum of monthly_payment)
    total_paid_cycle:    float (sum of transaction-matched payments)
    debts:               list of per-debt detail dicts
    """
    today = today or date.today()

    if not debts:
        return {
            "has_debts": False,
            "total_owed": 0.0,
            "weighted_avg_rate": 0.0,
            "total_min_payments": 0.0,
            "total_paid_cycle": 0.0,
            "debts": [],
        }

    rows: list[dict[str, Any]] = []
    total_owed = 0.0
    total_weight = 0.0  # for weighted-average rate
    total_min = 0.0
    total_paid = 0.0

    for debt in debts:
        balance = resolve_current_balance(debt, latest_snapshot)
        paid = payments_in_period(transactions, debt_payments_map, debt, cycle_start, cycle_end)
        mths = months_to_payoff(balance, debt.rate, debt.monthly_payment)
        pdate = payoff_date_from_months(mths, today) if mths is not None else None

        total_owed += balance
        total_weight += balance * debt.rate
        total_min += debt.monthly_payment
        total_paid += paid

        rows.append(
            {
                "name": debt.name,
                "type": debt.type,
                "owner": debt.owner,
                "lender": debt.lender,
                "balance": round(balance, 2),
                "rate": debt.rate,
                "monthly_payment": debt.monthly_payment,
                "paid_this_cycle": paid,
                "months_left": mths,
                "payoff_date": pdate.isoformat() if pdate else None,
                "auto_deducted": debt.auto_deducted,
                "notes": debt.notes,
                "credit_limit": debt.credit_limit,
            }
        )

    weighted_avg_rate = (total_weight / total_owed) if total_owed > 0 else 0.0

    return {
        "has_debts": True,
        "total_owed": round(total_owed, 2),
        "weighted_avg_rate": round(weighted_avg_rate, 6),
        "total_min_payments": round(total_min, 2),
        "total_paid_cycle": round(total_paid, 2),
        "debts": rows,
    }


# ---------------------------------------------------------------------------
# Forecast helper
# ---------------------------------------------------------------------------


def debt_paydown_schedule(
    debts: list[Debt],
    months: int,
    latest_snapshot: list[dict[str, Any]] | None = None,
) -> list[float]:
    """Return projected total liability balance for each of the next ``months``.

    Returns a list of length ``months + 1`` where index 0 is the current
    total balance and index k is the projected total after k months of
    scheduled payments.

    When ``debts`` is empty, returns a flat list of zeros — same behaviour
    as today's static-liability path.
    """
    snapshot = latest_snapshot or []
    if not debts:
        return [0.0] * (months + 1)

    # Build per-debt amortisation schedules, then sum column-wise
    schedules: list[list[float]] = []
    for debt in debts:
        balance = resolve_current_balance(debt, snapshot)
        schedules.append(amortise(balance, debt.rate, debt.monthly_payment, months))

    result: list[float] = []
    for m in range(months + 1):
        result.append(round(sum(s[m] for s in schedules), 2))
    return result
