"""Authentication orchestration service combining Bloom pre-check, JWTs, and sessions."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from .bloom_client import (
    InvalidCredentialsError,
    RegistrationBloomClient,
    VerifiedUser,
)
from .log_buffer import (
    DEFAULT_LOG_LIMIT,
    EVENT_BF_REFRESHED,
    EVENT_LOGIN_BF_MISS,
    EVENT_LOGIN_FAILED_CREDENTIALS,
    EVENT_LOGIN_SUCCESS,
    EVENT_LOGOUT,
    AuditLogBuffer,
)
from .repository import SessionRepository
from .schemas import (
    AuditLogEvent,
    InternalLogsResponse,
    InternalSessionStatusResponse,
    JWKSResponse,
    LogoutResponse,
    SessionInfoResponse,
    TokenResponse,
)
from .security import InvalidTokenError, JWTManager


class UnsupportedGrantTypeError(Exception):
    """Raised when POST /token receives an unsupported OAuth2 grant_type (422)."""

    status_code = 422
    code = "VALIDATION_ERROR"

    def __init__(
        self, message: str = "Unsupported grant_type; expected 'password'."
    ) -> None:
        super().__init__(message)
        self.message = message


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
    """Coordinate Bloom Filter shortcutting, Registration checks, JWTs, and Redis sessions."""

    def __init__(
        self,
        *,
        bloom_client: RegistrationBloomClient,
        jwt_manager: JWTManager | None = None,
        session_repo: SessionRepository | None = None,
        log_buffer: AuditLogBuffer | AuditRecorderProtocol | None = None,
    ) -> None:
        self._bloom_client = bloom_client
        self._jwt_manager = jwt_manager
        self._session_repo = session_repo
        self._log_buffer = log_buffer

    def _require_jwt_manager(self) -> JWTManager:
        if self._jwt_manager is None:
            raise RuntimeError("JWTManager is not configured on LoginService.")
        return self._jwt_manager

    def _require_session_repo(self) -> SessionRepository:
        if self._session_repo is None:
            raise RuntimeError("SessionRepository is not configured on LoginService.")
        return self._session_repo

    def _require_log_buffer(self) -> AuditLogBuffer:
        if not isinstance(self._log_buffer, AuditLogBuffer):
            raise RuntimeError("AuditLogBuffer is not configured on LoginService.")
        return self._log_buffer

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
        (
            might_contain,
            refreshed,
            snapshot,
        ) = await self._bloom_client.might_contain_username(
            username, request_id=request_id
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

    async def login(
        self,
        *,
        username: str,
        password: str,
        request_id: str | None = None,
    ) -> TokenResponse:
        """Authenticate player credentials, persist Redis session, and mint RS256 JWT."""
        clean_username = username.strip()
        verified = await self.authenticate_credentials(
            username=clean_username,
            password=password,
            request_id=request_id,
        )
        jwt_manager = self._require_jwt_manager()
        session_repo = self._require_session_repo()

        issued = jwt_manager.issue_access_token(
            user_id=verified.user_id,
            username=verified.username,
        )
        await session_repo.save_session(
            issued.claims,
            ttl_seconds=issued.expires_in,
        )
        self._record_event(
            event_type=EVENT_LOGIN_SUCCESS,
            user_id=verified.user_id,
            request_id=request_id,
            message="Access token issued.",
            metadata={"username": verified.username, "jti": issued.claims.jti},
        )
        return TokenResponse(
            access_token=issued.access_token,
            token_type="bearer",
            expires_in=issued.expires_in,
        )

    async def get_session(self, *, token: str) -> SessionInfoResponse:
        """Verify bearer JWT and ensure its Redis session is still active."""
        jwt_manager = self._require_jwt_manager()
        session_repo = self._require_session_repo()

        claims = jwt_manager.verify_access_token(token)
        record = await session_repo.get_active_session(claims.jti)
        if record is None:
            raise InvalidTokenError("Session is inactive or has been revoked.")

        return SessionInfoResponse(
            user_id=claims.user_id,
            username=claims.username,
            jti=claims.jti,
            expires_at=claims.expires_at,
        )

    async def logout(
        self, *, token: str, request_id: str | None = None
    ) -> LogoutResponse:
        """Revoke active JWT session in Redis with residual TTL until expiration."""
        jwt_manager = self._require_jwt_manager()
        session_repo = self._require_session_repo()

        claims = jwt_manager.verify_access_token(token)
        record = await session_repo.get_active_session(claims.jti)
        if record is None:
            raise InvalidTokenError("Session is already revoked or expired.")

        await session_repo.revoke_session(
            claims.jti,
            remaining_ttl=claims.remaining_ttl(),
        )
        self._record_event(
            event_type=EVENT_LOGOUT,
            user_id=claims.user_id,
            request_id=request_id,
            message="Session revoked successfully.",
            metadata={"username": claims.username, "jti": claims.jti},
        )
        return LogoutResponse()

    def get_jwks(self) -> JWKSResponse:
        """Return public RSA JWKS metadata for distributed JWT verification."""
        return JWKSResponse.model_validate(self._require_jwt_manager().build_jwks())

    async def get_internal_session_status(
        self, *, jti: str
    ) -> InternalSessionStatusResponse:
        """Return active/revoked status for a JWT ID."""
        state = await self._require_session_repo().get_internal_status(jti)
        return InternalSessionStatusResponse(
            jti=state.jti,
            active=state.active,
            revoked=state.revoked,
        )

    def get_logs(
        self, *, since_id: int = 0, limit: int = DEFAULT_LOG_LIMIT
    ) -> InternalLogsResponse:
        """Read paginated sanitized audit events for the logger service."""
        payload = self._require_log_buffer().get_logs_payload(
            since_id=since_id, limit=limit
        )
        match payload:
            case {"next_cursor": int(next_cursor), "events": list(events)}:
                parsed_events = [AuditLogEvent.model_validate(ev) for ev in events]
                return InternalLogsResponse(
                    next_cursor=next_cursor,
                    events=parsed_events,
                )
            case _:
                raise RuntimeError("Invalid log buffer payload.")
