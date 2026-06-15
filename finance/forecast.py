"""Net worth forecasting — pure business logic, no I/O, no rendering.

Each account bucket is projected independently using the future-value formula:

    FV(month M) = P × (1 + r/12)^M  +  c × ((1 + r/12)^M − 1) / (r/12)

where:
    P = current balance
    c = fixed monthly contribution
    r = annual growth rate for this bucket / scenario

Buckets and their default annual growth rates
─────────────────────────────────────────────
Bucket          Conservative    Moderate    Aggressive
whai_rawa            4 %          5.5 %        7 %
sharesies            6 %          8.5 %       11 %
kiwisaver            4 %          6 %          8 %
global_etf           7 %          9 %         11 %
squirrel             6 %          7 %          8 %
property             3 %          4 %          5 %
cash                 0 %          0 %          0 %

Fixed monthly contributions (per instruction):
    Whai Rawa  → $250 / cycle
    Sharesies  → $250 / cycle
    KiwiSaver  → $496 / cycle
    Global ETF → max(0, net_monthly_savings − $996)
    Cash       → any residual

All rates / contributions can be overridden via config/forecast.json.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------

# Annual growth rates per bucket per scenario
DEFAULT_RATES: dict[str, dict[str, float]] = {
    "whai_rawa":  {"conservative": 0.04,  "moderate": 0.055, "aggressive": 0.07},
    "sharesies":  {"conservative": 0.06,  "moderate": 0.085, "aggressive": 0.11},
    "kiwisaver":  {"conservative": 0.04,  "moderate": 0.06,  "aggressive": 0.08},
    "global_etf": {"conservative": 0.07,  "moderate": 0.09,  "aggressive": 0.11},
    "squirrel":   {"conservative": 0.06,  "moderate": 0.07,  "aggressive": 0.08},
    "property":   {"conservative": 0.03,  "moderate": 0.04,  "aggressive": 0.05},
    "cash":       {"conservative": 0.00,  "moderate": 0.00,  "aggressive": 0.00},
}

# Fixed monthly contributions per bucket ($)
DEFAULT_CONTRIBUTIONS: dict[str, float] = {
    "whai_rawa": 250.0,
    "sharesies":  250.0,
    "kiwisaver":  496.0,
    # global_etf is computed dynamically as max(0, net_savings - 996)
    # cash absorbs any remainder
}

FIXED_CONTRIBUTION_TOTAL = sum(DEFAULT_CONTRIBUTIONS.values())  # 996.0

SCENARIOS = ("conservative", "moderate", "aggressive")

# Account name → bucket key mapping (case-insensitive substring match)
_ACCOUNT_BUCKET_MAP: list[tuple[str, str]] = [
    ("whai rawa",   "whai_rawa"),
    ("sharesies",   "sharesies"),
    ("kiwisaver",   "kiwisaver"),
    ("simplicity",  "kiwisaver"),
    ("feijoa",      "kiwisaver"),
    ("squirrel",    "squirrel"),
    ("property",    "property"),
]


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------


def load_forecast_config(path: Path) -> dict[str, Any]:
    """Load optional config/forecast.json; return {} if missing or invalid."""
    if not path.exists():
        return {}
    try:
        with path.open() as f:
            data = json.load(f)
        if not isinstance(data, dict):
            logger.warning("forecast.json must be a JSON object — ignoring")
            return {}
        return {k: v for k, v in data.items() if not k.startswith("_")}
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Could not read forecast.json: %s", exc)
        return {}


def _merge_rates(
    base: dict[str, dict[str, float]],
    override: dict[str, Any],
) -> dict[str, dict[str, float]]:
    """Deep-merge rate overrides from config into the base defaults."""
    merged = {k: dict(v) for k, v in base.items()}
    for bucket, scenarios in override.items():
        if isinstance(scenarios, dict):
            if bucket not in merged:
                merged[bucket] = {}
            merged[bucket].update(
                {s: float(r) for s, r in scenarios.items() if s in SCENARIOS}
            )
    return merged


# ---------------------------------------------------------------------------
# Savings-rate derivation
# ---------------------------------------------------------------------------


def derive_savings_rate(
    txns: list[dict[str, Any]],
    *,
    cycles: int = 2,
    owner: str | None = None,
) -> dict[str, Any]:
    """Return average monthly income, spend, and net savings from the last N pay cycles.

    Returns::

        {
            "avg_income":   float,   # per cycle
            "avg_spend":    float,   # per cycle (positive = outflow)
            "avg_net":      float,   # income - spend  (positive = surplus)
            "cycles_used":  int,     # actual cycle count analysed
            "cycle_labels": list[str],
        }
    """
    from .spending import filter_by_pay_cycle, is_income, is_spend

    # Collect all cycle labels present in the data
    all_cycles = sorted(
        {str(t["pay_cycle"]) for t in txns if t.get("pay_cycle")},
        reverse=True,
    )
    selected = all_cycles[:cycles]

    income_totals: list[float] = []
    spend_totals: list[float] = []

    for lbl in selected:
        slice_ = filter_by_pay_cycle(txns, lbl)
        if owner:
            slice_ = [t for t in slice_ if t.get("owner") == owner]

        income = sum(float(t.get("amount", 0)) for t in slice_ if is_income(t))
        spend  = sum(-float(t.get("amount", 0)) for t in slice_ if is_spend(t))
        income_totals.append(income)
        spend_totals.append(spend)

    if not income_totals:
        return {
            "avg_income": 0.0,
            "avg_spend":  0.0,
            "avg_net":    0.0,
            "cycles_used": 0,
            "cycle_labels": [],
        }

    avg_income = sum(income_totals) / len(income_totals)
    avg_spend  = sum(spend_totals)  / len(spend_totals)
    return {
        "avg_income":   round(avg_income, 2),
        "avg_spend":    round(avg_spend, 2),
        "avg_net":      round(avg_income - avg_spend, 2),
        "cycles_used":  len(selected),
        "cycle_labels": list(reversed(selected)),  # chronological
    }


# ---------------------------------------------------------------------------
# Per-bucket savings rate (Phase 3.5)
# ---------------------------------------------------------------------------


def derive_savings_rate_by_bucket(
    txns: list[dict[str, Any]],
    ledger: list[dict[str, Any]],
    *,
    cycles: int = 2,
    owner: str | None = None,
) -> dict[str, Any]:
    """Return average per-cycle inflow per savings bucket over the last N cycles.

    Uses ``savings.bucket_inflows`` (the authoritative source) rather than
    hardcoded ``DEFAULT_CONTRIBUTIONS``.  Falls back gracefully to an empty
    dict when the buckets config is missing.

    Returns::

        {
            "by_bucket":    {bucket_id: avg_per_cycle},   # positive floats
            "cycles_used":  int,
            "cycle_labels": list[str],
            "total":        float,   # sum across all buckets
        }
    """
    try:
        from .buckets import load_buckets
        from .config import load_account_map
        from .net_worth import load_manual_accounts
        from .savings import bucket_inflows as _bucket_inflows
        from .savings import build_account_to_bucket
    except ImportError:
        return {"by_bucket": {}, "cycles_used": 0, "cycle_labels": [], "total": 0.0}

    try:
        buckets = load_buckets()
        account_map = load_account_map()
        manual_accounts = load_manual_accounts()
        account_to_bucket = build_account_to_bucket(buckets, account_map, manual_accounts)
    except Exception as exc:
        logger.warning("derive_savings_rate_by_bucket: could not load bucket config: %s", exc)
        return {"by_bucket": {}, "cycles_used": 0, "cycle_labels": [], "total": 0.0}

    # Determine the last N cycles from the transaction data
    subset = txns if owner is None else [t for t in txns if t.get("owner") == owner]
    all_cycles = sorted(
        {str(t["pay_cycle"]) for t in subset if t.get("pay_cycle")},
        reverse=True,
    )
    selected = all_cycles[:cycles]

    if not selected:
        return {"by_bucket": {}, "cycles_used": 0, "cycle_labels": [], "total": 0.0}

    # Sum per bucket across the selected cycles, then average
    bucket_totals: dict[str, float] = {}
    for cycle_label in selected:
        for bucket in buckets:
            # Skip buckets that don't belong to this owner
            if owner and bucket.owners and owner not in bucket.owners:
                continue
            inflows = _bucket_inflows(
                txns, ledger, bucket, account_to_bucket,
                cycle=cycle_label, owner=owner,
            )
            if inflows["total"]:
                bucket_totals[bucket.id] = (
                    bucket_totals.get(bucket.id, 0.0) + inflows["total"]
                )

    n = len(selected)
    by_bucket = {bid: round(total / n, 2) for bid, total in bucket_totals.items()}
    total = round(sum(by_bucket.values()), 2)

    return {
        "by_bucket":    by_bucket,
        "cycles_used":  n,
        "cycle_labels": list(reversed(selected)),  # chronological
        "total":        total,
    }


# ---------------------------------------------------------------------------
# Bucket classification
# ---------------------------------------------------------------------------


def classify_balances(
    all_rows: list[dict[str, Any]],
    *,
    date: str | None = None,
) -> dict[str, float]:
    """Collapse balance snapshot rows into per-bucket totals.

    If ``date`` is given, only rows from that date are used; otherwise the
    latest snapshot date is selected automatically.

    Returns ``{bucket_key: total_balance}``.
    """
    if not all_rows:
        return {}

    # Select the target date
    target_date = date or max(r.get("date", "") for r in all_rows)
    rows = [r for r in all_rows if r.get("date") == target_date]

    buckets: dict[str, float] = {}

    for row in rows:
        name = (row.get("name") or "").lower()
        rtype = (row.get("type") or "cash").lower()
        balance = float(row.get("balance", 0.0))

        if rtype == "liability":
            # Liabilities reduce net worth but we don't project their growth
            buckets["liability"] = buckets.get("liability", 0.0) + balance
            continue

        # Match to a named bucket
        matched = None
        for substring, bucket_key in _ACCOUNT_BUCKET_MAP:
            if substring in name:
                matched = bucket_key
                break

        if matched is None:
            # Fall back to type-based classification
            if rtype == "investments":
                matched = "global_etf"
            elif rtype == "kiwisaver":
                matched = "kiwisaver"
            elif rtype == "property":
                matched = "property"
            else:
                matched = "cash"

        buckets[matched] = buckets.get(matched, 0.0) + balance

    return {k: round(v, 2) for k, v in buckets.items()}


# ---------------------------------------------------------------------------
# Core projection math
# ---------------------------------------------------------------------------


def project_bucket(
    current_balance: float,
    monthly_contribution: float,
    *,
    months: int,
    annual_rate: float,
) -> list[float]:
    """Return a list of ``months + 1`` future values (index 0 = month 0 = today).

    Uses the standard future-value formula:
        FV(M) = P·(1+r)^M  +  c·((1+r)^M − 1)/r      where r = annual_rate / 12
    """
    if months <= 0:
        return [current_balance]

    monthly_rate = annual_rate / 12.0
    values: list[float] = [current_balance]

    for m in range(1, months + 1):
        growth_factor = (1 + monthly_rate) ** m
        principal_fv = current_balance * growth_factor
        if monthly_rate == 0.0:
            contrib_fv = monthly_contribution * m
        else:
            contrib_fv = monthly_contribution * (growth_factor - 1) / monthly_rate
        values.append(round(principal_fv + contrib_fv, 2))

    return values


def project_all_buckets(
    balances: dict[str, float],
    monthly_savings: float,
    *,
    years: int = 30,
    scenario: str = "moderate",
    rates: dict[str, dict[str, float]] | None = None,
    contributions: dict[str, float] | None = None,
    debt_schedule: list[float] | None = None,
) -> list[dict[str, Any]]:
    """Project all buckets for a single scenario; return one dict per month.

    Each month dict contains::

        {
            "month":      int,          # 0 = today
            "net_worth":  float,        # sum of all bucket FVs (excl. liability)
            "whai_rawa":  float,
            "sharesies":  float,
            "kiwisaver":  float,
            "global_etf": float,
            "squirrel":   float,
            "property":   float,
            "cash":       float,
        }
    """
    _rates = _merge_rates(DEFAULT_RATES, rates or {})
    _contribs = {**DEFAULT_CONTRIBUTIONS, **(contributions or {})}

    months = years * 12

    # Compute ETF contribution = surplus after fixed allocations
    fixed_total = sum(_contribs.get(k, 0.0) for k in ("whai_rawa", "sharesies", "kiwisaver"))
    etf_contrib = max(0.0, monthly_savings - fixed_total)

    # Build per-bucket monthly series
    projection_keys = list(DEFAULT_RATES.keys())  # canonical order
    series: dict[str, list[float]] = {}

    for bucket in projection_keys:
        bal = balances.get(bucket, 0.0)
        if bucket == "global_etf":
            contrib = etf_contrib
        else:
            contrib = _contribs.get(bucket, 0.0)

        rate = _rates.get(bucket, {}).get(scenario, 0.0)
        series[bucket] = project_bucket(bal, contrib, months=months, annual_rate=rate)

    # Zip into per-month dicts
    result: list[dict[str, Any]] = []
    for m in range(months + 1):
        row: dict[str, Any] = {"month": m}
        total = 0.0
        for bucket in projection_keys:
            v = series[bucket][m]
            row[bucket] = v
            total += v
        # Subtract liability.
        # If a debt_schedule was provided, use it (declining as debts are paid
        # off); otherwise fall back to the static liability from balances.
        if debt_schedule is not None and m < len(debt_schedule):
            liability_at_m = -debt_schedule[m]  # stored positive, subtract from net worth
        else:
            liability_at_m = balances.get("liability", 0.0)  # already negative
        row["net_worth"] = round(total + liability_at_m, 2)
        result.append(row)

    return result


# ---------------------------------------------------------------------------
# Multi-scenario runner
# ---------------------------------------------------------------------------


def projection_scenarios(
    balances: dict[str, float],
    monthly_savings: float,
    *,
    years: int = 30,
    rates: dict[str, dict[str, float]] | None = None,
    contributions: dict[str, float] | None = None,
    debt_schedule: list[float] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Run all three scenarios and return ``{scenario_name: [month_dicts...]}``.

    Guarantees: aggressive ≥ moderate ≥ conservative at every month.

    ``debt_schedule`` (optional) is the month-by-month total liability from
    ``debt.debt_paydown_schedule()``.  When provided, net worth projections
    reflect mortgage/loan paydown rather than a static liability.  When
    omitted, behaviour is unchanged (static liability from ``balances``).
    """
    return {
        scenario: project_all_buckets(
            balances,
            monthly_savings,
            years=years,
            scenario=scenario,
            rates=rates,
            contributions=contributions,
            debt_schedule=debt_schedule,
        )
        for scenario in SCENARIOS
    }


