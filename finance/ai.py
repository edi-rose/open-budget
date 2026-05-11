"""Anthropic API integration for category suggestions.

Uses Claude Haiku via direct HTTP (no `anthropic` SDK dependency to keep
the install tiny). Set ANTHROPIC_API_KEY in `.env` to enable.

Cost is roughly $0.00025 per merchant suggestion at Haiku 4.5 pricing —
a full review of 100 merchants is ~$0.025.

The suggester returns a dict matching what `review.py` expects:

    {
        "category":   "Eating Out > Lunch",   # canonical taxonomy path
        "ignore":     false,                  # true → suggest the ignore flag
        "pattern":    "pickle.*pie",          # regex hint, optional
        "confidence": "high" | "medium" | "low",
        "reasoning":  "one-sentence justification"
    }

If parsing fails, returns a stub with confidence="low" so the UI still
renders something useful.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import requests

from .categorise import load_taxonomy

logger = logging.getLogger(__name__)

ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-4-5")
DEFAULT_TIMEOUT = 30.0

SYSTEM_PROMPT = """\
You categorise New Zealand bank transactions for a personal finance tool.

Given a merchant name and sample transaction descriptions, you reply with a single JSON object choosing the best category from the user's taxonomy. You may also recommend the `ignore` flag for non-spending transactions (internal transfers, investing platforms like Sharesies/Hatch, KiwiSaver providers).

Conventions:
- Always match a category exactly from the taxonomy when one fits.
- For NZ-specific merchants, use local knowledge (e.g. PAK'nSAVE → Groceries, Snapper → Transport > Public transport, Feijoa Kiwi Lim → Sharesies → ignore).
- For ambiguous merchants prefer "medium" or "low" confidence.
- Return ONLY a JSON object, no prose."""


def _api_key() -> str | None:
    return os.environ.get("ANTHROPIC_API_KEY") or None


def is_enabled() -> bool:
    return bool(_api_key())


def suggest_for_bucket(bucket) -> dict[str, Any]:
    """Suggest a category for a `review.MerchantBucket` instance.

    Raises RuntimeError if ANTHROPIC_API_KEY is missing.
    """
    api_key = _api_key()
    if not api_key:
        raise RuntimeError(
            "ANTHROPIC_API_KEY is not set. Add it to .env to use --ai mode."
        )

    taxonomy = sorted(load_taxonomy())
    user_msg = _build_user_message(bucket, taxonomy)

    payload = {
        "model": DEFAULT_MODEL,
        "max_tokens": 256,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": user_msg}],
    }

    headers = {
        "x-api-key": api_key,
        "anthropic-version": ANTHROPIC_VERSION,
        "content-type": "application/json",
    }

    response = requests.post(
        ANTHROPIC_API_URL, headers=headers, json=payload, timeout=DEFAULT_TIMEOUT,
    )
    if not response.ok:
        raise RuntimeError(
            f"Anthropic API returned {response.status_code}: {response.text[:200]}"
        )

    data = response.json()
    text_blocks = [b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"]
    raw_text = "\n".join(text_blocks).strip()

    return _parse_suggestion(raw_text, taxonomy)


def _build_user_message(bucket, taxonomy: list[str]) -> str:
    samples = "\n".join(f"  - {s}" for s in bucket.samples) or "  (none)"
    akahu = (
        "Akahu auto-category hints: " + ", ".join(bucket.akahu_categories)
        if bucket.akahu_categories
        else "Akahu auto-category hints: (none)"
    )
    taxo = "\n".join(f"  - {p}" for p in taxonomy)

    return f"""\
Merchant: {bucket.merchant}
Transactions: {bucket.count}, total spend ${bucket.total_abs:,.2f}
Sample descriptions:
{samples}
{akahu}

Taxonomy paths (pick exactly one of these, or set ignore=true):
{taxo}

Reply with JSON of shape:
{{
  "category": "<one of the taxonomy paths above, or empty if ignore>",
  "ignore":   true | false,
  "pattern":  "<optional regex hint, otherwise omit>",
  "confidence": "high" | "medium" | "low",
  "reasoning": "<one sentence>"
}}"""


def _parse_suggestion(raw_text: str, taxonomy: list[str]) -> dict[str, Any]:
    """Extract the JSON blob from the model's reply, validate keys."""
    text = raw_text.strip()
    # Strip optional ```json fences
    if text.startswith("```"):
        text = text.split("```", 2)[1]
        if text.startswith("json"):
            text = text[len("json"):]
        text = text.strip()
    # Salvage if there's leading/trailing prose
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1:
        text = text[start:end + 1]

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        logger.warning("Could not parse AI reply as JSON: %s\nraw: %s", exc, raw_text[:300])
        return {
            "category": "",
            "ignore": False,
            "pattern": "",
            "confidence": "low",
            "reasoning": f"AI reply was not valid JSON: {raw_text[:120]}",
        }

    cat = (parsed.get("category") or "").strip()
    ignore = bool(parsed.get("ignore", False))
    if cat and cat not in set(taxonomy):
        logger.info("AI suggested unknown category %r — flagging confidence=low", cat)
        parsed["confidence"] = "low"
        parsed["reasoning"] = f"(AI proposed unknown category {cat!r}) " + parsed.get("reasoning", "")
        cat = ""

    return {
        "category": cat,
        "ignore": ignore,
        "pattern": (parsed.get("pattern") or "").strip(),
        "confidence": parsed.get("confidence", "medium"),
        "reasoning": parsed.get("reasoning", ""),
    }
