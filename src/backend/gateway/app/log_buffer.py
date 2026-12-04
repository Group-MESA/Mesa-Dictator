"""In-memory async ring buffer for Gateway audit events pulled by logger.

Uses only the Python standard library and structural pattern matching (`match ... case`)
to recursively sanitize sensitive fields before storing events.
"""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timezone
from typing import Any

SENSITIVE_KEYS = frozenset(
    {
        "password",
        "token",
        "access_token",
        "refresh_token",
        "authorization",
        "secret",
        "dek",
        "kek",
        "wrapped_dek",
        "pepper",
        "internal_token",
        "x-internal-service-token",
    }
)

REDACTED_VALUE = "***"


def _is_sensitive_key(key: str) -> bool:
    normalized = key.strip().lower()
    if normalized in SENSITIVE_KEYS:
        return True
    return any(sensitive in normalized for sensitive in SENSITIVE_KEYS)


def sanitize_log_data(value: Any) -> Any:
    """Recursively mask sensitive keys and Bearer tokens using Python 3.12 match/case."""
    match value:
        case dict() as mapping:
            sanitized: dict[str, Any] = {}
            for raw_key, raw_val in mapping.items():
                key_str = str(raw_key)
                if _is_sensitive_key(key_str):
                    sanitized[key_str] = REDACTED_VALUE
                else:
                    sanitized[key_str] = sanitize_log_data(raw_val)
            return sanitized
        case list() | tuple() as seq:
            return [sanitize_log_data(item) for item in seq]
        case str() as text:
            if text.lstrip().lower().startswith("bearer "):
                return REDACTED_VALUE
            return text
        case _:
            return value


class AuditLogBuffer:
    """Bounded async-safe ring buffer exposed on GET /internal/logs for logger pull."""

    def __init__(self, *, maxlen: int = 1000, service_name: str = "gateway") -> None:
        if maxlen <= 0:
            raise ValueError("maxlen must be greater than 0.")
        self.service_name = service_name
        self._buffer: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._lock = asyncio.Lock()
        self._seq: int = 0

    def record_sync(
        self,
        event_type: str,
        *,
        level: str = "INFO",
        user_id: str | None = None,
        request_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Synchronously sanitize and append an audit event to the ring buffer."""
        self._seq += 1
        sanitized_details = sanitize_log_data(details) if details is not None else {}
        safe_details = (
            sanitized_details
            if isinstance(sanitized_details, dict)
            else {"value": sanitized_details}
        )
        safe_user_id = sanitize_log_data(user_id) if user_id is not None else None
        safe_request_id = sanitize_log_data(request_id) if request_id is not None else None

        # [PLACEHOLDER:LOGGER_EVENTS_CONTRACT]
        # Schema evento strutturato allineato a docs/api-contracts.md e docs/openapi/logger.yaml.
        # Verificare con Mario (`logger:8005`) i nomi esatti dei campi (`details` vs `metadata`)
        # durante l'integrazione del poller su MongoDB.
        event: dict[str, Any] = {
            "event_id": self._seq,
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "service": self.service_name,
            "level": level.upper(),
            "event_type": event_type,
            "user_id": safe_user_id,
            "request_id": safe_request_id,
            "details": safe_details,
        }
        self._buffer.append(event)
        return event

    async def record(
        self,
        event_type: str,
        *,
        level: str = "INFO",
        user_id: str | None = None,
        request_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Acquire the async lock, sanitize, and append an audit event."""
        async with self._lock:
            return self.record_sync(
                event_type,
                level=level,
                user_id=user_id,
                request_id=request_id,
                details=details,
            )

    async def get_since(self, since_id: int = 0, limit: int = 200) -> dict[str, Any]:
        """Return buffered audit events with event_id > since_id up to limit."""
        effective_since = max(0, since_id)
        effective_limit = max(1, min(limit, 500))

        async with self._lock:
            matching = [
                event for event in self._buffer if event["event_id"] > effective_since
            ]
            selected = matching[:effective_limit]
            next_cursor = selected[-1]["event_id"] if selected else effective_since

        # [PLACEHOLDER:LOGGER_EVENTS_CONTRACT]
        # Contratto pull GET /internal/logs?since_id=<cursor>&limit=200 atteso da logger (Mario).
        return {
            "service": self.service_name,
            "next_cursor": next_cursor,
            "events": selected,
        }
