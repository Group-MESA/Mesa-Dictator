"""Unit tests for Login Bloom Filter cache, coalesced refresh, and Registration orchestration."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from src.backend.login.app.bloom_client import (
    BF_CACHE_KEY,
    INTERNAL_TOKEN_HEADER,
    InvalidCredentialsError,
    RegistrationBloomClient,
    UpstreamServiceError,
    VerifiedUser,
    bloom_might_contain,
    parse_bloom_snapshot,
    parse_cached_snapshot,
)
from src.backend.login.app.config import Settings
from src.backend.login.app.service import (
    EVENT_BF_REFRESHED,
    EVENT_LOGIN_BF_MISS,
    EVENT_LOGIN_FAILED_CREDENTIALS,
    LoginService,
)
from src.backend.login.tests.unit.conftest import FakeAsyncRedis
from src.backend.registration.app.bloom import BloomFilter


class _FakeLogRecorder:
    """In-memory audit recorder used before Task 4 AuditLogBuffer exists."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def record(self, **kwargs: Any) -> dict[str, Any]:
        self.events.append(dict(kwargs))
        return dict(kwargs)


class _ManualClock:
    """Deterministic clock helper for Bloom TTL and concurrency tests."""

    def __init__(self, initial: float = 10_000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _snapshot_from_usernames(
    usernames: list[str], *, version: int = 1
) -> dict[str, int | str]:
    bf = BloomFilter(version=version)
    bf.add_many(usernames)
    return bf.to_snapshot().to_dict()


def test_bloom_compatibility_with_registration_zero_false_negatives() -> None:
    reg_bf = BloomFilter(version=7)
    usernames = [f"player_{idx:03d}" for idx in range(100)]
    reg_bf.add_many(usernames)
    raw_snapshot = reg_bf.to_snapshot().to_dict()

    cached = parse_bloom_snapshot(raw_snapshot, fetched_at=1234.5)
    for username in usernames:
        assert bloom_might_contain(cached, username) is True

    assert cached.version == 7
    assert cached.bit_size == reg_bf.bit_size
    assert cached.hash_count == reg_bf.hash_count
    assert cached.salt == reg_bf.salt


@pytest.mark.parametrize(
    "bad_payload",
    [
        {},
        {
            "version": True,
            "bit_size": 8192,
            "hash_count": 5,
            "salt": "s",
            "bitset_b64": "AA==",
        },
        {
            "version": -1,
            "bit_size": 8192,
            "hash_count": 5,
            "salt": "s",
            "bitset_b64": "AA==",
        },
        {
            "version": 1,
            "bit_size": 100,
            "hash_count": 5,
            "salt": "s",
            "bitset_b64": "AA==",
        },
        {
            "version": 1,
            "bit_size": 8,
            "hash_count": 0,
            "salt": "s",
            "bitset_b64": "AA==",
        },
        {
            "version": 1,
            "bit_size": 8,
            "hash_count": 1,
            "salt": "  ",
            "bitset_b64": "AA==",
        },
        {
            "version": 1,
            "bit_size": 8,
            "hash_count": 1,
            "salt": "s",
            "bitset_b64": "!!!",
        },
        {
            "version": 1,
            "bit_size": 16,
            "hash_count": 1,
            "salt": "s",
            "bitset_b64": "AA==",
        },
    ],
)
def test_parse_bloom_snapshot_rejects_malformed_inputs(
    bad_payload: dict[str, Any],
) -> None:
    with pytest.raises(ValueError):
        parse_bloom_snapshot(bad_payload, fetched_at=100.0)


def test_parse_cached_snapshot_handles_corrupt_redis_entries() -> None:
    assert parse_cached_snapshot(b"\xff\xfe") is None
    assert parse_cached_snapshot("not-json") is None
    assert parse_cached_snapshot(json.dumps({"fetched_at": True})) is None
    assert (
        parse_cached_snapshot(json.dumps({"fetched_at": 10.0, "version": -1})) is None
    )


@pytest.mark.anyio
async def test_warmup_caches_snapshot_and_handles_outage_gracefully(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    snap_dict = _snapshot_from_usernames(["ash_ketchum"], version=3)

    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/internal/bloom-filter"
        assert (
            request.headers[INTERNAL_TOKEN_HEADER]
            == login_settings.internal_service_token
        )
        return httpx.Response(200, json=snap_dict)

    clock = _ManualClock(500.0)
    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as http:
        client = RegistrationBloomClient(
            login_settings,
            fake_redis,
            http_client=http,
            clock=clock,  # type: ignore[arg-type]
        )
        warmed = await client.warmup()
        assert warmed is not None
        assert warmed.version == 3
        cached = await client.get_cached_snapshot()
        assert cached is not None
        assert bloom_might_contain(cached, "ash_ketchum") is True

    def failing_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("registration still booting")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(failing_handler)
    ) as fail_http:
        client = RegistrationBloomClient(
            login_settings,
            fake_redis,
            http_client=fail_http,
            clock=clock,  # type: ignore[arg-type]
        )
        assert await client.warmup() is None


@pytest.mark.anyio
async def test_fresh_cache_hit_and_stale_ttl_refresh(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    clock = _ManualClock(1000.0)
    bf_calls = 0
    verify_calls = 0
    current_users = ["misty_water"]
    current_version = 1

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal bf_calls, verify_calls
        if request.url.path == "/internal/bloom-filter":
            bf_calls += 1
            return httpx.Response(
                200,
                json=_snapshot_from_usernames(current_users, version=current_version),
            )
        if request.url.path == "/internal/verify-credentials":
            verify_calls += 1
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "valid": True,
                    "user_id": "11111111-1111-1111-1111-111111111111",
                    "username": body["username"],
                },
            )
        raise AssertionError(f"Unexpected path {request.url.path}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RegistrationBloomClient(
            login_settings,
            fake_redis,
            http_client=http,
            clock=clock,  # type: ignore[arg-type]
        )
        service = LoginService(bloom_client=client, log_buffer=_FakeLogRecorder())

        # Prime cache on first call
        user = await service.authenticate_credentials(
            username="misty_water", password="Password123!", request_id="req-1"
        )
        assert user == VerifiedUser(
            user_id="11111111-1111-1111-1111-111111111111", username="misty_water"
        )
        assert bf_calls == 1
        assert verify_calls == 1

        # Within BF_TTL_SECONDS (5s): zero /internal/bloom-filter calls
        clock.advance(2.0)
        await service.authenticate_credentials(
            username="misty_water", password="Password123!", request_id="req-2"
        )
        assert bf_calls == 1
        assert verify_calls == 2

        # Past BF_TTL_SECONDS: refreshes Bloom filter before checking
        clock.advance(4.0)
        current_version = 2
        await service.authenticate_credentials(
            username="misty_water", password="Password123!", request_id="req-3"
        )
        assert bf_calls == 2
        assert verify_calls == 3


