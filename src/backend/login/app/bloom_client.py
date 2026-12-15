"""Bloom Filter client and credential verification against the Registration service."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import math
import ssl
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from redis.asyncio import Redis

from .config import Settings

logger = logging.getLogger(__name__)

BF_CACHE_KEY = "bf:snapshot"
INTERNAL_TOKEN_HEADER = "X-Internal-Service-Token"
REQUEST_ID_HEADER = "X-Request-ID"


class InvalidCredentialsError(Exception):
    """Raised on a Bloom Filter miss or rejected credentials (Hypertext Transfer Protocol (HTTP) 401)."""

    status_code = 401
    code = "INVALID_CREDENTIALS"

    def __init__(self, message: str = "Invalid username or password.") -> None:
        """Initialize the error with a client-facing authentication failure message."""
        super().__init__(message)
        self.message = message


class UpstreamServiceError(Exception):
    """Raised when the Registration service is unavailable or returns invalid data (Hypertext Transfer Protocol (HTTP) 503)."""

    status_code = 503
    code = "UPSTREAM_UNAVAILABLE"

    def __init__(
        self, message: str = "Authentication service temporarily unavailable."
    ) -> None:
        """Initialize the error with a safe service-unavailable message."""
        super().__init__(message)
        self.message = message


@dataclass(frozen=True, slots=True)
class CachedBloomSnapshot:
    """Cached Bloom Filter snapshot along with its fetch timestamp."""

    version: int
    bit_size: int
    hash_count: int
    salt: str
    bitset_b64: str
    bitset: bytes
    fetched_at: float

    def to_cache_dict(self) -> dict[str, int | float | str]:
        """Serialize snapshot fields for Redis storage."""
        return {
            "version": self.version,
            "bit_size": self.bit_size,
            "hash_count": self.hash_count,
            "salt": self.salt,
            "bitset_b64": self.bitset_b64,
            "fetched_at": self.fetched_at,
        }


@dataclass(frozen=True, slots=True)
class VerifiedUser:
    """Identity returned by POST /internal/verify-credentials."""

    user_id: str
    username: str


def _validate_bloom_params(bit_size: int, hash_count: int, salt: str) -> None:
    """Validate Bloom Filter bit size, hash count, and hashing salt."""
    if isinstance(bit_size, bool) or bit_size <= 0 or bit_size % 8 != 0:
        raise ValueError("bit_size must be a positive multiple of 8.")
    if isinstance(hash_count, bool) or hash_count <= 0:
        raise ValueError("hash_count must be a positive integer.")
    if not isinstance(salt, str) or not salt.strip():
        raise ValueError("salt must be a non-empty string.")


def compute_bit_positions(
    item: str,
    *,
    bit_size: int,
    hash_count: int,
    salt: str,
) -> tuple[int, ...]:
    """Compute Secure Hash Algorithm 256 (SHA-256) bit positions matching Registration's Bloom Filter."""
    _validate_bloom_params(bit_size, hash_count, salt)
    positions: list[int] = []
    for idx in range(hash_count):
        digest = hashlib.sha256(f"{salt}:{idx}:{item}".encode()).digest()
        positions.append(int.from_bytes(digest[:8], "big") % bit_size)
    return tuple(positions)


def bloom_might_contain(snapshot: CachedBloomSnapshot, item: str) -> bool:
    """Return False if definitely absent, or True if possibly present using Most Significant Bit (MSB)-first bit ordering."""
    positions = compute_bit_positions(
        item,
        bit_size=snapshot.bit_size,
        hash_count=snapshot.hash_count,
        salt=snapshot.salt,
    )
    for pos in positions:
        byte_idx = pos // 8
        mask = 1 << (7 - (pos % 8))
        if (snapshot.bitset[byte_idx] & mask) == 0:
            return False
    return True


