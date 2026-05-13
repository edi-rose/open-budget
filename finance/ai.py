"""Anthropic API integration — category suggestions and AI commentary.

Uses Claude Haiku via direct HTTP (no `anthropic` SDK dependency to keep
the install tiny). Set ANTHROPIC_API_KEY in `.env` to enable.

Two public entry points
-----------------------
suggest_for_bucket(bucket)
    Suggest a category for a MerchantBucket during ``finance review --ai``.
    Cost: ~$0.00025 per merchant.

generate_commentary(context_text, command_hint, custom_message)
    Generate a plain-English narrative on any CLI output (used by the
    global ``--ai`` flag on analysis commands).
    Cost: ~$0.001 per call.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import requests
from pathlib import Path

from .categorise import load_taxonomy

logger = logging.getLogger(__name__)

ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-4-5")
DEFAULT_TIMEOUT = 30.0

CATEGORISE_SYSTEM_PROMPT = """\
You categorise New Zealand bank transactions for a personal finance tool.

Given a merchant name and sample transaction descriptions, you reply with a single JSON object choosing the best category from the user's taxonomy. You may also recommend the `ignore` flag for non-spending transactions (internal transfers, investing platforms like Sharesies/Hatch, KiwiSaver providers).

Conventions:
- Always match a category exactly from the taxonomy when one fits.
- For NZ-specific merchants, use local knowledge (e.g. PAK'nSAVE → Groceries, Snapper → Transport > Public transport, Feijoa Kiwi Lim → Sharesies → ignore).
- For ambiguous merchants prefer "medium" or "low" confidence.
- Return ONLY a JSON object, no prose."""

COMMENTARY_SYSTEM_PROMPT = """\
You are a personal finance assistant for a New Zealand user. You receive the \
plain-text output of a personal finance CLI tool and provide a brief, helpful \
commentary on what the data shows.

Guidelines:
- Be concise: 3–5 sentences is ideal, never more than 8.
- Focus on the most actionable or notable insight first.
- Use NZD amounts as shown ($ prefix). Spell out "dollars" only when clarity demands it.
- If a custom question is provided, answer it directly first, then add any other key observations.
- Call out anything unusual, over-budget, or worth attention — but don't manufacture concern where there is none.
- Tone: friendly and direct, like a financially savvy friend glancing at the numbers.
- Do NOT repeat the raw data back verbatim; synthesise and interpret it."""


def _api_key() -> str | None:
    return os.environ.get("ANTHROPIC_API_KEY") or None


def is_enabled() -> bool:
    return bool(_api_key())


def _load_user_profile() -> str:
    """Load User_Profile.md from the project root if it exists."""
    profile_path = Path(__file__).parent.parent / "User_Profile.md"
    if profile_path.exists():
        try:
            return profile_path.read_text(encoding="utf-8").strip()
        except Exception as exc:
            logger.warning("Could not read User_Profile.md: %s", exc)
    return ""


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
    profile = _load_user_profile()
    user_msg = _build_user_message(bucket, taxonomy, profile)

    payload = {
        "model": DEFAULT_MODEL,
        "max_tokens": 256,
        "system": CATEGORISE_SYSTEM_PROMPT,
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


def _build_user_message(bucket, taxonomy: list[str], profile: str = "") -> str:
    samples = "\n".join(f"  - {s}" for s in bucket.samples) or "  (none)"
    akahu = (
        "Akahu auto-category hints: " + ", ".join(bucket.akahu_categories)
        if bucket.akahu_categories
        else "Akahu auto-category hints: (none)"
    )
    taxo = "\n".join(f"  - {p}" for p in taxonomy)

    profile_section = f"\nUser Profile Context:\n{profile}\n" if profile else ""

    return f"""\
{profile_section}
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


# ---------------------------------------------------------------------------
# AI commentary (used by --ai flag on analysis commands)
# ---------------------------------------------------------------------------


def generate_commentary(
    context_text: str,
    command_hint: str = "",
    custom_message: str = "",
) -> str:
    """Return a plain-English AI commentary on CLI output.

    Parameters
    ----------
    context_text:
        The plain-text output of a CLI command (from ``console.export_text()``).
    command_hint:
        A short label such as ``"finance spend cycle 2026-04"`` that tells the
        model which command produced the output.
    custom_message:
        Optional question or focus supplied via ``-m / --message``.

    Returns the commentary string.
    Raises ``RuntimeError`` if ANTHROPIC_API_KEY is missing or the API errors.
    """
    api_key = _api_key()
    if not api_key:
        raise RuntimeError(
            "ANTHROPIC_API_KEY is not set. Add it to .env to use --ai mode."
        )

    parts: list[str] = []
    if command_hint:
        parts.append(f"Command: {command_hint}")

    profile = _load_user_profile()
    if profile:
        parts.append(f"User Profile Context:\n{profile}")

    parts.append(f"Output:\n{context_text.strip()}")
    if custom_message:
        parts.append(f"\nQuestion / focus: {custom_message.strip()}")
    user_msg = "\n".join(parts)

    payload = {
        "model": DEFAULT_MODEL,
        "max_tokens": 512,
        "system": COMMENTARY_SYSTEM_PROMPT,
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
    text_blocks = [
        b.get("text", "")
        for b in data.get("content", [])
        if b.get("type") == "text"
    ]
    return "\n".join(text_blocks).strip()
