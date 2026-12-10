"""Unit tests for Login Redis session persistence and JWT revocation."""

from __future__ import annotations

import json
import time

import pytest

from src.backend.login.app.config import Settings
from src.backend.login.app.repository import (
    REVOKED_KEY_PREFIX,
    SESSION_KEY_PREFIX,
    InternalSessionState,
    SessionRecord,
    SessionRepository,
)
from src.backend.login.app.security import JWTManager
from src.backend.login.tests.unit.conftest import FakeAsyncRedis


@pytest.mark.anyio
async def test_save_fetch_and_ttl_expiry(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    manager = JWTManager.from_settings(login_settings)
    repo = SessionRepository(fake_redis)  # type: ignore[arg-type]

    issued = manager.issue_access_token(
        user_id="11111111-1111-1111-1111-111111111111",
        username="red_tamer",
        now=int(time.time()),
    )
    jti = issued.claims.jti

    saved = await repo.save_session(issued.claims, ttl_seconds=1800)
    assert saved.user_id == "11111111-1111-1111-1111-111111111111"
    assert saved.username == "red_tamer"
    assert saved.jti == jti
    assert saved.active is True

    ttl = await fake_redis.ttl(f"{SESSION_KEY_PREFIX}{jti}")
    assert 1790 <= ttl <= 1800

    active = await repo.get_active_session(jti)
    assert active == saved
    assert await repo.is_revoked(jti) is False

    # Session disappears once TTL elapses
    fake_redis.advance_time(1800.0)
    assert await repo.get_session(jti) is None
    assert await repo.get_active_session(jti) is None
    assert await repo.get_internal_status(jti) == InternalSessionState(
        jti=jti, active=False, revoked=False
    )


@pytest.mark.anyio
async def test_revoke_session_sets_revoked_marker_with_residual_ttl_and_deletes_session(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    manager = JWTManager.from_settings(login_settings)
    repo = SessionRepository(fake_redis)  # type: ignore[arg-type]

    issued = manager.issue_access_token(
        user_id="22222222-2222-2222-2222-222222222222",
        username="blue_tamer",
    )
    jti = issued.claims.jti

    await repo.save_session(issued.claims, ttl_seconds=1800)
    await repo.revoke_session(jti, remaining_ttl=450)

    assert await repo.get_session(jti) is None
    assert await repo.get_active_session(jti) is None
    assert await repo.is_revoked(jti) is True
    assert await fake_redis.ttl(f"{REVOKED_KEY_PREFIX}{jti}") == 450
    assert await repo.get_internal_status(jti) == InternalSessionState(
        jti=jti, active=False, revoked=True
    )

    # Once residual TTL expires, tombstone cleans itself up
    fake_redis.advance_time(450.0)
    assert await repo.is_revoked(jti) is False
    assert await repo.get_internal_status(jti) == InternalSessionState(
        jti=jti, active=False, revoked=False
    )


@pytest.mark.anyio
async def test_revoke_session_clamps_non_positive_ttl_to_one_second(
    fake_redis: FakeAsyncRedis,
) -> None:
    repo = SessionRepository(fake_redis)  # type: ignore[arg-type]
    jti = "33333333-3333-3333-3333-333333333333"

    await repo.revoke_session(jti, remaining_ttl=0)
    assert await repo.is_revoked(jti) is True
    assert await fake_redis.ttl(f"{REVOKED_KEY_PREFIX}{jti}") == 1

    fake_redis.advance_time(1.0)
    assert await repo.is_revoked(jti) is False


@pytest.mark.anyio
async def test_internal_status_all_states_and_revocation_precedence(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    manager = JWTManager.from_settings(login_settings)
    repo = SessionRepository(fake_redis)  # type: ignore[arg-type]
    issued = manager.issue_access_token(
        user_id="44444444-4444-4444-4444-444444444444",
        username="green_tamer",
    )
    jti = issued.claims.jti

    # 1. Unknown
    assert await repo.get_internal_status(jti) == InternalSessionState(
        jti=jti, active=False, revoked=False
    )

    # 2. Active
    await repo.save_session(issued.claims, ttl_seconds=600)
    assert await repo.get_internal_status(jti) == InternalSessionState(
        jti=jti, active=True, revoked=False
    )

    # 3. Defensive conflict (both keys present): revoked takes precedence
    await fake_redis.set(f"{REVOKED_KEY_PREFIX}{jti}", "1", ex=600)
    assert await repo.get_active_session(jti) is None
    assert await repo.get_internal_status(jti) == InternalSessionState(
        jti=jti, active=False, revoked=True
    )

    # 4. Revoked only
    await fake_redis.delete(f"{SESSION_KEY_PREFIX}{jti}")
    assert await repo.get_internal_status(jti) == InternalSessionState(
        jti=jti, active=False, revoked=True
    )


@pytest.mark.anyio
async def test_corrupt_redis_session_payloads_and_invalid_args(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    manager = JWTManager.from_settings(login_settings)
    repo = SessionRepository(fake_redis)  # type: ignore[arg-type]

    assert SessionRecord.from_json(b"\xff\xfe") is None
    assert SessionRecord.from_json("not-json") is None
    assert SessionRecord.from_json(json.dumps({"user_id": "u"})) is None

    jti = "55555555-5555-5555-5555-555555555555"
    await fake_redis.set(f"{SESSION_KEY_PREFIX}{jti}", "{corrupt", ex=60)
    assert await repo.get_session(jti) is None
    assert await repo.get_active_session(jti) is None

    issued = manager.issue_access_token(
        user_id="66666666-6666-6666-6666-666666666666",
        username="gold_tamer",
    )
    with pytest.raises(ValueError, match="positive integer"):
        await repo.save_session(issued.claims, ttl_seconds=0)
    with pytest.raises(ValueError, match="positive integer"):
        await repo.save_session(issued.claims, ttl_seconds=True)
    with pytest.raises(ValueError, match="jti cannot be empty"):
        await repo.get_internal_status("   ")
    with pytest.raises(ValueError, match="remaining_ttl"):
        await repo.revoke_session(jti, remaining_ttl=True)
