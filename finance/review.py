"""Interactive merchant review.

`finance review` walks through every uncategorised merchant in
descending order of spend, lets the user pick a category (or ignore),
and appends a rule to `config/category_rules.json` so future
transactions from the same merchant inherit that decision.

Pure-helpers are at the top so they can be unit-tested without I/O.
The `run_interactive` function does the actual prompting and is
called from `cli.py`.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .categorise import apply_rules, load_rules, load_taxonomy
from .config import CATEGORY_RULES_FILE
from .reporters import console, info, warn
from .store import load_categorised, save_categorised

# ---------------------------------------------------------------------------
# Data shaping (testable, no I/O)
# ---------------------------------------------------------------------------


@dataclass
class MerchantBucket:
    merchant: str
    count: int
    total_abs: float            # absolute spend (positive)
    samples: list[str]          # up to 3 description samples
    akahu_categories: list[str] # observed akahu categories for this merchant


def merchant_buckets_from(
    categorised: list[dict[str, Any]],
) -> list[MerchantBucket]:
    """Group `category_source == 'default'` (truly uncategorised) txns by merchant.

    Sorted by total absolute spend descending so the most impactful
    merchants surface first.
    """
    grouped: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "total_abs": 0.0, "samples": [], "akahu_cats": set()}
    )
    for t in categorised:
        if t.get("category_source") != "default":
            continue
        key = (t.get("merchant") or t.get("description") or "<blank>").strip() or "<blank>"
        b = grouped[key]
        b["count"] += 1
        b["total_abs"] += abs(float(t.get("amount", 0.0)))
        if len(b["samples"]) < 3:
            desc = t.get("description") or ""
            if desc and desc not in b["samples"]:
                b["samples"].append(desc)
        ak = (t.get("akahu_category") or "").strip()
        if ak:
            b["akahu_cats"].add(ak)

    out = [
        MerchantBucket(
            merchant=name,
            count=b["count"],
            total_abs=round(b["total_abs"], 2),
            samples=b["samples"],
            akahu_categories=sorted(b["akahu_cats"]),
        )
        for name, b in grouped.items()
    ]
    out.sort(key=lambda m: (-m.total_abs, m.merchant.lower()))
    return out


def default_pattern_for(merchant: str) -> str:
    """Default regex pattern for a literal merchant name.

    `re.escape` is correct but ugly. We escape only what's regex-active
    and keep spaces as `\\s+` so 'PAK N SAVE' / 'PAK  N SAVE' both match.
    """
    parts = re.split(r"\s+", merchant.strip())
    return r"\s+".join(re.escape(p) for p in parts if p)


# ---------------------------------------------------------------------------
# Rule writing — preserves _comment entries and existing formatting
# ---------------------------------------------------------------------------


def append_rule_to_config(
    rule_dict: dict[str, Any],
    *,
    path: Path = CATEGORY_RULES_FILE,
) -> None:
    """Append a rule entry to category_rules.json. Pretty-printed, stable."""
    raw = json.loads(path.read_text()) if path.exists() else []
    if not isinstance(raw, list):
        raise RuntimeError(f"{path} must be a JSON array")
    raw.append(rule_dict)
    path.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Taxonomy menu (numbered display)
# ---------------------------------------------------------------------------


def numbered_top_categories(taxonomy: set[str]) -> list[str]:
    """Top-level category names, alphabetical, with 'Uncategorised' last."""
    tops = sorted({c.split(" > ", 1)[0] for c in taxonomy})
    if "Uncategorised" in tops:
        tops.remove("Uncategorised")
        tops.append("Uncategorised")
    return tops


def resolve_input_to_category(
    raw: str,
    taxonomy: set[str],
    top_index: list[str],
) -> str | None:
    """Map user input to a canonical category path or None if unrecognised.

    Accepted forms:
      "3"               → top_index[2]                 (e.g. "Groceries")
      "3 lunch"         → "Eating Out > Lunch"        (number-based + sub)
      "Eating Out"      → exact match against taxonomy
      "Eating Out > Lunch" → exact match against taxonomy
    """
    s = raw.strip()
    if not s:
        return None

    # Try direct match first
    if s in taxonomy:
        return s

    # Number-based forms: "3" or "3 lunch"
    parts = s.split(maxsplit=1)
    if parts[0].isdigit():
        idx = int(parts[0]) - 1
        if 0 <= idx < len(top_index):
            top = top_index[idx]
            if len(parts) == 1:
                return top if top in taxonomy else None
            sub = parts[1].strip()
            # Look for a child category starting with `sub` (case-insensitive)
            candidates = [
                c for c in taxonomy
                if c.startswith(top + " > ")
                and c.split(" > ", 1)[1].lower().startswith(sub.lower())
            ]
            if len(candidates) == 1:
                return candidates[0]
            if len(candidates) > 1:
                # Exact-equal child preferred
                exact = [c for c in candidates if c.split(" > ", 1)[1].lower() == sub.lower()]
                if exact:
                    return exact[0]
                return None

    # Fuzzy: case-insensitive exact match against any path
    for path in taxonomy:
        if path.lower() == s.lower():
            return path
    return None


# ---------------------------------------------------------------------------
# Interactive loop
# ---------------------------------------------------------------------------


def run_interactive(
    *,
    use_ai: bool = False,
    auto_apply_high_confidence: bool = False,
    input_fn: Callable[[str], str] = input,
    rules_path: Path = CATEGORY_RULES_FILE,
) -> int:
    """Walk through uncategorised merchants and add rules to category_rules.json.

    Returns the number of rules added. Re-runs `apply_rules` at the end
    so `data/derived/transactions_categorised.json` reflects new rules.

    `rules_path` is injectable for tests; defaults to the real config file.
    """
    categorised = load_categorised()
    if not categorised:
        warn("No categorised data. Run `finance sync && finance categorize` first.")
        return 0

    buckets = merchant_buckets_from(categorised)
    if not buckets:
        info("[green]Nothing to review — every transaction is categorised.[/green]")
        return 0

    taxonomy = load_taxonomy()
    top_index = numbered_top_categories(taxonomy)

    ai_suggester = _make_ai_suggester() if use_ai else None
    if use_ai and ai_suggester is None:
        warn("--ai requested but disabled (see logs). Continuing in manual mode.")

    rules_added = 0
    quit_requested = False

    info(f"\n[bold]{len(buckets)} uncategorised merchants[/bold] to review.\n")
    _print_taxonomy_menu(top_index)

    try:
        for i, b in enumerate(buckets, 1):
            if quit_requested:
                break

            _print_bucket_header(i, len(buckets), b)
            suggestion: dict[str, Any] | None = None
            if ai_suggester:
                try:
                    suggestion = ai_suggester(b)
                except Exception as exc:  # noqa: BLE001
                    warn(f"AI suggestion failed for {b.merchant!r}: {exc}")
                if suggestion:
                    _print_ai_suggestion(suggestion)
                    if (auto_apply_high_confidence
                            and suggestion.get("confidence") == "high"
                            and suggestion.get("category")
                            and suggestion["category"] in taxonomy):
                        rule = _build_rule_from_suggestion(b, suggestion)
                        if not rule.get("pattern"):
                            rule["pattern"] = default_pattern_for(b.merchant)
                        append_rule_to_config(rule, path=rules_path)
                        rules_added += 1
                        info(f"  [green]auto-applied:[/green] {rule}\n")
                        continue

            action = _prompt_for_action(input_fn, suggestion, taxonomy, top_index)
            if action is None:
                info("  skipped\n")
                continue
            if action == "QUIT":
                quit_requested = True
                break

            rule = action  # dict
            # Confirm/edit pattern
            default_pat = rule.get("pattern") or default_pattern_for(b.merchant)
            pat = input_fn(f"  Pattern [{default_pat}]: ").strip() or default_pat
            try:
                re.compile(pat, re.IGNORECASE)
            except re.error as exc:
                warn(f"  invalid regex: {exc} — skipping")
                continue
            rule["pattern"] = pat

            append_rule_to_config(rule, path=rules_path)
            rules_added += 1
            if rule.get("ignore"):
                info(f"  [yellow]ignored:[/yellow] /{pat}/\n")
            else:
                info(f"  [green]→ {rule['category']}[/green]  /{pat}/\n")
    except (EOFError, KeyboardInterrupt):
        info("\n[yellow]Review interrupted — saving progress.[/yellow]")

    # Re-apply all rules to data/derived/
    if rules_added:
        info(f"\n[bold]Added {rules_added} rule(s).[/bold] Re-categorising...")
        new_rules = load_rules()
        recategorised = apply_rules(
            [{k: v for k, v in t.items()
              if k not in ("final_category", "final_category_top", "category_source")}
             for t in categorised],
            new_rules,
        )
        save_categorised(recategorised)
        # Coverage report
        from .categorise import coverage_summary
        counts = coverage_summary(recategorised)
        total = len(recategorised)
        info(f"  rule={counts['rule']}  ignore={counts['ignore']}  "
             f"akahu_fallback={counts['akahu']}  uncategorised={counts['default']}  "
             f"({100*counts['default']/total:.1f}% remaining)")
    else:
        info("\nNo rules added.")

    return rules_added


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _print_taxonomy_menu(top_index: list[str]) -> None:
    console.print("[dim]Top-level categories (number to pick, e.g. '3' or '3 lunch'):[/dim]")
    cols = 3
    for row_start in range(0, len(top_index), cols):
        row = top_index[row_start:row_start + cols]
        console.print("  " + "  ".join(f"[cyan]{row_start + j + 1}.[/cyan] {name:<22}"
                                       for j, name in enumerate(row)))
    console.print()


def _print_bucket_header(i: int, n: int, b: MerchantBucket) -> None:
    console.print(f"[bold cyan]\\[{i}/{n}][/bold cyan] [bold]{b.merchant}[/bold]  "
                  f"({b.count} txns, ${b.total_abs:,.2f})")
    if b.akahu_categories:
        console.print(f"  akahu: {', '.join(b.akahu_categories)}")
    if b.samples:
        for s in b.samples:
            console.print(f"  • {s}")


def _print_ai_suggestion(s: dict[str, Any]) -> None:
    cat = s.get("category") or ("IGNORE" if s.get("ignore") else "?")
    conf = s.get("confidence", "?")
    reason = s.get("reasoning", "")
    console.print(f"  [magenta]AI ({conf})[/magenta]: {cat}")
    if reason:
        console.print(f"    [dim]{reason}[/dim]")


HELP_TEXT = (
    "  [Enter] to accept AI suggestion  |  number/text = category  |  "
    "i = ignore  |  s = skip  |  q = quit"
)


def _prompt_for_action(
    input_fn: Callable[[str], str],
    suggestion: dict[str, Any] | None,
    taxonomy: set[str],
    top_index: list[str],
) -> dict[str, Any] | str | None:
    """Return a partial rule dict, "QUIT", or None for skip."""
    while True:
        console.print(HELP_TEXT)
        raw = input_fn("  > ").strip()

        if raw == "":
            if suggestion and (suggestion.get("category") or suggestion.get("ignore")):
                return _build_rule_from_suggestion(_dummy_bucket(), suggestion)
            console.print("  (no suggestion to accept; pick a category or 's' to skip)")
            continue

        low = raw.lower()
        if low in ("q", "quit"):
            return "QUIT"
        if low in ("s", "skip"):
            return None
        if low in ("i", "ignore"):
            return {"ignore": True, "priority": 100}

        cat = resolve_input_to_category(raw, taxonomy, top_index)
        if cat is None:
            console.print(f"  [red]no match for {raw!r}[/red] — try a number, 'Eating Out > Lunch', or 's' to skip")
            continue
        return {"category": cat, "priority": 100}


def _build_rule_from_suggestion(
    _bucket: MerchantBucket | None,
    suggestion: dict[str, Any],
) -> dict[str, Any]:
    rule: dict[str, Any] = {"priority": 100}
    if suggestion.get("ignore"):
        rule["ignore"] = True
    elif suggestion.get("category"):
        rule["category"] = suggestion["category"]
    if pat := suggestion.get("pattern"):
        rule["pattern"] = pat
    return rule


def _dummy_bucket() -> MerchantBucket:
    return MerchantBucket(merchant="", count=0, total_abs=0.0, samples=[], akahu_categories=[])


def _make_ai_suggester():
    """Lazy import + construct an AI suggester. Returns None if disabled."""
    try:
        from .ai import suggest_for_bucket
    except Exception as exc:  # noqa: BLE001
        warn(f"AI module unavailable: {exc}")
        return None
    return suggest_for_bucket
