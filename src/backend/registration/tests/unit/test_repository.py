"""Unit tests for Registration SQLite repository and Redis Bloom synchronization."""

from __future__ import annotations

import uuid

import aiosqlite
import pytest

from src.backend.registration.app.bloom import BloomFilter
from src.backend.registration.app.config import Settings
from src.backend.registration.app.repository import (
    BF_BITSET_KEY,
    BF_VERSION_KEY,
    RegistrationRepository,
    UsernameAlreadyExistsError,
)
from src.backend.registration.app.security import (
    decrypt_email,
    prepare_registration_crypto,
    verify_credentials,
)
from src.backend.registration.tests.unit.conftest import FakeAsyncRedis


@pytest.mark.anyio
async def test_initialize_creates_wal_schema_and_empty_bloom(
    test_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    repo = RegistrationRepository(test_settings, fake_redis)  # type: ignore[arg-type]
    snap = await repo.initialize()

    assert test_settings.sqlite_path.is_file()
    assert snap.version == 1
    assert snap.bit_size == test_settings.bf_bit_size
    assert snap.hash_count == test_settings.bf_hash_count
    assert snap.salt == test_settings.bf_salt

    bf = BloomFilter.from_snapshot(snap)
    assert bf.to_bytes() == b"\x00" * (test_settings.bf_bit_size // 8)

    async with (
        aiosqlite.connect(test_settings.sqlite_path) as conn,
        conn.execute("PRAGMA journal_mode;") as cursor,
    ):
        row = await cursor.fetchone()
    assert row is not None and str(row[0]).lower() == "wal"


@pytest.mark.anyio
async def test_create_user_encrypts_at_rest_and_updates_bloom(
    test_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    repo = RegistrationRepository(test_settings, fake_redis)  # type: ignore[arg-type]
    await repo.initialize()

    uid = str(uuid.uuid4())
    password = "StrongPassword!2026"
    email = "secret.tamer@unipi.it"
    artifacts = await prepare_registration_crypto(
        user_id=uid, password=password, email=email, settings=test_settings
    )

    created = await repo.create_user(username="simone_01", artifacts=artifacts)
    assert created.user_id == uid
    assert created.username == "simone_01"
    assert created.created_at.endswith("Z")

    raw_db_bytes = test_settings.sqlite_path.read_bytes()
    assert password.encode("utf-8") not in raw_db_bytes
    assert email.encode("utf-8") not in raw_db_bytes

    snap = await repo.get_bloom_snapshot()
    assert snap.version == 2
    bf = BloomFilter.from_snapshot(snap)
    assert bf.might_contain("simone_01") is True

    stored = await repo.get_user_crypto_by_username("simone_01")
    assert stored is not None
    check = await verify_credentials(
        password=password, record=stored, settings=test_settings
    )
    assert check.valid is True
    assert check.user_dek is not None
    assert (
        decrypt_email(stored.email_ct, stored.email_nonce, check.user_dek, user_id=uid)
        == email
    )


@pytest.mark.anyio
async def test_duplicate_username_raises_409_without_bumping_bloom(
    test_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    repo = RegistrationRepository(test_settings, fake_redis)  # type: ignore[arg-type]
    await repo.initialize()

    art1 = await prepare_registration_crypto(
        user_id=str(uuid.uuid4()),
        password="PasswordOne!123",
        email=None,
        settings=test_settings,
    )
    await repo.create_user(username="duplicate_user", artifacts=art1)
    snap_before = await repo.get_bloom_snapshot()

    art2 = await prepare_registration_crypto(
        user_id=str(uuid.uuid4()),
        password="PasswordTwo!123",
        email=None,
        settings=test_settings,
    )
    with pytest.raises(UsernameAlreadyExistsError) as exc_info:
        await repo.create_user(username="duplicate_user", artifacts=art2)

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "USERNAME_ALREADY_EXISTS"
    snap_after = await repo.get_bloom_snapshot()
    assert snap_after.version == snap_before.version
    assert snap_after.bitset_b64 == snap_before.bitset_b64


@pytest.mark.anyio
async def test_get_user_crypto_parameterized_blocks_sqli(
    test_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    repo = RegistrationRepository(test_settings, fake_redis)  # type: ignore[arg-type]
    await repo.initialize()

    art = await prepare_registration_crypto(
        user_id=str(uuid.uuid4()),
        password="PasswordOne!123",
        email=None,
        settings=test_settings,
    )
    await repo.create_user(username="legit_user", artifacts=art)

    assert await repo.get_user_crypto_by_username("legit_user") is not None
    assert await repo.get_user_crypto_by_username("unknown_user") is None
    assert await repo.get_user_crypto_by_username("legit_user' OR '1'='1") is None


@pytest.mark.anyio
async def test_bloom_self_heals_from_sqlite_after_redis_flush(
    test_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    repo = RegistrationRepository(test_settings, fake_redis)  # type: ignore[arg-type]
    await repo.initialize()

    for uname in ("mario_1", "enrico_2"):
        art = await prepare_registration_crypto(
            user_id=str(uuid.uuid4()),
            password="StrongPassword!1",
            email=None,
            settings=test_settings,
        )
        await repo.create_user(username=uname, artifacts=art)

    snap_before = await repo.get_bloom_snapshot()
    assert snap_before.version == 3

    # Simulate Redis flush/restart while SQLite persists
    await fake_redis.flushall()
    assert await fake_redis.get(BF_BITSET_KEY) is None

    healed_snap = await repo.get_bloom_snapshot()
    healed_bf = BloomFilter.from_snapshot(healed_snap)
    assert healed_bf.might_contain("mario_1") is True
    assert healed_bf.might_contain("enrico_2") is True

    # Also test self-healing directly during create_user after Redis wipe
    await fake_redis.flushall()
    art3 = await prepare_registration_crypto(
        user_id=str(uuid.uuid4()),
        password="StrongPassword!1",
        email=None,
        settings=test_settings,
    )
    await repo.create_user(username="antonio_3", artifacts=art3)

    snap_after_create = await repo.get_bloom_snapshot()
    bf_after_create = BloomFilter.from_snapshot(snap_after_create)
    assert bf_after_create.might_contain("mario_1") is True
    assert bf_after_create.might_contain("enrico_2") is True
    assert bf_after_create.might_contain("antonio_3") is True

    # Simulate restart when Redis version is preserved (monotonic bump)
    restarted_repo = RegistrationRepository(test_settings, fake_redis)  # type: ignore[arg-type]
    raw_ver_before = await fake_redis.get(BF_VERSION_KEY)
    assert raw_ver_before is not None
    restarted_snap = await restarted_repo.initialize()
    assert restarted_snap.version == int(raw_ver_before.decode("ascii")) + 1