@pytest.mark.anyio
async def test_bf_miss_refreshes_once_and_skips_verify_when_absent(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    clock = _ManualClock(2000.0)
    bf_calls = 0
    verify_calls = 0

    # Pre-seed fresh cache containing only "brock_pewter"
    initial_snap = parse_bloom_snapshot(
        _snapshot_from_usernames(["brock_pewter"], version=4), fetched_at=clock()
    )
    await fake_redis.set(BF_CACHE_KEY, json.dumps(initial_snap.to_cache_dict()))

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal bf_calls, verify_calls
        if request.url.path == "/internal/bloom-filter":
            bf_calls += 1
            return httpx.Response(
                200, json=_snapshot_from_usernames(["brock_pewter"], version=4)
            )
        if request.url.path == "/internal/verify-credentials":
            verify_calls += 1
            return httpx.Response(
                200, json={"valid": True, "user_id": "x", "username": "x"}
            )
        raise AssertionError(f"Unexpected path {request.url.path}")

    recorder = _FakeLogRecorder()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RegistrationBloomClient(
            login_settings,
            fake_redis,
            http_client=http,
            clock=clock,  # type: ignore[arg-type]
        )
        service = LoginService(bloom_client=client, log_buffer=recorder)

        with pytest.raises(InvalidCredentialsError):
            await service.authenticate_credentials(
                username="missing_player",
                password="TopSecretPassword!",
                request_id="req-miss",
            )

    assert bf_calls == 1
    assert verify_calls == 0
    assert [evt["event_type"] for evt in recorder.events] == [
        EVENT_BF_REFRESHED,
        EVENT_LOGIN_BF_MISS,
    ]
    serialized = json.dumps(recorder.events)
    assert "TopSecretPassword!" not in serialized


@pytest.mark.anyio
async def test_bf_miss_recovers_just_registered_user_after_refresh(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    clock = _ManualClock(3000.0)
    bf_calls = 0
    verify_calls = 0

    # Stale/older snapshot does NOT yet contain "new_tamer"
    stale_enough = parse_bloom_snapshot(
        _snapshot_from_usernames(["existing_tamer"], version=1), fetched_at=clock()
    )
    await fake_redis.set(BF_CACHE_KEY, json.dumps(stale_enough.to_cache_dict()))

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal bf_calls, verify_calls
        if request.url.path == "/internal/bloom-filter":
            bf_calls += 1
            return httpx.Response(
                200,
                json=_snapshot_from_usernames(
                    ["existing_tamer", "new_tamer"], version=2
                ),
            )
        if request.url.path == "/internal/verify-credentials":
            verify_calls += 1
            return httpx.Response(
                200,
                json={
                    "valid": True,
                    "user_id": "22222222-2222-2222-2222-222222222222",
                    "username": "new_tamer",
                },
            )
        raise AssertionError(f"Unexpected path {request.url.path}")

    recorder = _FakeLogRecorder()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RegistrationBloomClient(
            login_settings,
            fake_redis,
            http_client=http,
            clock=clock,  # type: ignore[arg-type]
        )
        service = LoginService(bloom_client=client, log_buffer=recorder)

        user = await service.authenticate_credentials(
            username="new_tamer", password="Password123!", request_id="req-new"
        )

    assert user.user_id == "22222222-2222-2222-2222-222222222222"
    assert user.username == "new_tamer"
    assert bf_calls == 1
    assert verify_calls == 1
    assert [evt["event_type"] for evt in recorder.events] == [EVENT_BF_REFRESHED]


@pytest.mark.anyio
async def test_concurrent_misses_coalesce_to_single_bloom_refresh(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    clock = _ManualClock(4000.0)
    bf_calls = 0

    initial_snap = parse_bloom_snapshot(
        _snapshot_from_usernames(["someone_else"], version=1), fetched_at=clock()
    )
    await fake_redis.set(BF_CACHE_KEY, json.dumps(initial_snap.to_cache_dict()))

    async def async_handler(request: httpx.Request) -> httpx.Response:
        nonlocal bf_calls
        if request.url.path == "/internal/bloom-filter":
            bf_calls += 1
            await asyncio.sleep(0.01)
            return httpx.Response(
                200, json=_snapshot_from_usernames(["someone_else"], version=1)
            )
        raise AssertionError("verify-credentials must not be called")

    async with httpx.AsyncClient(transport=httpx.MockTransport(async_handler)) as http:
        client = RegistrationBloomClient(
            login_settings,
            fake_redis,
            http_client=http,
            clock=clock,  # type: ignore[arg-type]
        )
        results = await asyncio.gather(
            *(client.might_contain_username(f"ghost_{idx}") for idx in range(5)),
        )

    assert bf_calls == 1
    assert all(found is False for found, _, _ in results)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status_code", "response_body", "expected_exc", "expected_event"),
    [
        (
            401,
            {"error": {"code": "INVALID_CREDENTIALS", "message": "bad"}},
            InvalidCredentialsError,
            EVENT_LOGIN_FAILED_CREDENTIALS,
        ),
        (
            200,
            {"valid": False, "user_id": "u", "username": "alice"},
            UpstreamServiceError,
            None,
        ),
        (
            200,
            {"valid": True, "user_id": "", "username": "alice"},
            UpstreamServiceError,
            None,
        ),
        (
            403,
            {"error": {"code": "INVALID_INTERNAL_TOKEN"}},
            UpstreamServiceError,
            None,
        ),
        (500, {"error": {"code": "INTERNAL_SERVER_ERROR"}}, UpstreamServiceError, None),
    ],
)
async def test_verify_credentials_match_case_and_audit_safety(
    login_settings: Settings,
    fake_redis: FakeAsyncRedis,
    status_code: int,
    response_body: dict[str, Any],
    expected_exc: type[Exception],
    expected_event: str | None,
) -> None:
    clock = _ManualClock(5000.0)
    snap = parse_bloom_snapshot(
        _snapshot_from_usernames(["alice_tamer"], version=1), fetched_at=clock()
    )
    await fake_redis.set(BF_CACHE_KEY, json.dumps(snap.to_cache_dict()))

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/internal/verify-credentials"
        assert request.headers["X-Request-ID"] == "req-trace"
        return httpx.Response(status_code, json=response_body)

    recorder = _FakeLogRecorder()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RegistrationBloomClient(
            login_settings,
            fake_redis,
            http_client=http,
            clock=clock,  # type: ignore[arg-type]
        )
        service = LoginService(bloom_client=client, log_buffer=recorder)

        with pytest.raises(expected_exc) as exc_info:
            await service.authenticate_credentials(
                username="alice_tamer",
                password="SecretPassword99!",
                request_id="req-trace",
            )

    assert "SecretPassword99!" not in str(exc_info.value)
    assert login_settings.internal_service_token not in str(exc_info.value)

    if expected_event is not None:
        assert [evt["event_type"] for evt in recorder.events] == [expected_event]
        assert "SecretPassword99!" not in json.dumps(recorder.events)
    else:
        assert recorder.events == []


@pytest.mark.anyio
async def test_verify_credentials_network_error_raises_upstream_without_leaking(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    clock = _ManualClock(6000.0)
    snap = parse_bloom_snapshot(
        _snapshot_from_usernames(["bob_tamer"], version=1), fetched_at=clock()
    )
    await fake_redis.set(BF_CACHE_KEY, json.dumps(snap.to_cache_dict()))

    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = RegistrationBloomClient(
            login_settings,
            fake_redis,
            http_client=http,
            clock=clock,  # type: ignore[arg-type]
        )
        service = LoginService(bloom_client=client)

        with pytest.raises(UpstreamServiceError) as exc_info:
            await service.authenticate_credentials(
                username="bob_tamer", password="MySecretPassword!"
            )

    assert "MySecretPassword!" not in str(exc_info.value)
    assert login_settings.internal_service_token not in str(exc_info.value)


@pytest.mark.anyio
async def test_upstream_non_json_and_bloom_filter_errors_raise_upstream_service_error(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    clock = _ManualClock(7000.0)

    # 1. /internal/bloom-filter returning non-JSON 502 or 403 -> UpstreamServiceError
    for resp in (
        httpx.Response(502, text="<html>Bad Gateway</html>"),
        httpx.Response(403, json={"error": {"code": "INVALID_INTERNAL_TOKEN"}}),
        httpx.Response(200, json={"unexpected": "shape"}),
    ):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _req, r=resp: r)
        ) as http:
            client = RegistrationBloomClient(
                login_settings,
                fake_redis,
                http_client=http,
                clock=clock,  # type: ignore[arg-type]
            )
            with pytest.raises(UpstreamServiceError) as exc_info:
                await client.refresh_bloom_filter()
            assert login_settings.internal_service_token not in str(exc_info.value)

    # 2. /internal/verify-credentials returning non-JSON 502 -> UpstreamServiceError without password leak
    snap = parse_bloom_snapshot(
        _snapshot_from_usernames(["bob_tamer"], version=1), fetched_at=clock()
    )
    await fake_redis.set(BF_CACHE_KEY, json.dumps(snap.to_cache_dict()))

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(502, text="<html>Bad Gateway</html>")
        )
    ) as http:
        client = RegistrationBloomClient(
            login_settings,
            fake_redis,
            http_client=http,
            clock=clock,  # type: ignore[arg-type]
        )
        with pytest.raises(UpstreamServiceError) as exc_info:
            await client.verify_credentials(
                username="bob_tamer", password="NeverLeakPassword!"
            )
        assert "NeverLeakPassword!" not in str(exc_info.value)
        assert login_settings.internal_service_token not in str(exc_info.value)
