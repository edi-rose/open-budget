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
from .config import CATEGORY_RULES_FILE, TRANSFER_RULES_FILE
from .reporters import console, info, warn
from .store import load_categorised, save_categorised

# ---------------------------------------------------------------------------
# Data shaping (testable, no I/O)
# ---------------------------------------------------------------------------


@dataclass
class MerchantBucket:
    merchant: str
    count: int
    total_abs: float            # absolute value of all amounts
    net_amount: float           # signed net (positive = income-like)
    samples: list[str]          # up to 3 description samples
    akahu_categories: list[str] # observed akahu categories for this merchant

    @property
    def is_income_like(self) -> bool:
        """True when the net flow is positive (money coming in)."""
        return self.net_amount > 0


def _bucket_group_from(
    categorised: list[dict[str, Any]],
    *,
    source_filter: str,
) -> list[MerchantBucket]:
    """Internal helper: group transactions by merchant, filtered by category_source."""
    grouped: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "total_abs": 0.0, "net_amount": 0.0, "samples": [], "akahu_cats": set()}
    )
    for t in categorised:
        if t.get("category_source") != source_filter:
            continue
        # Skip transactions already classified as internal transfers (pair-matched
        # or rule-matched via transfer_rules.json).  apply_rules() may still set
        # category_source="default" on these because it only knows about category
        # rules, not transfer rules — mirroring the same guard in coverage_summary().
        if (
            t.get("transfer_role") == "internal"
            and t.get("transfer_confidence") in ("paired", "rule")
        ):
            continue
        key = (t.get("merchant") or t.get("description") or "<blank>").strip() or "<blank>"
        b = grouped[key]
        amt = float(t.get("amount", 0.0))
        b["count"] += 1
        b["total_abs"] += abs(amt)
        b["net_amount"] += amt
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
            net_amount=round(b["net_amount"], 2),
            samples=b["samples"],
            akahu_categories=sorted(b["akahu_cats"]),
        )
        for name, b in grouped.items()
    ]
    out.sort(key=lambda m: (-m.total_abs, m.merchant.lower()))
    return out


def merchant_buckets_from(
    categorised: list[dict[str, Any]],
) -> list[MerchantBucket]:
    """Group `category_source == 'default'` (truly uncategorised) txns by merchant.

    Sorted by total absolute spend descending so the most impactful
    merchants surface first.
    """
    return _bucket_group_from(categorised, source_filter="default")


def ignored_merchant_buckets_from(
    categorised: list[dict[str, Any]],
) -> list[MerchantBucket]:
    """Group `category_source == 'ignore'` txns by merchant.

    Used by ``--review-ignored`` to surface previously ignored merchants
    sorted by total absolute spend descending so the highest-value ones
    appear first.
    """
    return _bucket_group_from(categorised, source_filter="ignore")


def default_pattern_for(merchant: str) -> str:
    """Default regex pattern for a literal merchant name.

    `re.escape` is correct but ugly. We escape only what's regex-active
    and keep spaces as `\\s+` so 'PAK N SAVE' / 'PAK  N SAVE' both match.
    """
    parts = re.split(r"\s+", merchant.strip())
    return r"\s+".join(re.escape(p) for p in parts if p)


# ---------------------------------------------------------------------------
# Transfer kinds available in the review prompt
# ---------------------------------------------------------------------------

TRANSFER_KINDS: list[tuple[str, str]] = [
    # savings_in / savings_out are retired — bucket membership drives savings
    # classification. New transfers to savings/investment accounts use
    # other_internal; the savings module resolves which bucket they belong to.
    ("other_internal",     "Savings / investment transfer (bucket-classified automatically)"),
    ("fx_self",            "FX / foreign-currency (e.g. Wise NZD→EUR)"),
    ("investment_contrib", "Investment contribution (Sharesies, Whai Rawa…)"),
    ("investment_withdraw","Investment withdrawal back to bank"),
    ("debt_payment",       "Debt / loan payment"),
    ("spousal_settle",     "Spousal settlement (Edi ↔ Tyla)"),
    ("cc_purchase_clearing","Credit-card clearing payment"),
]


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