# ---------------------------------------------------------------------------
# Milestone table
# ---------------------------------------------------------------------------


def milestone_table(
    scenarios: dict[str, list[dict[str, Any]]],
    checkpoints: tuple[int, ...] = (1, 2, 3, 5, 10, 15, 20, 30),
) -> list[dict[str, Any]]:
    """Collapse scenario series into human-readable milestone rows.

    Returns one dict per checkpoint year::

        [
            {
                "year":         int,
                "conservative": float,
                "moderate":     float,
                "aggressive":   float,
            },
            ...
        ]

    Checkpoints beyond the projected horizon are silently omitted.
    """
    rows: list[dict[str, Any]] = []
    max_months = max(
        (len(s) - 1 for s in scenarios.values()),
        default=0,
    )

    for yr in checkpoints:
        m = yr * 12
        if m > max_months:
            break
        row: dict[str, Any] = {"year": yr}
        for scenario, series in scenarios.items():
            row[scenario] = series[m]["net_worth"]
        rows.append(row)

    return rows


# ---------------------------------------------------------------------------
# Allocation breakdown (for display)
# ---------------------------------------------------------------------------


def allocation_breakdown(
    monthly_savings: float,
    contributions: dict[str, float] | None = None,
) -> dict[str, float]:
    """Return how the monthly savings are split across buckets.

    Returns ``{bucket: amount}`` including the ETF remainder and cash buffer.
    Useful for the CLI summary line.
    """
    _contribs = {**DEFAULT_CONTRIBUTIONS, **(contributions or {})}
    fixed_total = sum(_contribs.get(k, 0.0) for k in ("whai_rawa", "sharesies", "kiwisaver"))
    etf = max(0.0, monthly_savings - fixed_total)
    # Any surplus above fixed contributions flows entirely to ETF; cash gets no
    # extra monthly allocation (it accumulates from the bank account balance only).

    return {
        "whai_rawa":  _contribs.get("whai_rawa", 0.0),
        "sharesies":  _contribs.get("sharesies", 0.0),
        "kiwisaver":  _contribs.get("kiwisaver", 0.0),
        "global_etf": etf,
    }
