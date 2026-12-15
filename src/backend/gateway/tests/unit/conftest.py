"""Shared helpers for Monster Tamers API Gateway unit tests.

Designed to work seamlessly under both:
- ``PYTHONPATH=src/backend/gateway python3 -m unittest discover -s src/backend/gateway/tests/unit -v``
- ``uv run pytest src/backend/gateway/tests/unit`` (and ``pytest`` in CI)

All RSA keys are generated ephemerally in memory via ``cryptography`` so CI runs
never depend on files in ``./secrets/``.
"""

from __future__ import annotations

import sys
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

if TYPE_CHECKING:
    from app.config import GatewaySettings


def ensure_gateway_on_syspath() -> Path:
    """Add ``<repo_root>/src/backend/gateway`` to ``sys.path`` if absent."""
    repo_root = Path(__file__).resolve().parents[5]
    gateway_root = repo_root / "src" / "backend" / "gateway"
    gateway_str = str(gateway_root)
    if gateway_str not in sys.path:
        sys.path.insert(0, gateway_str)
    return gateway_root


# Ensure gateway package is importable when pytest loads conftest.py from repo root.
ensure_gateway_on_syspath()


def generate_rsa_keypair_pem() -> tuple[str, str]:
    """Generate an ephemeral in-memory RSA-2048 keypair as ``(private_pem, public_pem)``."""
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )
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


def mint_test_jwt(
    private_pem: str,
    *,
    sub: str | None = None,
    jti: str | None = None,
    username: str = "antonio",
    exp_offset_seconds: int = 1800,
    token_type: str = "access",
    extra_claims: dict[str, Any] | None = None,
) -> str:
    """Mint a signed RS256 JWT in memory for unit tests.

    Passing ``sub=""`` or ``jti=""`` explicitly preserves the empty string so
    negative claim-validation tests can exercise malformed payloads.
    """
    now = int(time.time())
    exp = now + exp_offset_seconds
    iat = now if exp_offset_seconds >= 0 else exp - 60

    resolved_sub = str(uuid.uuid4()) if sub is None else sub
    resolved_jti = str(uuid.uuid4()) if jti is None else jti

    payload: dict[str, Any] = {
        "sub": resolved_sub,
        "jti": resolved_jti,
        "username": username,
        "token_type": token_type,
        "iat": iat,
        "exp": exp,
    }
    if extra_claims:
        payload.update(extra_claims)

    encoded = jwt.encode(payload, private_pem, algorithm="RS256")
    return encoded if isinstance(encoded, str) else encoded.decode("utf-8")


def make_test_settings(
    public_pem: str,
    *,
    internal_token: str = "test-internal-svc-token-0123456789",
    port: int = 8443,
    rate_limit_requests: int = 20,
    rate_limit_window: int = 60,
    max_avatar_bytes: int = 2_621_440,
    max_request_body_bytes: int = 1_048_576,
) -> GatewaySettings:
    """Build an isolated ``GatewaySettings`` instance using in-memory secrets."""
    ensure_gateway_on_syspath()
    from app.config import GatewaySettings

    return GatewaySettings(
        service_name="gateway",
        port=port,
        registration_url="https://registration:8001",
        login_url="https://login:8002",
        cards_team_url="https://cards_team:8003",
        duels_url="https://duels:8004",
        ca_cert_path=Path("/app/secrets/ca.crt"),
        tls_cert_path=Path("/app/secrets/gateway.crt"),
        tls_key_path=Path("/app/secrets/gateway.key"),
        jwt_public_key_path=Path("/app/secrets/jwt_public.pem"),
        jwt_public_key_pem=public_pem,
        internal_service_token=internal_token,
        allowed_origins=("http://localhost:4173", "https://localhost:4173"),
        auth_rate_limit_requests=rate_limit_requests,
        auth_rate_limit_window_seconds=rate_limit_window,
        upstream_timeout_seconds=10.0,
        max_avatar_upload_bytes=max_avatar_bytes,
        max_request_body_bytes=max_request_body_bytes,
        log_buffer_maxlen=1000,
    )