def parse_bloom_snapshot(
    payload: Mapping[str, Any], *, fetched_at: float
) -> CachedBloomSnapshot:
    """Parse and validate a Bloom Filter snapshot from a JavaScript Object Notation (JSON) payload."""
    if (
        isinstance(fetched_at, bool)
        or not isinstance(fetched_at, (int, float))
        or not math.isfinite(float(fetched_at))
        or float(fetched_at) < 0.0
    ):
        raise ValueError("fetched_at must be a finite non-negative number.")

    match payload:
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
            and version >= 0
        ):
            _validate_bloom_params(bit_size, hash_count, salt)
            try:
                raw_bits = base64.b64decode(bitset_b64.encode("ascii"), validate=True)
            except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
                raise ValueError("Invalid base64 encoding in bitset_b64.") from exc

            expected_bytes = bit_size // 8
            if len(raw_bits) != expected_bytes:
                raise ValueError(
                    f"bitset length {len(raw_bits)} != expected {expected_bytes}."
                )
            return CachedBloomSnapshot(
                version=version,
                bit_size=bit_size,
                hash_count=hash_count,
                salt=salt,
                bitset_b64=bitset_b64,
                bitset=raw_bits,
                fetched_at=float(fetched_at),
            )
        case _:
            raise ValueError("Invalid Bloom Filter snapshot payload.")


def parse_cached_snapshot(raw: bytes | str) -> CachedBloomSnapshot | None:
    """Decode a cached snapshot from Redis, or return None if invalid."""
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        decoded = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
        return None

    match decoded:
        case {"fetched_at": int() | float() as fetched_at, **_rest} if not isinstance(
            fetched_at, bool
        ) and math.isfinite(float(fetched_at)):
            try:
                return parse_bloom_snapshot(decoded, fetched_at=float(fetched_at))
            except ValueError:
                return None
        case _:
            return None


def _build_internal_headers(
    internal_service_token: str, request_id: str | None
) -> dict[str, str]:
    """Build headers for internal service requests."""
    headers = {INTERNAL_TOKEN_HEADER: internal_service_token}
    if request_id:
        headers[REQUEST_ID_HEADER] = request_id
    return headers


