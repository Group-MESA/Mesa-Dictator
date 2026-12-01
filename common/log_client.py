"""Non-blocking asynchronous audit event emitter targeting log-service."""

from __future__ import annotations

import logging
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from fastapi import BackgroundTasks

from common.https_client import create_ssl_context
from common.secure import sanitize_log_text

DEFAULT_LOG_SERVICE_URL = os.environ.get(
    "LOG_SERVICE_URL",
    "https://log-service:5005/internal/logs",
)
LOG_TIMEOUT = 2.0

_logger = logging.getLogger(__name__)


def _sanitize_payload(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        return sanitize_log_text(value)
    if isinstance(value, dict):
        return {
            sanitize_log_text(k, max_length=128): _sanitize_payload(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize_payload(item) for item in value]
    return sanitize_log_text(value)


def build_log_event(
    *,
    service: str,
    event_type: str,
    level: str = "INFO",
    user_id: str | None = None,
    trace_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a CWE-117 sanitized structured audit event dictionary."""
    clean_payload = _sanitize_payload(payload) if payload is not None else {}
    if not isinstance(clean_payload, dict):
        clean_payload = {"detail": clean_payload}

    return {
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "service": sanitize_log_text(service, max_length=64),
        "level": sanitize_log_text(level.upper(), max_length=16),
        "event_type": sanitize_log_text(event_type, max_length=128),
        "user_id": sanitize_log_text(user_id, max_length=128) if user_id is not None else None,
        "trace_id": sanitize_log_text(trace_id, max_length=128) if trace_id else str(uuid4()),
        "payload": clean_payload,
    }


async def send_log_event(
    event: dict[str, Any],
    *,
    log_url: str | None = None,
    ca_path: str | Path | None = None,
    timeout: float = LOG_TIMEOUT,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bool:
    """Send an audit event to log-service over TLS; never raises on failure."""
    target_url = log_url or os.environ.get("LOG_SERVICE_URL") or DEFAULT_LOG_SERVICE_URL
    req_timeout = httpx.Timeout(timeout)

    try:
        ssl_context = create_ssl_context(ca_path)
        async with httpx.AsyncClient(
            verify=ssl_context,
            timeout=req_timeout,
            transport=transport,
        ) as client:
            response = await client.post(target_url, json=event, timeout=req_timeout)
            return 200 <= response.status_code < 300
    except Exception as exc:
        _logger.debug("Non-blocking audit log delivery failed: %s", exc)
        return False


def emit_log(
    background_tasks: BackgroundTasks | None,
    *,
    service: str,
    event_type: str,
    level: str = "INFO",
    user_id: str | None = None,
    trace_id: str | None = None,
    payload: dict[str, Any] | None = None,
    log_url: str | None = None,
    ca_path: str | Path | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Build a sanitized log event and schedule fire-and-forget delivery via BackgroundTasks."""
    event = build_log_event(
        service=service,
        event_type=event_type,
        level=level,
        user_id=user_id,
        trace_id=trace_id,
        payload=payload,
    )
    if background_tasks is not None:
        background_tasks.add_task(
            send_log_event,
            event,
            log_url=log_url,
            ca_path=ca_path,
            transport=transport,
        )
    return event


__all__ = [
    "DEFAULT_LOG_SERVICE_URL",
    "LOG_TIMEOUT",
    "build_log_event",
    "emit_log",
    "send_log_event",
]
