"""Small HTTP client shared by the API connectors: retries, clear errors, request count.

- HTTP 429 and 5xx are retried: wait for the retry-after header if present, else 5, 15, 45 seconds.
- A wait longer than two minutes means a daily limit, so it stops at once with a clear message.
- Error messages show the method, host and path only. Tokens travel in headers and are never shown.
"""

from __future__ import annotations

import time
from typing import Any, Callable
from urllib.parse import urlsplit

import requests

BACKOFF_SECONDS: tuple[float, ...] = (5.0, 15.0, 45.0)
MAX_WAIT_SECONDS = 120.0
TIMEOUT_SECONDS = 30.0
MAX_ERROR_CHARS = 200


class ApiError(RuntimeError):
    """The API refused the request or sent something unusable."""


class ApiRateLimitError(ApiError):
    """The API's rate limit was reached and waiting did not help."""


def safe_url(url: str) -> str:
    """Host and path only: query strings can hold tokens or personal data."""
    parts = urlsplit(url)
    return f"{parts.netloc}{parts.path}"


def retry_after(headers: Any) -> float | None:
    """Seconds from a numeric retry-after header, or None."""
    try:
        return max(0.0, float(headers.get("retry-after")))
    except (TypeError, ValueError):
        return None


def status_429(status: int, body: Any) -> bool:
    """Default rate-limit test: HTTP 429."""
    return status == 429


class ApiClient:
    """Sends JSON requests, retries temporary failures and counts every request."""

    def __init__(self, session: Any | None = None, sleep: Callable[[float], None] = time.sleep,
                 backoff: tuple[float, ...] = BACKOFF_SECONDS) -> None:
        self.session = session or requests.Session()
        self.sleep = sleep
        self.backoff = backoff
        self.requests_sent = 0
        self.retries = 0

    def request_json(self, method: str, url: str, *, is_rate_limited: Callable[[int, Any], bool] = status_429,
                     **kwargs: Any) -> dict[str, Any]:
        """Send one request and return the JSON object. Raises ApiError if it cannot be completed."""
        where = f"{method} {safe_url(url)}"
        for attempt in range(len(self.backoff) + 1):
            self.requests_sent += 1
            try:
                response = self.session.request(method, url, timeout=TIMEOUT_SECONDS, **kwargs)
            except requests.RequestException as exc:
                # "from None": the original error text can contain the full URL.
                raise ApiError(f"{where} failed: {type(exc).__name__}") from None
            body = _json_or_none(response)
            limited = is_rate_limited(response.status_code, body)
            if not limited and response.status_code < 500:
                return _checked_body(where, response.status_code, body)
            wait = retry_after(response.headers)
            wait = self.backoff[min(attempt, len(self.backoff) - 1)] if wait is None else wait
            if attempt == len(self.backoff) or wait > MAX_WAIT_SECONDS:
                if limited:
                    raise ApiRateLimitError(f"{where}: rate limit reached. Try again later.")
                raise ApiError(f"{where}: server error HTTP {response.status_code} after {attempt} retries.")
            self.retries += 1
            self.sleep(wait)
        raise AssertionError("unreachable")


def _json_or_none(response: Any) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _checked_body(where: str, status: int, body: Any) -> dict[str, Any]:
    """Return a successful JSON object, or raise with the API's own message."""
    if status >= 400:
        error = body.get("error", body) if isinstance(body, dict) else None
        message = error.get("message", "") if isinstance(error, dict) else error or ""
        raise ApiError(f"{where}: HTTP {status}. {str(message)[:MAX_ERROR_CHARS]}".strip())
    if not isinstance(body, dict):
        raise ApiError(f"{where}: expected a JSON object.")
    return body


def check_new_cursor(cursor: str, seen: set[str], where: str) -> None:
    """Stop if an API repeats a page cursor, which would otherwise loop forever."""
    if cursor in seen:
        raise ApiError(f"{where}: the API repeated a page cursor, so paging was stopped.")
    seen.add(cursor)
