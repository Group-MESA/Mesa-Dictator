"""In-memory ring buffer for audit events pulled by the logger service."""

from __future__ import annotations

import threading
from collections import deque
from datetime import UTC, datetime
from typing import Any


class AuditLogBuffer:
    """Thread-safe bounded ring buffer with monotonically increasing event identifiers."""

    def __init__(self, max_events: int = 1000) -> None:
        """Initialize the bounded event deque, sequence counter, and thread lock."""
        if max_events < 1:
            raise ValueError("max_events must be >= 1.")
        self._events: deque[dict[str, Any]] = deque(maxlen=max_events)
        self._last_id = 0
        self._lock = threading.Lock()

    def record(
        self,
        *,
        event_type: str,
        level: str = "INFO",
        user_id: str | None = None,
        request_id: str | None = None,
        message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Record an audit event and return a copy of it."""
        with self._lock:
            self._last_id += 1
            event: dict[str, Any] = {
                "event_id": self._last_id,
                "event_type": event_type,
                "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "level": level.upper(),
                "user_id": user_id,
                "request_id": request_id,
                "message": message,
                "metadata": dict(metadata) if metadata else {},
            }
            self._events.append(event)
            return dict(event)

    def read_since(
        self, *, since_id: int = 0, limit: int = 200
    ) -> tuple[int, list[dict[str, Any]]]:
        """Return (next_cursor, events) for events newer than since_id."""
        with self._lock:
            matched = [dict(ev) for ev in self._events if ev["event_id"] > since_id]
            batch = matched[:limit]
            if batch:
                next_cursor = batch[-1]["event_id"]
            else:
                next_cursor = max(since_id, self._last_id)
            return next_cursor, batch
