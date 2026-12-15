"""Shared pytest fixtures and test doubles for Duels unit tests."""

from __future__ import annotations

import secrets
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[5]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.backend.duels.app.catalog import CardCatalog  # noqa: E402
from src.backend.duels.app.config import Settings  # noqa: E402
from src.backend.duels.app.main import create_app  # noqa: E402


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


def _generate_ca_pem() -> str:
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "MESA-Duels-Test-CA")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode("utf-8")


@dataclass(frozen=True)
class EphemeralKeyBundle:
    ca_cert_path: Path
    jwt_public_key_path: Path
    private_key_pem: str
    public_key_pem: str
    wrong_private_key_pem: str


class JWTHelper:
    def __init__(self, private_key_pem: str, wrong_private_key_pem: str) -> None:
        self._private_key_pem = private_key_pem
        self._wrong_private_key_pem = wrong_private_key_pem

    def valid(self, sub: str, username: str = "enrico") -> str:
        now = datetime.now(UTC)
        payload = {
            "sub": sub,
            "username": username,
            "token_type": "access",
            "jti": str(uuid.uuid4()),
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(hours=1)).timestamp()),
        }
        return jwt.encode(payload, self._private_key_pem, algorithm="RS256")


class InMemoryRedisStore:
    """In-memory Redis fake supporting flush() to test SQLite crash recovery (US-25)."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.online: bool = True

    async def ping(self) -> bool:
        return self.online

    async def get(self, key: str) -> str | None:
        if not self.online:
            raise ConnectionError("Simulated Redis outage")
        return self.data.get(key)

    async def set(self, key: str, value: str) -> None:
        if not self.online:
            raise ConnectionError("Simulated Redis outage")
        self.data[key] = value

    async def delete(self, *keys: str) -> None:
        if not self.online:
            raise ConnectionError("Simulated Redis outage")
        for key in keys:
            self.data.pop(key, None)

    async def close(self) -> None:
        return None

    def flush(self) -> None:
        self.data.clear()


class FakeCardsTeamClient:
    """Fake cards_team client returning configurable teams and recording rewards."""

    def __init__(self, catalog: CardCatalog) -> None:
        self._catalog = catalog
        self.contexts: dict[str, dict[str, Any]] = {}
        self.reward_calls: list[dict[str, Any]] = []

    def register_team(
        self,
        user_id: str,
        *,
        faction: str = "DX",
        card_ids: list[str] | None = None,
    ) -> list[str]:
        chosen_ids = card_ids or [
            "hitler",
            "mussolini",
            "stalin",
            "mao_zedong",
            "castro",
        ]
        team: list[dict[str, Any]] = []
        instance_ids: list[str] = []
        now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        for cid in chosen_ids:
            card = self._catalog.get_card(cid)
            assert card is not None
            inst = str(uuid.uuid4())
            instance_ids.append(inst)
            team.append(
                {
                    "instance_id": inst,
                    "card_id": card.card_id,
                    "obtained_via": "starter",
                    "obtained_at": now_iso,
                    "name": card.name,
                    "country": card.country,
                    "faction": card.faction,
                    "level": card.level,
                    "attack": card.attack,
                    "defense": card.defense,
                    "hp": card.hp,
                    "charisma_pct": card.charisma_pct,
                    "image_url": card.image_url,
                    "is_boss": card.is_boss,
                    "obtainable": card.obtainable,
                    "passive_skill": card.passive_skill.to_dict()
                    if card.passive_skill
                    else None,
                }
            )
        self.contexts[user_id] = {
            "user_id": user_id,
            "username": "enrico",
            "faction": faction,
            "team_valid": True,
            "team": team,
        }
        return instance_ids

    async def get_battle_context(self, user_id: str) -> dict[str, Any]:
        return self.contexts[user_id]

    async def grant_reward(
        self,
        *,
        user_id: str,
        duel_id: str,
        outcome: str,
        reward_card_id: str | None,
    ) -> dict[str, Any]:
        self.reward_calls.append(
            {
                "user_id": user_id,
                "duel_id": duel_id,
                "outcome": outcome,
                "reward_card_id": reward_card_id,
            }
        )
        reward_card = None
        if outcome == "win" and reward_card_id:
            card = self._catalog.get_card(reward_card_id)
            assert card is not None
            reward_card = {
                "instance_id": str(uuid.uuid4()),
                "card_id": card.card_id,
                "name": card.name,
                "faction": card.faction,
                "level": card.level,
                "obtained_via": f"reward:{duel_id}",
            }
        return {
            "duel_id": duel_id,
            "outcome": outcome,
            "already_processed": False,
            "stats": {
                "total_encounters": len(self.reward_calls),
                "wins": 1,
                "losses": 0,
                "escapes": 0,
            },
            "reward_card": reward_card,
        }

    async def close(self) -> None:
        return None


@pytest.fixture(scope="session")
def _session_duels_crypto() -> tuple[str, str, str, str]:
    priv, pub = _generate_rsa_pair()
    wrong_priv, _ = _generate_rsa_pair()
    ca_pem = _generate_ca_pem()
    return priv, pub, wrong_priv, ca_pem


@pytest.fixture
def key_bundle(
    tmp_path: Path, _session_duels_crypto: tuple[str, str, str, str]
) -> EphemeralKeyBundle:
    priv, pub, wrong_priv, ca_pem = _session_duels_crypto
    ca_path = tmp_path / "ca.crt"
    pub_path = tmp_path / "jwt_public.pem"
    ca_path.write_text(ca_pem, encoding="utf-8")
    pub_path.write_text(pub, encoding="utf-8")
    return EphemeralKeyBundle(
        ca_cert_path=ca_path,
        jwt_public_key_path=pub_path,
        private_key_pem=priv,
        public_key_pem=pub,
        wrong_private_key_pem=wrong_priv,
    )


@pytest.fixture
def jwt_helper(key_bundle: EphemeralKeyBundle) -> JWTHelper:
    return JWTHelper(key_bundle.private_key_pem, key_bundle.wrong_private_key_pem)


@pytest.fixture
def internal_token() -> str:
    return "unit-test-duels-internal-token-01"


@pytest.fixture
def catalog() -> CardCatalog:
    return CardCatalog.from_file(REPO_ROOT / "cards" / "catalog.json")


@pytest.fixture
def redis_store() -> InMemoryRedisStore:
    return InMemoryRedisStore()


@pytest.fixture
def fake_cards_client(catalog: CardCatalog) -> FakeCardsTeamClient:
    return FakeCardsTeamClient(catalog)


@pytest.fixture
def duels_settings(
    tmp_path: Path,
    key_bundle: EphemeralKeyBundle,
    internal_token: str,
) -> Settings:
    return Settings(
        redis_url="redis://localhost:6379/0",
        sqlite_path=tmp_path / "db" / "duels.db",
        cards_team_url="https://cards_team:8003",
        catalog_path=REPO_ROOT / "cards" / "catalog.json",
        ca_cert_path=key_bundle.ca_cert_path,
        jwt_public_key_path=key_bundle.jwt_public_key_path,
        db_master_key=secrets.token_bytes(32),
        internal_service_token=internal_token,
    )


@pytest.fixture
def client(
    duels_settings: Settings,
    catalog: CardCatalog,
    redis_store: InMemoryRedisStore,
    fake_cards_client: FakeCardsTeamClient,
) -> TestClient:
    app = create_app(
        settings=duels_settings,
        catalog=catalog,
        redis_store=redis_store,
        cards_client=fake_cards_client,
    )
    with TestClient(app) as test_client:
        yield test_client
