"""Application service coordinating registration, credential verification, Bloom Filter snapshots, and audit logs."""

from __future__ import annotations

import uuid

from .config import Settings
from .log_buffer import (
    EVENT_BF_SNAPSHOT_SERVED,
    EVENT_REGISTER_CONFLICT,
    EVENT_USER_REGISTERED,
    EVENT_VERIFY_FAILED,
    EVENT_VERIFY_SUCCESS,
    AuditLogBuffer,
)
from .repository import RegistrationRepository, UsernameAlreadyExistsError
from .schemas import (
    BloomFilterResponse,
    InternalLogsResponse,
    RegisterResponse,
    VerifyCredentialsResponse,
)
from .security import prepare_registration_crypto, verify_credentials


class InvalidCredentialsError(Exception):
    """Raised when username/password verification fails."""

    code: str = "INVALID_CREDENTIALS"
    status_code: int = 401
    message: str = "Invalid username or password."


class RegistrationService:
    """Coordinates user registration, credential verification, and audit logging."""

    def __init__(
        self,
        *,
        settings: Settings,
        repo: RegistrationRepository,
        log_buffer: AuditLogBuffer,
    ) -> None:
        """Initialize the service with configuration settings, user repository, and audit log buffer."""
        self._settings = settings
        self._repo = repo
        self._log_buffer = log_buffer

    async def register_user(
        self,
        *,
        username: str,
        password: str,
        email: str | None,
        request_id: str | None = None,
    ) -> RegisterResponse:
        """Register a new user with a hashed password, wrapped Data Encryption Key (DEK), and optional encrypted email."""
        user_id = str(uuid.uuid4())
        artifacts = await prepare_registration_crypto(
            user_id=user_id,
            password=password,
            email=email,
            settings=self._settings,
        )

        try:
            created = await self._repo.create_user(
                username=username,
                artifacts=artifacts,
            )
        except UsernameAlreadyExistsError:
            self._log_buffer.record(
                event_type=EVENT_REGISTER_CONFLICT,
                level="WARNING",
                request_id=request_id,
                message="Registration rejected due to duplicate username.",
                metadata={"username": username, "reason": "duplicate_username"},
            )
            raise

        self._log_buffer.record(
            event_type=EVENT_USER_REGISTERED,
            level="INFO",
            user_id=created.user_id,
            request_id=request_id,
            message="Player account registered.",
            metadata={"username": created.username},
        )
        return RegisterResponse(
            user_id=created.user_id,
            username=created.username,
            created_at=created.created_at,
        )

    async def verify_user_credentials(
        self,
        *,
        username: str,
        password: str,
        request_id: str | None = None,
    ) -> VerifyCredentialsResponse:
        """Verify user credentials and confirm the user's Data Encryption Key (DEK) can be unwrapped."""
        record = await self._repo.get_user_crypto_by_username(username)
        check = await verify_credentials(
            password=password,
            record=record,
            settings=self._settings,
        )

        outcome = {
            "valid": check.valid,
            "user_id": check.user_id,
            "username": check.username,
        }
        match outcome:
            case {"valid": True, "user_id": str(uid), "username": str(uname)}:
                self._log_buffer.record(
                    event_type=EVENT_VERIFY_SUCCESS,
                    level="INFO",
                    user_id=uid,
                    request_id=request_id,
                    message="Credentials verified successfully.",
                    metadata={"username": uname},
                )
                return VerifyCredentialsResponse(
                    valid=True,
                    user_id=uid,
                    username=uname,
                )
            case _:
                self._log_buffer.record(
                    event_type=EVENT_VERIFY_FAILED,
                    level="WARNING",
                    request_id=request_id,
                    message="Credential verification failed.",
                    metadata={"username": username, "reason": "invalid_credentials"},
                )
                raise InvalidCredentialsError()

    async def get_bloom_filter_snapshot(
        self, *, request_id: str | None = None
    ) -> BloomFilterResponse:
        """Return the current Bloom Filter snapshot and record an audit event."""
        snapshot = await self._repo.get_bloom_snapshot()
        raw_snapshot = snapshot.to_dict()

        match raw_snapshot:
            case {
                "version": int(version),
                "bit_size": int(bit_size),
                "hash_count": int(hash_count),
                "salt": str(salt),
                "bitset_b64": str(bitset_b64),
            } if (
                not isinstance(version, bool)
                and not isinstance(bit_size, bool)
                and not isinstance(hash_count, bool)
            ):
                response = BloomFilterResponse(
                    version=version,
                    bit_size=bit_size,
                    hash_count=hash_count,
                    salt=salt,
                    bitset_b64=bitset_b64,
                )
            case _:
                raise RuntimeError("Invalid Bloom Filter snapshot structure.")

        self._log_buffer.record(
            event_type=EVENT_BF_SNAPSHOT_SERVED,
            level="INFO",
            request_id=request_id,
            message="Served Bloom filter snapshot.",
            metadata={
                "bf_version": response.version,
                "bit_size": response.bit_size,
                "hash_count": response.hash_count,
            },
        )
        return response

    def get_logs(self, *, since_id: int = 0, limit: int = 200) -> InternalLogsResponse:
        """Return buffered audit log events strictly newer than since_id."""
        payload = self._log_buffer.get_logs_payload(since_id=since_id, limit=limit)
        match payload:
            case {"next_cursor": int(next_cursor), "events": list(events)} if (
                not isinstance(next_cursor, bool)
            ):
                return InternalLogsResponse(next_cursor=next_cursor, events=events)
            case _:
                raise RuntimeError("Invalid audit log buffer payload.")
