"""Unit tests for finance.ai — generate_commentary() and helpers.

All tests are offline (no real Anthropic API calls).  The HTTP layer is
patched via ``unittest.mock`` so the suite stays fast and free.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from finance.ai import (
    COMMENTARY_SYSTEM_PROMPT,
    generate_commentary,
    is_enabled,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_api_response(text: str, status_code: int = 200) -> MagicMock:
    """Build a mock requests.Response that returns ``text`` as a Haiku reply."""
    mock_resp = MagicMock()
    mock_resp.ok = status_code < 400
    mock_resp.status_code = status_code
    mock_resp.json.return_value = {
        "content": [{"type": "text", "text": text}],
        "model": "claude-haiku-4-5",
    }
    mock_resp.text = json.dumps(mock_resp.json())
    return mock_resp


# ---------------------------------------------------------------------------
# is_enabled()
# ---------------------------------------------------------------------------

def test_is_enabled_false_without_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert is_enabled() is False


def test_is_enabled_true_with_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-key")
    assert is_enabled() is True


# ---------------------------------------------------------------------------
# generate_commentary() — happy path
# ---------------------------------------------------------------------------

def test_generate_commentary_returns_text(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-key")
    mock_resp = _make_api_response("Looks like you're on track this cycle.")

    with patch("finance.ai.requests.post", return_value=mock_resp) as mock_post:
        result = generate_commentary(
            context_text="Spend: $1,200 | Income: $3,500",
            command_hint="finance spend cycle 2026-04",
            custom_message="",
        )

    assert result == "Looks like you're on track this cycle."
    mock_post.assert_called_once()


def test_generate_commentary_includes_custom_message_in_payload(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-key")
    mock_resp = _make_api_response("Your savings look healthy.")

    with patch("finance.ai.requests.post", return_value=mock_resp) as mock_post:
        generate_commentary(
            context_text="Net worth: $50,000",
            command_hint="finance net-worth",
            custom_message="how is my savings performing?",
        )

    call_kwargs = mock_post.call_args
    payload = call_kwargs[1]["json"] if "json" in call_kwargs[1] else call_kwargs[0][1]
    user_content = payload["messages"][0]["content"]
    assert "how is my savings performing?" in user_content
    assert "finance net-worth" in user_content


def test_generate_commentary_uses_commentary_system_prompt(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-key")
    mock_resp = _make_api_response("Good job.")

    with patch("finance.ai.requests.post", return_value=mock_resp) as mock_post:
        generate_commentary("some output")

    payload = mock_post.call_args[1]["json"]
    assert payload["system"] == COMMENTARY_SYSTEM_PROMPT


def test_generate_commentary_omits_command_hint_when_empty(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-key")
    mock_resp = _make_api_response("OK.")

    with patch("finance.ai.requests.post", return_value=mock_resp) as mock_post:
        generate_commentary("output text")

    payload = mock_post.call_args[1]["json"]
    user_content = payload["messages"][0]["content"]
    assert "Command:" not in user_content
    assert "output text" in user_content


def test_generate_commentary_strips_whitespace(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-key")
    mock_resp = _make_api_response("  Commentary with whitespace.  ")

    with patch("finance.ai.requests.post", return_value=mock_resp):
        result = generate_commentary("x")

    assert result == "Commentary with whitespace."


# ---------------------------------------------------------------------------
# generate_commentary() — error handling
# ---------------------------------------------------------------------------

def test_generate_commentary_raises_without_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        generate_commentary("some output")


def test_generate_commentary_raises_on_api_error(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-key")
    mock_resp = _make_api_response("", status_code=500)
    mock_resp.text = "Internal Server Error"

    with patch("finance.ai.requests.post", return_value=mock_resp):
        with pytest.raises(RuntimeError, match="500"):
            generate_commentary("some output")


def test_generate_commentary_handles_multi_block_response(monkeypatch):
    """Multiple text blocks in the response should be joined."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-key")
    mock_resp = MagicMock()
    mock_resp.ok = True
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "content": [
            {"type": "text", "text": "First sentence."},
            {"type": "text", "text": "Second sentence."},
        ],
    }

    with patch("finance.ai.requests.post", return_value=mock_resp):
        result = generate_commentary("output")

    assert result == "First sentence.\nSecond sentence."
