"""Shared pytest fixtures and test doubles for the logger unit tests.

Provides temporary RSA keys and a test CA certificate in tmp_path, a helper
to create valid or invalid RS256 JWTs, and an in-memory repository matching
LogRepositoryProtocol.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

# Add repo root to sys.path so `src.backend.logger.app.*` imports always resolve.
REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.backend.logger.app.config import DEFAULT_POLL_TARGETS, Settings  # noqa: E402
from src.backend.logger.app.schemas import (  # noqa: E402
    LogEvent,
    ServiceName,
    ServicePollStatus,
)


def _generate_rsa_pair() -> tuple[str, str]:
    """Create a temporary 2048-bit RSA keypair in PEM format for JWT tests."""
    # Generate a fresh RSA keypair in memory so tests never touch real secrets.
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    public_pem = (
        private_key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )
    return private_pem, public_pem


def _generate_self_signed_ca_pem() -> str:
    """Create a temporary self-signed CA certificate so CA_CERT_PATH checks pass."""
    # Build a minimal valid X.509 CA certificate so Settings and ssl.create_default_context accept it.
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "MESA Test CA")]
    )
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=7))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode("utf-8")


def _to_utc(dt: datetime) -> datetime:
    """Ensure a datetime has a UTC timezone so timestamps sort consistently."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class EphemeralKeyBundle:
    """Paths and PEM strings for the temporary certs and keys created per test."""

    ca_cert_path: Path
    jwt_public_key_path: Path
    private_key_pem: str
    public_key_pem: str
    wrong_private_key_pem: str


class JWTHelper:
    """Creates signed, expired, wrong-key, or invalid-claim RS256 JWTs for tests."""

    def __init__(self, private_key_pem: str, wrong_private_key_pem: str) -> None:
        self._private_key_pem = private_key_pem
        self._wrong_private_key_pem = wrong_private_key_pem

    def mint(
        self,
        *,
        sub: str | None = "user-123",
        token_type: str | None = "access",
        exp_delta_seconds: int = 1800,
        include_iat: bool = True,
        use_wrong_key: bool = False,
        extra_claims: dict[str, Any] | None = None,
    ) -> str:
        """Build and sign a test JWT with optional overrides for failure cases."""
        now = datetime.now(timezone.utc)
        payload: dict[str, Any] = {
            "exp": int((now + timedelta(seconds=exp_delta_seconds)).timestamp()),
        }
        # Allow omitting 'iat', 'sub', or 'token_type' to test how /logs rejects incomplete tokens.
        if include_iat:
            payload["iat"] = int(now.timestamp())
        if sub is not None:
            payload["sub"] = sub
        if token_type is not None:
            payload["token_type"] = token_type
        if extra_claims:
            payload.update(extra_claims)

        # Pick either the matching key or an unrelated key to test signature rejection.
        signing_key = (
            self._wrong_private_key_pem if use_wrong_key else self._private_key_pem
        )
        return jwt.encode(payload, signing_key, algorithm="RS256")

    def valid(self, sub: str = "user-123") -> str:
        """Return a valid access JWT for the given user."""
        return self.mint(sub=sub, token_type="access", exp_delta_seconds=1800)

    def expired(self, sub: str = "user-123") -> str:
        """Return a JWT that expired 2 minutes ago."""
        return self.mint(sub=sub, token_type="access", exp_delta_seconds=-120)

    def wrong_key(self, sub: str = "user-123") -> str:
        """Return a JWT signed with an unrecognized private key."""
        return self.mint(sub=sub, token_type="access", use_wrong_key=True)

    def wrong_token_type(
        self, sub: str = "user-123", token_type: str = "refresh"
    ) -> str:
        """Return a JWT whose token_type is not 'access'."""
        return self.mint(sub=sub, token_type=token_type)


