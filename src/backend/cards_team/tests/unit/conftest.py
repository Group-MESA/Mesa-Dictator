"""Shared pytest fixtures for Cards & Team unit tests."""

from __future__ import annotations

import base64
import secrets
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[5]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.backend.cards_team.app.config import Settings  # noqa: E402
from src.backend.cards_team.app.main import create_app  # noqa: E402


def _generate_rsa_pair() -> tuple[str, str]:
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


@dataclass(frozen=True)
class EphemeralJWTKeys:
    jwt_public_key_path: Path
    private_key_pem: str
    public_key_pem: str
    wrong_private_key_pem: str


class JWTHelper:
    """Mint valid or intentionally invalid RS256 JWTs for Cards & Team tests."""

    def __init__(self, private_key_pem: str, wrong_private_key_pem: str) -> None:
        self._private_key_pem = private_key_pem
        self._wrong_private_key_pem = wrong_private_key_pem

    def mint(
        self,
        *,
        sub: str | None = None,
        username: str | None = "enrico_tamer",
        token_type: str | None = "access",
        exp_delta_seconds: int = 1800,
        include_iat: bool = True,
        use_wrong_key: bool = False,
    ) -> str:
        now = datetime.now(UTC)
        payload: dict[str, Any] = {
            "exp": int((now + timedelta(seconds=exp_delta_seconds)).timestamp()),
            "jti": str(uuid.uuid4()),
        }
        if include_iat:
            payload["iat"] = int(now.timestamp())
        if sub is not None:
            payload["sub"] = sub
        if username is not None:
            payload["username"] = username
        if token_type is not None:
            payload["token_type"] = token_type
        signing_key = (
            self._wrong_private_key_pem if use_wrong_key else self._private_key_pem
        )
        return jwt.encode(payload, signing_key, algorithm="RS256")

    def valid(self, sub: str, username: str = "enrico_tamer") -> str:
        return self.mint(sub=sub, username=username, token_type="access")

    def expired(self, sub: str) -> str:
        return self.mint(sub=sub, token_type="access", exp_delta_seconds=-120)

    def wrong_key(self, sub: str) -> str:
        return self.mint(sub=sub, token_type="access", use_wrong_key=True)

    def wrong_type(self, sub: str) -> str:
        return self.mint(sub=sub, token_type="refresh")


@pytest.fixture(scope="session")
def _session_rsa_materials() -> tuple[str, str, str]:
    priv, pub = _generate_rsa_pair()
    wrong_priv, _ = _generate_rsa_pair()
    return priv, pub, wrong_priv


@pytest.fixture
def jwt_keys(
    tmp_path: Path, _session_rsa_materials: tuple[str, str, str]
) -> EphemeralJWTKeys:
    priv, pub, wrong_priv = _session_rsa_materials
    pub_path = tmp_path / "jwt_public.pem"
    pub_path.write_text(pub, encoding="utf-8")
    return EphemeralJWTKeys(
        jwt_public_key_path=pub_path,
        private_key_pem=priv,
        public_key_pem=pub,
        wrong_private_key_pem=wrong_priv,
    )


@pytest.fixture
def jwt_helper(jwt_keys: EphemeralJWTKeys) -> JWTHelper:
    return JWTHelper(jwt_keys.private_key_pem, jwt_keys.wrong_private_key_pem)


@pytest.fixture
def internal_token() -> str:
    return "unit-test-cards-team-internal-token-01"


@pytest.fixture
def master_key_bytes() -> bytes:
    return secrets.token_bytes(32)


@pytest.fixture
def master_key_b64(master_key_bytes: bytes) -> str:
    return base64.urlsafe_b64encode(master_key_bytes).decode("ascii")


@pytest.fixture
def cards_team_settings(
    tmp_path: Path,
    jwt_keys: EphemeralJWTKeys,
    internal_token: str,
    master_key_bytes: bytes,
) -> Settings:
    return Settings(
        sqlite_path=tmp_path / "db" / "cards_team.db",
        catalog_path=REPO_ROOT / "cards" / "catalog.json",
        cards_img_dir=REPO_ROOT / "cards" / "img",
        avatars_dir=tmp_path / "avatars",
        jwt_public_key_path=jwt_keys.jwt_public_key_path,
        db_master_key=master_key_bytes,
        internal_service_token=internal_token,
    )


@pytest.fixture
def client(cards_team_settings: Settings) -> TestClient:
    app = create_app(settings=cards_team_settings)
    with TestClient(app) as test_client:
        yield test_client