def remove_ignore_rules_for_merchant(
    merchant: str,
    *,
    path: Path = CATEGORY_RULES_FILE,
) -> int:
    """Remove ignore rules from category_rules.json whose pattern matches *merchant*.

    Called when the user reassigns a previously-ignored merchant in
    ``--review-ignored`` mode so the old ignore rule does not shadow the new
    category or transfer rule.  Returns the number of entries removed.
    """
    if not path.exists():
        return 0
    raw = json.loads(path.read_text())
    if not isinstance(raw, list):
        return 0
    kept = []
    removed = 0
    for entry in raw:
        if (
            isinstance(entry, dict)
            and entry.get("ignore")
            and "pattern" in entry
        ):
            try:
                if re.search(entry["pattern"], merchant, re.IGNORECASE):
                    removed += 1
                    continue
            except re.error:
                pass  # malformed pattern — keep it as-is
        kept.append(entry)
    if removed:
        path.write_text(json.dumps(kept, indent=2, ensure_ascii=False) + "\n")
    return removed


def append_transfer_rule_to_config(
    rule_dict: dict[str, Any],
    *,
    path: Path = TRANSFER_RULES_FILE,
) -> None:
    """Append a rule entry to transfer_rules.json. Pretty-printed, stable."""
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
    transfer_rules_path: Path = TRANSFER_RULES_FILE,
    review_ignored: bool = False,
) -> int:
    """Walk through uncategorised (or previously ignored) merchants and add rules.

    When *review_ignored* is ``False`` (default) the session surfaces merchants
    whose ``category_source == 'default'`` and appends rules to
    ``config/category_rules.json`` or ``config/transfer_rules.json``.

    When *review_ignored* is ``True`` the session surfaces merchants whose
    ``category_source == 'ignore'``.  Choosing a category or transfer removes
    the existing ignore rule and writes the new rule in its place.  Pressing
    ``k`` / ``i`` or skipping leaves the merchant ignored.

    Returns the total number of rules added (or replaced) across both files.
    Re-runs ``apply_rules`` inline for category-rule changes. Transfer rules
    require a full pipeline re-run — the user is prompted to run
    ``finance categorize``.

    ``rules_path`` and ``transfer_rules_path`` are injectable for tests.
    """
    categorised = load_categorised()
    if not categorised:
        warn("No categorised data. Run `finance sync && finance categorize` first.")
        return 0

    if review_ignored:
        buckets = ignored_merchant_buckets_from(categorised)
        if not buckets:
            info("[green]No previously ignored merchants to review.[/green]")
            return 0
        info(f"\n[bold]{len(buckets)} previously ignored merchant(s)[/bold] to review.\n")
    else:
        buckets = merchant_buckets_from(categorised)
        if not buckets:
            info("[green]Nothing to review — every transaction is categorised.[/green]")
            return 0
        info(f"\n[bold]{len(buckets)} uncategorised merchants[/bold] to review.\n")

    taxonomy = load_taxonomy()
    top_index = numbered_top_categories(taxonomy)

    ai_suggester = _make_ai_suggester() if use_ai else None
    if use_ai and ai_suggester is None:
        warn("--ai requested but disabled (see logs). Continuing in manual mode.")

    category_rules_added = 0
    transfer_rules_added = 0
    quit_requested = False

    _print_taxonomy_menu(top_index)

    try:
        for i, b in enumerate(buckets, 1):
            if quit_requested:
                break

            _print_bucket_header(i, len(buckets), b, ignored=review_ignored)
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
                        if review_ignored:
                            remove_ignore_rules_for_merchant(b.merchant, path=rules_path)
                        append_rule_to_config(rule, path=rules_path)
                        category_rules_added += 1
                        info(f"  [green]auto-applied:[/green] {rule}\n")
                        continue

            action = _prompt_for_action(
                input_fn, suggestion, taxonomy, top_index,
                review_ignored=review_ignored,
            )
            if action is None:
                info("  kept ignored\n" if review_ignored else "  skipped\n")
                continue
            if action == "QUIT":
                quit_requested = True
                break

            rule = action  # dict

            # Confirm/edit pattern (shared for both category and transfer rules)
            default_pat = rule.get("pattern") or default_pattern_for(b.merchant)
            pat = input_fn(f"  Pattern [{default_pat}]: ").strip() or default_pat
            try:
                re.compile(pat, re.IGNORECASE)
            except re.error as exc:
                warn(f"  invalid regex: {exc} — skipping")
                continue
            rule["pattern"] = pat

            # In review-ignored mode, remove the old ignore rule before writing
            # the replacement so it doesn't shadow the new rule.
            if review_ignored:
                n_removed = remove_ignore_rules_for_merchant(b.merchant, path=rules_path)
                if n_removed == 0:
                    warn(f"  no ignore rule found for {b.merchant!r} — writing new rule anyway")

            if rule.get("_is_transfer"):
                # Write to transfer_rules.json
                transfer_rule = {
                    "pattern": pat,
                    "transfer_kind": rule["transfer_kind"],
                    "priority": 100,
                }
                if rule.get("counter_account"):
                    transfer_rule["counter_account"] = rule["counter_account"]
                append_transfer_rule_to_config(transfer_rule, path=transfer_rules_path)
                transfer_rules_added += 1
                info(f"  [blue]→ transfer ({transfer_rule['transfer_kind']})[/blue]  /{pat}/\n")
            else:
                # Write to category_rules.json
                append_rule_to_config(rule, path=rules_path)
                category_rules_added += 1
                if rule.get("ignore"):
                    info(f"  [yellow]ignored:[/yellow] /{pat}/\n")
                else:
                    info(f"  [green]→ {rule['category']}[/green]  /{pat}/\n")

    except (EOFError, KeyboardInterrupt):
        info("\n[yellow]Review interrupted — saving progress.[/yellow]")

    rules_added = category_rules_added + transfer_rules_added

    # Re-apply category rules inline
    if category_rules_added:
        info(f"\n[bold]Added {category_rules_added} category rule(s).[/bold] Re-categorising...")
        new_rules = load_rules()
        recategorised = apply_rules(
            [{k: v for k, v in t.items()
              if k not in ("final_category", "final_category_top", "category_source")}
             for t in categorised],
            new_rules,
        )
        save_categorised(recategorised)
        from .categorise import coverage_summary
        counts = coverage_summary(recategorised)
        total = len(recategorised)
        info(f"  rule={counts['rule']}  ignore={counts['ignore']}  "
             f"akahu_fallback={counts['akahu']}  uncategorised={counts['default']}  "
             f"({100*counts['default']/total:.1f}% remaining)")

    # Transfer rules need the full pipeline to take effect
    if transfer_rules_added:
        info(
            f"\n[bold]Added {transfer_rules_added} transfer rule(s).[/bold] "
            "Run [cyan]finance categorize[/cyan] to apply them."
        )

    if not rules_added:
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