class InMemoryLogRepository:
    """In-memory fake repository used to test logger without a running MongoDB.

    Mirrors MongoLogRepository behavior: unique (service, event_id) keys,
    cursors that never move backward, newest-first sorting, and error toggles.
    """

    def __init__(self) -> None:
        self.events: dict[tuple[str, int], LogEvent] = {}
        self.cursors: dict[str, ServicePollStatus] = {}
        self.ping_ok: bool = True
        self.fail_on_insert: bool = False
        self.ensure_indexes_called: bool = False
        self.closed: bool = False

    async def ensure_indexes(self) -> None:
        """Record that index setup was called at startup."""
        self.ensure_indexes_called = True

    async def ping(self) -> bool:
        """Return the simulated DB health flag."""
        return self.ping_ok

    async def get_cursor(self, service: ServiceName) -> int:
        """Return the last saved cursor for a service, or 0."""
        status = self.cursors.get(service)
        return status.last_cursor if status is not None else 0

    async def update_cursor(
        self, service: ServiceName, next_cursor: int, success_at: datetime
    ) -> None:
        """Move the cursor forward (never backward) and clear any error."""
        prev = self.cursors.get(service)
        prev_cursor = prev.last_cursor if prev is not None else 0
        # Match MongoDB $max behavior so a lower cursor never overwrites a higher one.
        self.cursors[service] = ServicePollStatus(
            last_cursor=max(prev_cursor, next_cursor),
            last_success_at=success_at,
            last_attempt_at=success_at,
            last_error=None,
        )

    async def record_poll_error(
        self, service: ServiceName, error_msg: str, attempted_at: datetime
    ) -> None:
        """Save the poll error while keeping the existing cursor unchanged."""
        prev = self.cursors.get(service)
        # Preserve previous last_cursor and last_success_at so failed services keep retrying.
        self.cursors[service] = ServicePollStatus(
            last_cursor=prev.last_cursor if prev is not None else 0,
            last_success_at=prev.last_success_at if prev is not None else None,
            last_attempt_at=attempted_at,
            last_error=error_msg,
        )

    async def get_all_cursor_states(self) -> dict[str, ServicePollStatus]:
        """Return copies of all saved service poll states."""
        return {svc: status.model_copy() for svc, status in self.cursors.items()}

    async def insert_events_idempotent(self, events: list[LogEvent]) -> int:
        """Store new events and skip duplicates with the same (service, event_id)."""
        # Simulate a DB failure so tests can verify the cursor stays unchanged.
        if self.fail_on_insert:
            raise RuntimeError("Simulated database insert failure")
        inserted = 0
        for event in events:
            key = (event.service, event.event_id)
            # Store deep copies so later caller edits do not mutate saved test records.
            if key not in self.events:
                self.events[key] = event.model_copy(deep=True)
                inserted += 1
        return inserted

    async def query_logs(
        self,
        *,
        user_id: str | None,
        service: ServiceName | None,
        event_type: str | None,
        limit: int,
    ) -> list[LogEvent]:
        """Filter stored events by exact values and sort newest-first."""
        matched: list[LogEvent] = []
        # Apply only the filters that were actually provided.
        for event in self.events.values():
            if user_id is not None and event.user_id != user_id:
                continue
            if service is not None and event.service != service:
                continue
            if event_type is not None and event.event_type != event_type:
                continue
            matched.append(event)

        # Match MongoDB sort order: timestamp descending, then event_id descending.
        matched.sort(
            key=lambda e: (_to_utc(e.timestamp), e.event_id),
            reverse=True,
        )
        return [event.model_copy(deep=True) for event in matched[:limit]]

    async def close(self) -> None:
        """Mark the repository as closed during app shutdown."""
        self.closed = True


@pytest.fixture(scope="session")
def _session_crypto_materials() -> tuple[str, str, str, str]:
    """Generate RSA keys and test CA cert once per pytest session for speed."""
    # Also create a second private key whose signature will be rejected by public_pem.
    private_pem, public_pem = _generate_rsa_pair()
    wrong_private_pem, _ = _generate_rsa_pair()
    ca_pem = _generate_self_signed_ca_pem()
    return private_pem, public_pem, wrong_private_pem, ca_pem


@pytest.fixture
def cert_files(
    tmp_path: Path, _session_crypto_materials: tuple[str, str, str, str]
) -> EphemeralKeyBundle:
    """Write the test CA cert and JWT public key into pytest's temporary folder."""
    private_pem, public_pem, wrong_private_pem, ca_pem = _session_crypto_materials
    ca_cert_path = tmp_path / "ca.crt"
    jwt_public_key_path = tmp_path / "jwt_public.pem"
    ca_cert_path.write_text(ca_pem, encoding="utf-8")
    jwt_public_key_path.write_text(public_pem, encoding="utf-8")
    return EphemeralKeyBundle(
        ca_cert_path=ca_cert_path,
        jwt_public_key_path=jwt_public_key_path,
        private_key_pem=private_pem,
        public_key_pem=public_pem,
        wrong_private_key_pem=wrong_private_pem,
    )


@pytest.fixture
def internal_token() -> str:
    """Dummy shared token used in tests for X-Internal-Service-Token."""
    return "unit-test-internal-service-credential-01"


@pytest.fixture
def logger_settings(cert_files: EphemeralKeyBundle, internal_token: str) -> Settings:
    """Valid Settings object with background polling turned off for tests."""
    return Settings(
        mongo_uri="mongodb://logger_user:unit_test_mongo@localhost:27017/mesa_logs?authSource=mesa_logs",
        mongo_db="mesa_logs",
        poll_interval_seconds=5.0,
        poll_batch_limit=200,
        poll_timeout_seconds=3.0,
        poll_targets=dict(DEFAULT_POLL_TARGETS),
        ca_cert_path=cert_files.ca_cert_path,
        jwt_public_key_path=cert_files.jwt_public_key_path,
        internal_service_token=internal_token,
        enable_background_poller=False,
    )


@pytest.fixture
def repo() -> InMemoryLogRepository:
    """Fresh in-memory repository for each test."""
    return InMemoryLogRepository()


@pytest.fixture
def jwt_helper(cert_files: EphemeralKeyBundle) -> JWTHelper:
    """JWT helper wired to the temporary test keypair."""
    return JWTHelper(
        private_key_pem=cert_files.private_key_pem,
        wrong_private_key_pem=cert_files.wrong_private_key_pem,
    )