class RegistrationBloomClient:
    """Hypertext Transfer Protocol Secure (HTTPS) client for Registration's Bloom Filter and credential checks."""

    def __init__(
        self,
        settings: Settings,
        redis_client: Redis,
        *,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """Initialize the client with service configuration, Redis cache, and optional Hypertext Transfer Protocol (HTTP) client and clock."""
        self._settings = settings
        self._redis = redis_client
        self._client = http_client
        self._owns_client = http_client is None
        self._clock = clock
        self._refresh_lock = asyncio.Lock()
        self._last_refresh_seq = 0

    def _get_http_client(self) -> httpx.AsyncClient:
        """Create the Hypertext Transfer Protocol Secure (HTTPS) client lazily using the internal Certificate Authority (CA) bundle."""
        if self._client is None:
            ssl_ctx = ssl.create_default_context(
                cafile=str(self._settings.ca_cert_path)
            )
            self._client = httpx.AsyncClient(
                verify=ssl_ctx,
                timeout=self._settings.registration_timeout_seconds,
                limits=httpx.Limits(max_connections=200, max_keepalive_connections=50),
            )
            self._owns_client = True
        return self._client

    async def aclose(self) -> None:
        """Close the Hypertext Transfer Protocol (HTTP) client if this instance created it."""
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def get_cached_snapshot(self) -> CachedBloomSnapshot | None:
        """Fetch and decode the cached Bloom Filter snapshot from Redis."""
        raw = await self._redis.get(BF_CACHE_KEY)
        if raw is None:
            return None
        return parse_cached_snapshot(raw)

    async def _refresh_unlocked(
        self, *, request_id: str | None = None
    ) -> CachedBloomSnapshot:
        """Fetch the latest Bloom Filter snapshot from Registration and cache it in Redis."""
        client = self._get_http_client()
        url = f"{self._settings.registration_url}/internal/bloom-filter"
        headers = _build_internal_headers(
            self._settings.internal_service_token, request_id
        )
        try:
            response = await client.get(url, headers=headers)
        except httpx.RequestError as exc:
            logger.warning(
                "Registration Bloom Filter request failed (%s).",
                type(exc).__name__,
            )
            raise UpstreamServiceError(
                "Failed to fetch Bloom Filter from Registration."
            ) from exc

        try:
            payload: Any = response.json()
        except ValueError as exc:
            raise UpstreamServiceError(
                "Registration returned invalid JSON for Bloom Filter."
            ) from exc

        match (response.status_code, payload):
            case (200, Mapping() as mapping):
                try:
                    snapshot = parse_bloom_snapshot(mapping, fetched_at=self._clock())
                except ValueError as exc:
                    raise UpstreamServiceError(
                        "Registration returned malformed Bloom Filter payload."
                    ) from exc
            case (status_code, _):
                raise UpstreamServiceError(
                    f"Unexpected Bloom Filter status {status_code} from Registration."
                )

        await self._redis.set(BF_CACHE_KEY, json.dumps(snapshot.to_cache_dict()))
        self._last_refresh_seq += 1
        return snapshot

    async def refresh_bloom_filter(
        self, *, request_id: str | None = None
    ) -> CachedBloomSnapshot:
        """Refresh the cached Bloom Filter snapshot while holding the refresh lock."""
        async with self._refresh_lock:
            return await self._refresh_unlocked(request_id=request_id)

    async def warmup(self) -> CachedBloomSnapshot | None:
        """Attempt to populate the Bloom Filter cache at startup without blocking service boot."""
        try:
            return await self.refresh_bloom_filter()
        except UpstreamServiceError as exc:
            logger.warning("Initial Bloom Filter warmup skipped: %s", exc.message)
            return None

    async def might_contain_username(
        self,
        username: str,
        *,
        request_id: str | None = None,
    ) -> tuple[bool, bool, CachedBloomSnapshot]:
        """Check if a username may exist, refreshing stale or missed snapshots."""
        refreshed = False
        snapshot = await self.get_cached_snapshot()
        now = self._clock()

        # Refresh if missing or past its Time-To-Live (TTL), coalescing concurrent refreshes under the lock.
        if (
            snapshot is None
            or (now - snapshot.fetched_at) >= self._settings.bf_ttl_seconds
        ):
            seq_before_ttl = self._last_refresh_seq
            async with self._refresh_lock:
                latest = await self.get_cached_snapshot()
                now_locked = self._clock()
                is_stale = (
                    latest is None
                    or (now_locked - latest.fetched_at) >= self._settings.bf_ttl_seconds
                )
                if (
                    not is_stale
                    and latest is not None
                    and self._last_refresh_seq > seq_before_ttl
                ) or (not is_stale and latest is not None and snapshot is None):
                    snapshot = latest
                else:
                    snapshot = await self._refresh_unlocked(request_id=request_id)
                    refreshed = True

        assert snapshot is not None
        if bloom_might_contain(snapshot, username):
            return True, refreshed, snapshot

        if refreshed:
            return False, True, snapshot

        # On a cache miss, refresh once in case the user just registered.
        seq_before_miss = self._last_refresh_seq
        async with self._refresh_lock:
            if self._last_refresh_seq > seq_before_miss:
                latest = await self.get_cached_snapshot()
                if latest is not None:
                    snapshot = latest
                else:
                    snapshot = await self._refresh_unlocked(request_id=request_id)
                    refreshed = True
            else:
                snapshot = await self._refresh_unlocked(request_id=request_id)
                refreshed = True

        return bloom_might_contain(snapshot, username), refreshed, snapshot

    async def verify_credentials(
        self,
        *,
        username: str,
        password: str,
        request_id: str | None = None,
    ) -> VerifiedUser:
        """Verify a username and password against the Registration service."""
        client = self._get_http_client()
        url = f"{self._settings.registration_url}/internal/verify-credentials"
        headers = _build_internal_headers(
            self._settings.internal_service_token, request_id
        )
        try:
            response = await client.post(
                url,
                json={"username": username, "password": password},
                headers=headers,
            )
        except httpx.RequestError as exc:
            logger.warning(
                "Registration credential verification failed (%s).",
                type(exc).__name__,
            )
            raise UpstreamServiceError(
                "Failed to verify credentials with Registration."
            ) from exc

        try:
            payload: Any = response.json()
        except ValueError as exc:
            raise UpstreamServiceError(
                "Registration returned invalid JSON during verification."
            ) from exc

        match (response.status_code, payload):
            case (
                200,
                {"valid": True, "user_id": str(user_id), "username": str(uname)},
            ) if user_id.strip() and uname.strip():
                return VerifiedUser(user_id=user_id, username=uname)
            case (401, _):
                raise InvalidCredentialsError()
            case (status_code, _):
                raise UpstreamServiceError(
                    f"Unexpected response status {status_code} from Registration."
                )
