"""Akahu REST client.

Thin wrapper over api.akahu.io/v1. Returns parsed dicts; transformation
into our internal shape happens in `transform.py`.

API reference: https://developers.akahu.nz/reference
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from typing import Any

import requests

from .config import Config, UserConfig

logger = logging.getLogger(__name__)


class AkahuError(RuntimeError):
    """Raised when the Akahu API returns an error response."""


class AkahuClient:
    """Synchronous client for personal-app use (low frequency, single user)."""

    def __init__(self, config: Config | UserConfig, *, timeout: float = 30.0) -> None:
        self._config = config
        self._timeout = timeout
        self._session = requests.Session()
        self._session.headers.update(config.akahu_headers)

    # --- Public API ---------------------------------------------------------

    def get_me(self) -> dict[str, Any]:
        return self._get("/me")["item"]

    def get_accounts(self) -> list[dict[str, Any]]:
        return self._get("/accounts")["items"]

    def get_transactions(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        account_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch settled transactions, paginating through all results.

        Args:
            start: Optional ISO 8601 datetime string. Exclusive.
            end:   Optional ISO 8601 datetime string. Inclusive.
            account_id: If provided, only fetch for a single account.
        """
        path = (
            f"/accounts/{account_id}/transactions"
            if account_id
            else "/transactions"
        )
        params: dict[str, str] = {}
        if start:
            params["start"] = start
        if end:
            params["end"] = end

        return list(self._paginate(path, params))

    # --- Internal -----------------------------------------------------------

    def _get(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        url = f"{self._config.akahu_base_url}{path}"
        last_exc: Exception | None = None

        for attempt in range(3):
            try:
                response = self._session.get(url, params=params, timeout=self._timeout)
            except requests.RequestException as exc:
                last_exc = exc
                logger.warning("GET %s failed (attempt %d/3): %s", path, attempt + 1, exc)
                time.sleep(2**attempt)
                continue

            # Respect Retry-After on 429 (rate-limit) and treat as retryable.
            if response.status_code == 429:
                retry_after = float(response.headers.get("Retry-After", 2**attempt))
                logger.warning(
                    "GET %s rate-limited (attempt %d/3); sleeping %.1fs",
                    path, attempt + 1, retry_after,
                )
                time.sleep(retry_after)
                continue

            # Retry 5xx; never retry 4xx (caller's fault).
            if 500 <= response.status_code < 600:
                logger.warning(
                    "GET %s returned %d (attempt %d/3)",
                    path, response.status_code, attempt + 1,
                )
                time.sleep(2**attempt)
                continue

            if not response.ok:
                raise AkahuError(
                    f"GET {path} returned {response.status_code}: {response.text}"
                )

            payload = response.json()
            if not payload.get("success", False):
                raise AkahuError(f"GET {path} returned success=false: {payload}")
            return payload

        raise AkahuError(f"GET {path} failed after 3 attempts: {last_exc}")

    _MAX_PAGES = 500

    def _paginate(
        self, path: str, params: dict[str, str]
    ) -> Iterator[dict[str, Any]]:
        query: dict[str, str] = dict(params)
        page_count = 0

        while True:
            payload = self._get(path, query)
            items = payload.get("items", [])
            page_count += 1
            logger.debug("Fetched page %d for %s (%d items)", page_count, path, len(items))
            yield from items

            cursor = payload.get("cursor", {})
            next_cursor = cursor.get("next") if cursor else None
            if not next_cursor:
                break

            if page_count >= self._MAX_PAGES:
                raise AkahuError(
                    f"_paginate: exceeded {self._MAX_PAGES}-page safety cap for {path}. "
                    "This likely indicates a bug or unexpectedly large dataset."
                )

            query["cursor"] = next_cursor

        logger.info("Paginated %s: %d pages", path, page_count)
