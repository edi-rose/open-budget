"""One-shot migration: add role + bucket fields to config/accounts.json
and config/manual_balances.json (schema v1 → v2).

Usage:
    python -m scripts.migrate_accounts_schema_v2

Safety:
    - Writes to <file>.new first, then renames atomically.
    - Creates <file>.bak of the original for rollback.
    - Does NOT overwrite if the file is already at schema v2.

Rollback:
    cp config/accounts.json.bak config/accounts.json
    cp config/manual_balances.json.bak config/manual_balances.json
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ACCOUNTS_FILE = ROOT / "config" / "accounts.json"
MANUAL_FILE = ROOT / "config" / "manual_balances.json"

# ── Backfill data ──────────────────────────────────────────────────────────

ACCOUNT_BACKFILL: dict[str, dict[str, str | None]] = {
    "acc_cmorx8ntm000002ky5onk29ns": {"role": "spending",    "bucket": None},
    "acc_cmorxc2vp000302le2sgefuz7": {"role": "investment",  "bucket": "long_term_invest"},
    "acc_cmorxe6b9000502leaemb8jgz": {"role": "retirement",  "bucket": "edi_retirement"},
    "acc_cmp3jcquf000202l12wrn6dgv": {"role": "spending",    "bucket": None},
    "acc_cmp3jcquh000302l147f4fys8": {"role": "savings",     "bucket": "tyla_savings"},
    "acc_cmp3p77fb000402kz7p16aqhf": {"role": "liability",   "bucket": None},
    "acc_cmp3jf9cf000602l1aeob5jax": {"role": "savings",     "bucket": "tyla_savings"},
    "acc_cmp3jmgpy000m02l14gbc65bz": {"role": "investment",  "bucket": "tyla_long_term_invest"},
    "acc_cmp3jhl4a000902l155fu84qb": {"role": "retirement",  "bucket": "tyla_retirement"},
}

MANUAL_BACKFILL: dict[str, dict[str, str | None]] = {
    "Squirrel":   {"type": "cash",        "role": "savings",    "bucket": "emergency_fund"},
    "Whai Rawa":  {"type": "investments", "role": "investment", "bucket": "long_term_invest"},
}


def _safe_write(path: Path, data: object) -> None:
    new_path = path.with_suffix(path.suffix + ".new")
    bak_path = path.with_suffix(path.suffix + ".bak")
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    new_path.write_text(text)
    # Verify round-trip
    assert json.loads(new_path.read_text()) == data, "Round-trip assertion failed"
    shutil.copy2(path, bak_path)
    new_path.rename(path)
    print(f"  ✓ {path.name}  (backup → {bak_path.name})")


def migrate_accounts() -> None:
    raw = json.loads(ACCOUNTS_FILE.read_text())
    if raw.get("_schema") == 2:
        print(f"  skip {ACCOUNTS_FILE.name}: already at schema v2")
        return
    raw["_schema"] = 2
    for acc_id, fields in ACCOUNT_BACKFILL.items():
        if acc_id in raw:
            raw[acc_id].setdefault("role", fields["role"])
            raw[acc_id].setdefault("bucket", fields["bucket"])
    _safe_write(ACCOUNTS_FILE, raw)


def migrate_manual_balances() -> None:
    raw = json.loads(MANUAL_FILE.read_text())
    if not isinstance(raw, list):
        print(f"  skip {MANUAL_FILE.name}: unexpected format")
        return
    # Check if already migrated (first non-comment entry has role field)
    entries = [r for r in raw if isinstance(r, dict) and "name" in r]
    if entries and "role" in entries[0]:
        print(f"  skip {MANUAL_FILE.name}: already migrated")
        return
    new_list = []
    for entry in raw:
        if not isinstance(entry, dict) or "name" not in entry:
            new_list.append(entry)
            continue
        name = entry["name"]
        bf = MANUAL_BACKFILL.get(name, {})
        updated = dict(entry)
        if "type" in bf:
            updated["type"] = bf["type"]
        if "role" in bf:
            updated.setdefault("role", bf["role"])
        if "bucket" in bf:
            updated.setdefault("bucket", bf["bucket"])
        new_list.append(updated)
    _safe_write(MANUAL_FILE, new_list)


if __name__ == "__main__":
    print("Migrating accounts schema to v2 …")
    migrate_accounts()
    migrate_manual_balances()
    print("Done.")