def _print_bucket_header(i: int, n: int, b: MerchantBucket, *, ignored: bool = False) -> None:
    sign = "+" if b.net_amount >= 0 else "-"
    amount_str = f"{sign}${abs(b.net_amount):,.2f}"
    if ignored:
        badge = "  [bold yellow][IGNORED ◉][/bold yellow]"
    elif b.is_income_like:
        badge = "  [bold green][INCOME ↑][/bold green]"
    else:
        badge = ""
    console.print(f"[bold cyan]\\[{i}/{n}][/bold cyan] [bold]{b.merchant}[/bold]  "
                  f"({b.count} txns, {amount_str}){badge}")
    if ignored:
        console.print("  [yellow]↺ Previously ignored — reassign or press k to keep ignoring[/yellow]")
    elif b.is_income_like:
        console.print("  [green]↑ Net positive — suggest: Income > Salary / Reimbursement / Other[/green]")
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
    "t = transfer  |  i = ignore  |  s = skip  |  q = quit"
)

HELP_TEXT_IGNORED = (
    "  number/text = reassign category  |  t = transfer  |  "
    "i / k = keep ignoring  |  s = skip  |  q = quit"
)


def _prompt_for_transfer_kind(input_fn: Callable[[str], str]) -> dict[str, Any] | None:
    """Prompt the user to pick a transfer_kind and optional counter_account.

    Returns a partial rule dict with `_is_transfer: True`, or None to cancel.
    """
    console.print("  [dim]Transfer kinds:[/dim]")
    for j, (kind, label) in enumerate(TRANSFER_KINDS, 1):
        console.print(f"    [cyan]{j}.[/cyan] {label}  [dim]({kind})[/dim]")
    raw = input_fn("  Transfer kind (number or name, or Enter to cancel): ").strip()
    if not raw:
        return None

    # Resolve number or name
    transfer_kind: str | None = None
    if raw.isdigit():
        idx = int(raw) - 1
        if 0 <= idx < len(TRANSFER_KINDS):
            transfer_kind = TRANSFER_KINDS[idx][0]
    if transfer_kind is None:
        # Try name match
        for kind, _ in TRANSFER_KINDS:
            if kind.lower() == raw.lower():
                transfer_kind = kind
                break
    if transfer_kind is None:
        console.print(f"  [red]unrecognised transfer kind {raw!r}[/red] — cancelling")
        return None

    counter = input_fn("  Counter account name (Enter to skip): ").strip()
    return {
        "_is_transfer": True,
        "transfer_kind": transfer_kind,
        "counter_account": counter or None,
        "priority": 100,
    }


