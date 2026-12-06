"""Shared pytest configuration and fixtures for Login unit tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import sys
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.backend.login.app.config import (  # noqa: E402
    Settings,
    get_settings,
    load_settings,
)


@pytest.fixture
def anyio_backend() -> str:
    """Force anyio tests to run on asyncio."""
    return "asyncio"


@pytest.fixture(autouse=True)
def clear_settings_cache() -> Iterator[None]:
    """Reset cached settings around every test."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(scope="session")
def rsa_keypair_files(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Generate an ephemeral RS256 keypair once per test session."""
    key_dir = tmp_path_factory.mktemp("login_jwt_keys")
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    priv_path = key_dir / "jwt_private.pem"
    pub_path = key_dir / "jwt_public.pem"
    priv_path.write_bytes(private_pem)
    pub_path.write_bytes(public_pem)
    return priv_path, pub_path


@pytest.fixture
def login_settings(
    tmp_path: Path, rsa_keypair_files: tuple[Path, Path]
) -> Settings:
    """Return isolated Settings for Login unit tests with ephemeral RS256 keys."""
    priv_path, pub_path = rsa_keypair_files
    ca_cert = tmp_path / "ca.crt"
    tls_cert = tmp_path / "login.crt"
    tls_key = tmp_path / "login.key"
    ca_cert.write_text("dummy-ca", encoding="utf-8")
    tls_cert.write_text("dummy-cert", encoding="utf-8")
    tls_key.write_text("dummy-key", encoding="utf-8")

    return load_settings(
        {
            "INTERNAL_SERVICE_TOKEN": "unit-test-internal-token-123",
            "CA_CERT_PATH": str(ca_cert),
            "TLS_CERT_PATH": str(tls_cert),
            "TLS_KEY_PATH": str(tls_key),
            "JWT_PRIVATE_KEY_PATH": str(priv_path),
            "JWT_PUBLIC_KEY_PATH": str(pub_path),
        }
    )


class FakeAsyncPipeline:
    """Minimal in-memory Redis pipeline supporting transactional unit tests."""

    def __init__(self, client: FakeAsyncRedis) -> None:
        self._client = client
        self._ops: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    async def __aenter__(self) -> FakeAsyncPipeline:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        self._ops.clear()

    def set(
        self, key: str, value: bytes | str, ex: int | None = None
    ) -> FakeAsyncPipeline:
        self._ops.append(("set", (key, value), {"ex": ex}))
        return self

    def delete(self, *keys: str) -> FakeAsyncPipeline:
        self._ops.append(("delete", keys, {}))
        return self

    def get(self, key: str) -> FakeAsyncPipeline:
        self._ops.append(("get", (key,), {}))
        return self

    def exists(self, *keys: str) -> FakeAsyncPipeline:
        self._ops.append(("exists", keys, {}))
        return self

    async def execute(self) -> list[Any]:
        results: list[Any] = []
        for op_name, args, kwargs in self._ops:
            method = getattr(self._client, op_name)
            results.append(await method(*args, **kwargs))
        self._ops.clear()
        return results


class FakeAsyncRedis:
    """In-memory async Redis double with deterministic TTL expiration."""

    def __init__(self) -> None:
        self._now = 1_000_000.0
        self._kv: dict[str, bytes] = {}
        self._expires_at: dict[str, float] = {}
        self.closed = False

    def advance_time(self, seconds: float) -> None:
        """Advance synthetic clock to test Redis TTL expiry deterministically."""
        self._now += seconds

    def _purge_if_expired(self, key: str) -> None:
        deadline = self._expires_at.get(key)
        if deadline is not None and self._now >= deadline:
            self._expires_at.pop(key, None)
            self._kv.pop(key, None)

    @staticmethod
    def _to_bytes(value: bytes | str) -> bytes:
        return value if isinstance(value, bytes) else value.encode("utf-8")

    async def get(self, key: str) -> bytes | None:
        self._purge_if_expired(key)
        return self._kv.get(key)

    async def set(
        self, key: str, value: bytes | str, ex: int | None = None
    ) -> bool:
        self._kv[key] = self._to_bytes(value)
        if ex is not None:
            if ex <= 0:
                self._expires_at.pop(key, None)
                self._kv.pop(key, None)
            else:
                self._expires_at[key] = self._now + float(ex)
        else:
            self._expires_at.pop(key, None)
        return True

    async def exists(self, *keys: str) -> int:
        count = 0
        for key in keys:
            self._purge_if_expired(key)
            if key in self._kv:
                count += 1
        return count

    async def delete(self, *keys: str) -> int:
        deleted = 0
        for key in keys:
            self._purge_if_expired(key)
            self._expires_at.pop(key, None)
            if key in self._kv:
                del self._kv[key]
                deleted += 1
        return deleted

    async def ttl(self, key: str) -> int:
        self._purge_if_expired(key)
        if key not in self._kv:
            return -2
        deadline = self._expires_at.get(key)
        if deadline is None:
            return -1
        return max(0, int(deadline - self._now))

    def pipeline(self, *, transaction: bool = True) -> FakeAsyncPipeline:
        _ = transaction
        return FakeAsyncPipeline(self)

    async def flushall(self) -> bool:
        self._kv.clear()
        self._expires_at.clear()
        return True

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture
def fake_redis() -> FakeAsyncRedis:
    """Return an empty FakeAsyncRedis instance."""
    return FakeAsyncRedis()
