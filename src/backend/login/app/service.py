"""Core login service coordinating Bloom Filter checks, JSON Web Tokens (JWTs), and Redis sessions."""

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
    """Raised when POST /token receives an unsupported Open Authorization 2.0 (OAuth2) grant_type (Hypertext Transfer Protocol (HTTP) 422)."""

    status_code = 422
    code = "VALIDATION_ERROR"

    def __init__(
        self, message: str = "Unsupported grant_type; expected 'password'."
    ) -> None:
        """Initialize the error with a validation message for unsupported grant types."""
        super().__init__(message)
        self.message = message


class AuditRecorderProtocol(Protocol):
    """Interface for recording audit events."""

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
        """Record an audit event."""


class LoginService:
    """Handles login, session inspection, logout, JSON Web Key Set (JWKS) export, and internal status queries."""

    def __init__(
        self,
        *,
        bloom_client: RegistrationBloomClient,
        jwt_manager: JWTManager | None = None,
        session_repo: SessionRepository | None = None,
        log_buffer: AuditLogBuffer | AuditRecorderProtocol | None = None,
    ) -> None:
        """Initialize the login service with its Bloom Filter client, JSON Web Token (JWT) manager, session repository, and audit log buffer."""
        self._bloom_client = bloom_client
        self._jwt_manager = jwt_manager
        self._session_repo = session_repo
        self._log_buffer = log_buffer

    def _require_jwt_manager(self) -> JWTManager:
        """Return the configured JWTManager or raise RuntimeError."""
        if self._jwt_manager is None:
            raise RuntimeError("JWTManager is not configured on LoginService.")
        return self._jwt_manager

    def _require_session_repo(self) -> SessionRepository:
        """Return the configured SessionRepository or raise RuntimeError."""
        if self._session_repo is None:
            raise RuntimeError("SessionRepository is not configured on LoginService.")
        return self._session_repo

    def _require_log_buffer(self) -> AuditLogBuffer:
        """Return the configured AuditLogBuffer or raise RuntimeError."""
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
        """Emit an audit event when a log buffer is configured."""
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
        """Check the Bloom Filter cache first, then verify credentials with the Registration service."""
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

        # Reject early on a Bloom Filter miss without calling Registration.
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
        """Authenticate credentials, store a Redis session, and issue a Rivest-Shamir-Adleman (RSA) Signature with Secure Hash Algorithm 256-bit (SHA-256) (RS256) JSON Web Token (JWT)."""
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
        """Verify the JSON Web Token (JWT) and confirm that its Redis session is still active."""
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
        """Revoke the JSON Web Token (JWT) session in Redis for its remaining Time-To-Live (TTL)."""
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
        """Return the public Rivest-Shamir-Adleman (RSA) JSON Web Key Set (JWKS)."""
        return JWKSResponse.model_validate(self._require_jwt_manager().build_jwks())

    async def get_internal_session_status(
        self, *, jti: str
    ) -> InternalSessionStatusResponse:
        """Return the active and revoked status for a JSON Web Token ID (jti)."""
        state = await self._require_session_repo().get_internal_status(jti)
        return InternalSessionStatusResponse(
            jti=state.jti,
            active=state.active,
            revoked=state.revoked,
        )

    def get_logs(
        self, *, since_id: int = 0, limit: int = DEFAULT_LOG_LIMIT
    ) -> InternalLogsResponse:
        """Return buffered audit events for the logger service."""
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