def _prompt_for_action(
    input_fn: Callable[[str], str],
    suggestion: dict[str, Any] | None,
    taxonomy: set[str],
    top_index: list[str],
    *,
    review_ignored: bool = False,
) -> dict[str, Any] | str | None:
    """Return a partial rule dict, "QUIT", or None for skip/keep-ignoring.

    Rule dicts with `_is_transfer: True` should be written to transfer_rules.json;
    all others go to category_rules.json.

    When *review_ignored* is True the semantics of ``i`` / ``k`` / empty-Enter
    change to "keep ignoring" (returns None) rather than writing a new ignore
    rule, and the help text is adjusted accordingly.
    """
    help_text = HELP_TEXT_IGNORED if review_ignored else HELP_TEXT
    while True:
        console.print(help_text)
        raw = input_fn("  > ").strip()

        if raw == "":
            if not review_ignored and suggestion and (suggestion.get("category") or suggestion.get("ignore")):
                return _build_rule_from_suggestion(_dummy_bucket(), suggestion)
            if review_ignored:
                return None  # keep ignoring
            console.print("  (no suggestion to accept; pick a category or 's' to skip)")
            continue

        low = raw.lower()
        if low in ("q", "quit"):
            return "QUIT"
        if low in ("s", "skip"):
            return None
        if low in ("i", "ignore"):
            if review_ignored:
                return None  # keep ignoring — don't write a new rule
            return {"ignore": True, "priority": 100}
        if low in ("k", "keep") and review_ignored:
            return None  # keep ignoring
        if low in ("t", "transfer"):
            result = _prompt_for_transfer_kind(input_fn)
            if result is None:
                continue  # cancelled — loop back
            return result

        cat = resolve_input_to_category(raw, taxonomy, top_index)
        if cat is None:
            console.print(f"  [red]no match for {raw!r}[/red] — try a number, 'Eating Out > Lunch', 't' for transfer, or 's' to skip")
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
    return MerchantBucket(merchant="", count=0, total_abs=0.0, net_amount=0.0, samples=[], akahu_categories=[])


def _make_ai_suggester():
    """Lazy import + construct an AI suggester. Returns None if disabled."""
    try:
        from .ai import suggest_for_bucket
    except Exception as exc:  # noqa: BLE001
        warn(f"AI module unavailable: {exc}")
        return None
    return suggest_for_bucket
