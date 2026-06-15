#!/usr/bin/env python3
"""One-shot migration: manual_contributions.json v1 → v2.

V1 shape (account-name keys, no owner, no bucket ids):
    [
      {"cycle_start": "2026-02-20", "cycle_end": "2026-03-19",
       "Simplicity — Edi's Kiwisaver": 331.50, "Whai Rawa": 250.00, ...}
    ]

V2 shape (per-owner entries, bucket-id keys, explicit cycle label):
    {
      "_schema": 2,
      "entries": [
        {
          "cycle_start": "2026-02-20",
          "cycle_end":   "2026-03-19",
          "cycle":       "2026-03",
          "owner":       "edi",
          "income_post_tax": 5500.00,
          "buckets": {
            "emergency_fund":  2000.00,
            "long_term_invest": 250.00,
            "edi_retirement":  331.50
          }
        }
      ]
    }

Run from the project root:
    python3 scripts/migrate_contributions_v2.py
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / "config"
SRC = CONFIG / "manual_contributions.json"
DST = CONFIG / "manual_contributions.json"

# ---------------------------------------------------------------------------
# Explicit account-name → (owner, bucket_id) mapping.
# Update this if accounts are added or renamed.
# ---------------------------------------------------------------------------

ACCOUNT_MAP: dict[str, tuple[str, str]] = {
    # Edi KiwiSaver (employer + member contributions, no Akahu feed)
    "Simplicity — Edi's Kiwisaver": ("edi", "edi_retirement"),
    # Whai Rawa savings scheme (manual because no Akahu feed)
    "Whai Rawa": ("edi", "long_term_invest"),
    # Squirrel P2P savings
    "Squirrel": ("edi", "emergency_fund"),
    # Sharesies — Edi's Investments contributions captured here when Akahu
    # doesn't see the transfer (e.g. direct bank file upload)
    "Sharesies — Edi's Investments": ("edi", "long_term_invest"),
    # Tyla KiwiSaver (Feijoa provider)
    "Feijoa KiwiSaver": ("tyla", "tyla_retirement"),
}

# Fields to carry forward as-is at the entry level (not bucket amounts)
PASSTHROUGH_FIELDS = {"cycle_start", "cycle_end", "income_post_tax"}
SKIP_FIELDS = {"_comment"}


def derive_cycle_label(entry: dict) -> str:
    """Derive YYYY-MM cycle label from cycle_end (the pay period it closes)."""
    end = entry.get("cycle_end", "")
    if end and len(end) >= 7:
        # cycle_end = last day of the cycle → the cycle is named by the following
        # month (pay date month). E.g. cycle_end 2026-03-19 → cycle "2026-03".
        return end[:7]
    start = entry.get("cycle_start", "")
    if start and len(start) >= 7:
        return start[:7]
    return "unknown"


def migrate() -> None:
    raw = json.loads(SRC.read_text())
    if not isinstance(raw, list):
        print(f"ERROR: {SRC} is not a JSON array. Already migrated?")
        return

    # Detect if already v2
    if isinstance(raw, dict) and raw.get("_schema") == 2:
        print("Already at schema v2 — nothing to do.")
        return

    # Back up original
    bak = SRC.with_suffix(".json.v1.bak")
    shutil.copy2(SRC, bak)
    print(f"Backed up original to {bak}")

    v2_entries: list[dict] = []

    for entry in raw:
        if not isinstance(entry, dict):
            continue
        # Skip pure-comment entries
        if set(entry.keys()) <= SKIP_FIELDS:
            continue

        cycle = derive_cycle_label(entry)

        # Collect per-owner bucket totals for this cycle
        owner_buckets: dict[str, dict[str, float]] = {}
        owner_income: dict[str, float] = {}

        income_post_tax = entry.get("income_post_tax")

        for key, val in entry.items():
            if key in PASSTHROUGH_FIELDS or key in SKIP_FIELDS:
                continue
            if key not in ACCOUNT_MAP:
                print(f"  [warn] Unknown account {key!r} in cycle {cycle} — skipping.")
                continue
            if val is None:
                continue
            try:
                amount = float(val)
            except (TypeError, ValueError):
                continue
            if amount == 0.0:
                continue

            owner, bucket_id = ACCOUNT_MAP[key]
            ob = owner_buckets.setdefault(owner, {})
            ob[bucket_id] = round(ob.get(bucket_id, 0.0) + amount, 2)

        # Emit one entry per owner that has data
        for owner, buckets in owner_buckets.items():
            e: dict = {
                "cycle_start": entry.get("cycle_start", ""),
                "cycle_end":   entry.get("cycle_end", ""),
                "cycle":       cycle,
                "owner":       owner,
            }
            if income_post_tax is not None and owner == "edi":
                e["income_post_tax"] = income_post_tax
            e["buckets"] = buckets
            v2_entries.append(e)

    v2: dict = {
        "_schema": 2,
        "_comment": (
            "Per-cycle contribution ledger (schema v2). "
            "One entry per owner per cycle. "
            "`buckets` keys are bucket IDs from config/buckets.json. "
            "Only include non-zero contributions. "
            "Tier 3 data: only used when Akahu transactions provide nothing for a bucket."
        ),
        "entries": v2_entries,
    }

    DST.write_text(json.dumps(v2, indent=2))
    print(f"Written {len(v2_entries)} v2 entries to {DST}")
    print("Done. Review the file and run `finance validate` to check for issues.")


if __name__ == "__main__":
    migrate()
