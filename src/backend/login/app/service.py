"""Authentication orchestration service combining Bloom pre-check and Registration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from .bloom_client import (
    InvalidCredentialsError,
    RegistrationBloomClient,
    VerifiedUser,
)

EVENT_BF_REFRESHED = "BF_REFRESHED"
EVENT_LOGIN_BF_MISS = "LOGIN_BF_MISS"
EVENT_LOGIN_FAILED_CREDENTIALS = "LOGIN_FAILED_CREDENTIALS"


class AuditRecorderProtocol(Protocol):
    """Minimal structured audit logger interface decoupled from concrete ring buffer."""

    def record(
        self,
        *,
        event_type: str,
        level: str = "INFO",
        user_id: str | None = None,
        request_id: str | None = None,
        message: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> Any:
        """Record a sanitized audit event."""


class LoginService:
    """Coordinate Bloom Filter shortcutting and upstream credential checks."""

    def __init__(
        self,
        *,
        bloom_client: RegistrationBloomClient,
        log_buffer: AuditRecorderProtocol | None = None,
    ) -> None:
        self._bloom_client = bloom_client
        self._log_buffer = log_buffer

    def _record_event(
        self,
        *,
        event_type: str,
        level: str = "INFO",
        user_id: str | None = None,
        request_id: str | None = None,
        message: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        if self._log_buffer is None:
            return
        self._log_buffer.record(
            event_type=event_type,
            level=level,
            user_id=user_id,
            request_id=request_id,
            message=message,
            metadata=metadata,
        )

    async def authenticate_credentials(
        self,
        *,
        username: str,
        password: str,
        request_id: str | None = None,
    ) -> VerifiedUser:
        """Check Bloom Filter first (with miss refresh), then verify with Registration."""
        might_contain, refreshed, snapshot = (
            await self._bloom_client.might_contain_username(
                username, request_id=request_id
            )
        )
        if refreshed:
            self._record_event(
                event_type=EVENT_BF_REFRESHED,
                request_id=request_id,
                message="Refreshed Bloom Filter snapshot from Registration.",
                metadata={"bf_version": snapshot.version},
            )

        if not might_contain:
            self._record_event(
                event_type=EVENT_LOGIN_BF_MISS,
                level="WARNING",
                request_id=request_id,
                message="Username rejected by Bloom Filter cache.",
                metadata={
                    "username": username,
                    "bf_version": snapshot.version,
                },
            )
            raise InvalidCredentialsError()

        try:
            return await self._bloom_client.verify_credentials(
                username=username,
                password=password,
                request_id=request_id,
            )
        except InvalidCredentialsError:
            self._record_event(
                event_type=EVENT_LOGIN_FAILED_CREDENTIALS,
                level="WARNING",
                request_id=request_id,
                message="Credentials rejected by Registration.",
                metadata={"username": username},
            )
            raise
