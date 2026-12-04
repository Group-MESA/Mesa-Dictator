"""Shared pytest configuration and fixtures for Registration unit tests."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from pathlib import Path
import sys
from typing import Any

import pytest

REGISTRATION_DIR = (
    Path(__file__).resolve().parents[3] / "src" / "backend" / "registration"
)
TESTS_REGISTRATION_DIR = Path(__file__).resolve().parent


def _activate_registration_app() -> None:
    """Ensure imports of `app.*` resolve to the registration service package."""
    reg_dir_str = str(REGISTRATION_DIR)
    if reg_dir_str in sys.path:
        sys.path.remove(reg_dir_str)
    sys.path.insert(0, reg_dir_str)

    loaded_app = sys.modules.get("app")
    if loaded_app is not None:
        app_file = getattr(loaded_app, "__file__", None)
        if app_file is None or not Path(app_file).resolve().is_relative_to(
            REGISTRATION_DIR
        ):
            for mod_name in list(sys.modules):
                if mod_name == "app" or mod_name.startswith("app."):
                    del sys.modules[mod_name]


_activate_registration_app()

from app.config import Settings, get_settings, load_settings  # noqa: E402


def pytest_runtest_setup(item: pytest.Item) -> None:
    """Ensure registration `app` stays active when running tests across services."""
    if Path(item.path).resolve().is_relative_to(TESTS_REGISTRATION_DIR):
        _activate_registration_app()


@pytest.fixture
def anyio_backend() -> str:
    """Force anyio tests to run on asyncio."""
    return "asyncio"


@pytest.fixture(autouse=True)
def clear_settings_cache() -> Iterator[None]:
    """Reset cached settings around every test."""
    _activate_registration_app()
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    """Return fast, isolated Settings for Registration unit tests."""
    return load_settings(
        {
            "SQLITE_PATH": str(tmp_path / "registration.db"),
            "PASSWORD_PEPPER": "unit-test-pepper-value-123",
            "INTERNAL_SERVICE_TOKEN": "unit-test-internal-token-123",
            "PBKDF2_ITERATIONS": "100000",
        },
        require_tls_files=False,
    )


class FakeAsyncPipeline:
    """Minimal in-memory Redis pipeline supporting transactional unit tests."""

    def __init__(self, client: FakeAsyncRedis) -> None:
        self._client = client
        self._ops: list[tuple[str, tuple[Any, ...]]] = []

    async def __aenter__(self) -> FakeAsyncPipeline:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        self._ops.clear()

    def set(self, key: str, value: bytes | str) -> FakeAsyncPipeline:
        self._ops.append(("set", (key, value)))
        return self

    def setbit(self, key: str, offset: int, value: int) -> FakeAsyncPipeline:
        self._ops.append(("setbit", (key, offset, value)))
        return self

    def incr(self, key: str, amount: int = 1) -> FakeAsyncPipeline:
        self._ops.append(("incr", (key, amount)))
        return self

    async def execute(self) -> list[Any]:
        results: list[Any] = []
        for op_name, args in self._ops:
            method = getattr(self._client, op_name)
            results.append(await method(*args))
        self._ops.clear()
        return results


class FakeAsyncRedis:
    """In-memory async Redis stub with MSB-first SETBIT compatible with Redis 7."""

    def __init__(self) -> None:
        self._store: dict[str, bytes] = {}

    @staticmethod
    def _to_bytes(value: bytes | bytearray | str | int) -> bytes:
        match value:
            case bytes() as raw:
                return raw
            case bytearray() as raw_arr:
                return bytes(raw_arr)
            case str() as text:
                return text.encode("utf-8")
            case int() as number:
                return str(number).encode("ascii")
            case _:
                raise TypeError(f"Unsupported Redis value type: {type(value)!r}")

    async def get(self, key: str) -> bytes | None:
        return self._store.get(key)

    async def set(self, key: str, value: bytes | bytearray | str | int) -> bool:
        self._store[key] = self._to_bytes(value)
        return True

    async def mget(self, keys: str | Iterable[str], *args: str) -> list[bytes | None]:
        key_list = [keys, *args] if isinstance(keys, str) else list(keys)
        return [self._store.get(k) for k in key_list]

    async def strlen(self, key: str) -> int:
        val = self._store.get(key)
        return len(val) if val is not None else 0

    async def setbit(self, key: str, offset: int, value: int) -> int:
        if offset < 0:
            raise ValueError("offset must be non-negative")
        byte_idx = offset // 8
        bit_mask = 1 << (7 - (offset % 8))
        buf = bytearray(self._store.get(key, b""))
        if len(buf) <= byte_idx:
            buf.extend(b"\x00" * (byte_idx + 1 - len(buf)))
        prev = 1 if (buf[byte_idx] & bit_mask) else 0
        if value:
            buf[byte_idx] |= bit_mask
        else:
            buf[byte_idx] &= ~bit_mask
        self._store[key] = bytes(buf)
        return prev

    async def incr(self, key: str, amount: int = 1) -> int:
        raw = self._store.get(key)
        current = int(raw.decode("ascii")) if raw is not None else 0
        new_val = current + amount
        self._store[key] = str(new_val).encode("ascii")
        return new_val

    async def flushall(self) -> bool:
        self._store.clear()
        return True

    def pipeline(self, transaction: bool = True) -> FakeAsyncPipeline:
        _ = transaction
        return FakeAsyncPipeline(self)


@pytest.fixture
def fake_redis() -> FakeAsyncRedis:
    """Provide an isolated in-memory async Redis client."""
    return FakeAsyncRedis()
