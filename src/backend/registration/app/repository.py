"""SQLite user persistence and Redis Bloom Filter synchronization repository."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

import aiosqlite
from redis.asyncio import Redis

from .bloom import BloomFilter, BloomFilterSnapshot, compute_bit_positions
from .config import Settings
from .security import EncryptedUserArtifacts, StoredUserCrypto

BF_BITSET_KEY = "bf:bitset"
BF_VERSION_KEY = "bf:version"
BF_META_KEY = "bf:meta"

_CREATE_USERS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    kdf_salt BLOB NOT NULL,
    wrapped_dek BLOB NOT NULL,
    dek_nonce BLOB NOT NULL,
    email_ct BLOB,
    email_nonce BLOB,
    created_at TEXT NOT NULL
);
"""
_SELECT_ALL_USERNAMES_SQL = "SELECT username FROM users ORDER BY rowid ASC"
_INSERT_USER_SQL = """
INSERT INTO users (
    user_id,
    username,
    password_hash,
    kdf_salt,
    wrapped_dek,
    dek_nonce,
    email_ct,
    email_nonce,
    created_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
_SELECT_USER_CRYPTO_SQL = """
SELECT
    user_id,
    username,
    password_hash,
    kdf_salt,
    wrapped_dek,
    dek_nonce,
    email_ct,
    email_nonce
FROM users
WHERE username = ?
"""


class UsernameAlreadyExistsError(Exception):
    """Raised when a username is already taken."""

    code: str = "USERNAME_ALREADY_EXISTS"
    status_code: int = 409
    message: str = "Username already exists."

    def __init__(self, username: str) -> None:
        """Store the conflicting username and initialize the exception message."""
        self.username = username
        super().__init__(f"Username already exists: {username}")


@dataclass(frozen=True, slots=True)
class CreatedUserRecord:
    """Immutable summary of a newly persisted user account."""

    user_id: str
    username: str
    created_at: str


def _decode_int(raw: object) -> int | None:
    """Parse an integer value returned by Redis."""
    match raw:
        case bool():
            return None
        case int() as val:
            return val
        case bytes() as raw_bytes:
            try:
                return int(raw_bytes.decode("ascii").strip())
            except (UnicodeDecodeError, ValueError):
                return None
        case str() as raw_str:
            try:
                return int(raw_str.strip())
            except ValueError:
                return None
        case _:
            return None


def _decode_meta(raw: object) -> dict[str, object] | None:
    """Parse the JavaScript Object Notation (JSON) Bloom Filter metadata stored in Redis."""
    match raw:
        case bytes() as raw_bytes:
            try:
                loaded = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return None
        case str() as raw_str:
            try:
                loaded = json.loads(raw_str)
            except json.JSONDecodeError:
                return None
        case _:
            return None

    return loaded if isinstance(loaded, dict) else None


def _meta_matches(raw_meta: object, settings: Settings) -> bool:
    """Return True if the Redis Bloom Filter metadata matches the active service configuration."""
    meta = _decode_meta(raw_meta)
    match meta:
        case {
            "bit_size": int(bs),
            "hash_count": int(hc),
            "salt": str(salt),
        } if (
            not isinstance(bs, bool)
            and not isinstance(hc, bool)
            and bs == settings.bf_bit_size
            and hc == settings.bf_hash_count
            and salt == settings.bf_salt
        ):
            return True
        case _:
            return False


class RegistrationRepository:
    """Repository managing SQLite user records and the synchronized Redis Bloom Filter."""

    def __init__(self, settings: Settings, redis_client: Redis) -> None:
        """Initialize the repository with service configuration, a Redis client, and a Bloom Filter lock."""
        self._settings = settings
        self._redis = redis_client
        self._bf_lock = asyncio.Lock()

    @asynccontextmanager
    async def _connect_db(self) -> AsyncIterator[aiosqlite.Connection]:
        """Open a SQLite connection with Write-Ahead Logging (WAL) mode and foreign keys enabled."""
        self._settings.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self._settings.sqlite_path) as conn:
            await conn.execute("PRAGMA journal_mode=WAL;")
            await conn.execute("PRAGMA synchronous=NORMAL;")
            await conn.execute("PRAGMA foreign_keys=ON;")
            await conn.execute("PRAGMA busy_timeout=5000;")
            yield conn

    async def initialize(self) -> BloomFilterSnapshot:
        """Create the users table if missing and synchronize the Redis Bloom Filter from SQLite."""
        async with self._connect_db() as conn:
            await conn.execute(_CREATE_USERS_TABLE_SQL)
            await conn.commit()
        return await self.rebuild_bloom_filter()

    async def _fetch_all_usernames(self) -> list[str]:
        """Fetch all registered usernames from SQLite."""
        async with (
            self._connect_db() as conn,
            conn.execute(_SELECT_ALL_USERNAMES_SQL) as cursor,
        ):
            rows = await cursor.fetchall()
        return [str(row[0]) for row in rows]

    async def _rebuild_bloom_unlocked(self) -> BloomFilterSnapshot:
        """Rebuild the Redis Bloom Filter from SQLite while the caller holds the Bloom Filter lock."""
        usernames = await self._fetch_all_usernames()
        prev_version = _decode_int(await self._redis.get(BF_VERSION_KEY))
        next_version = (
            prev_version + 1 if prev_version is not None and prev_version >= 1 else 1
        )

        bf = BloomFilter(
            bit_size=self._settings.bf_bit_size,
            hash_count=self._settings.bf_hash_count,
            salt=self._settings.bf_salt,
            version=next_version,
        )
        bf.add_many(usernames)

        meta_bytes = json.dumps(
            {
                "bit_size": bf.bit_size,
                "hash_count": bf.hash_count,
                "salt": bf.salt,
            }
        ).encode("utf-8")

        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.set(BF_BITSET_KEY, bf.to_bytes())
            pipe.set(BF_VERSION_KEY, str(next_version).encode("ascii"))
            pipe.set(BF_META_KEY, meta_bytes)
            await pipe.execute()

        return bf.to_snapshot()

    async def rebuild_bloom_filter(self) -> BloomFilterSnapshot:
        """Rebuild the Redis Bloom Filter from SQLite under the repository lock."""
        async with self._bf_lock:
            return await self._rebuild_bloom_unlocked()

    async def create_user(
        self,
        *,
        username: str,
        artifacts: EncryptedUserArtifacts,
        created_at: str | None = None,
    ) -> CreatedUserRecord:
        """Insert a user record into SQLite and update the Redis Bloom Filter."""
        ts = created_at or datetime.now(UTC).isoformat().replace("+00:00", "Z")

        try:
            async with self._connect_db() as conn:
                await conn.execute(
                    _INSERT_USER_SQL,
                    (
                        artifacts.user_id,
                        username,
                        artifacts.password_hash,
                        artifacts.kdf_salt,
                        artifacts.wrapped_dek,
                        artifacts.dek_nonce,
                        artifacts.email_ct,
                        artifacts.email_nonce,
                        ts,
                    ),
                )
                await conn.commit()
        except aiosqlite.IntegrityError as exc:
            raise UsernameAlreadyExistsError(username) from exc

        expected_bytes = self._settings.bf_bit_size // 8
        async with self._bf_lock:
            current_len = await self._redis.strlen(BF_BITSET_KEY)
            raw_meta = await self._redis.get(BF_META_KEY)
            if current_len != expected_bytes or not _meta_matches(
                raw_meta, self._settings
            ):
                await self._rebuild_bloom_unlocked()
            else:
                positions = compute_bit_positions(
                    username,
                    bit_size=self._settings.bf_bit_size,
                    hash_count=self._settings.bf_hash_count,
                    salt=self._settings.bf_salt,
                )
                async with self._redis.pipeline(transaction=True) as pipe:
                    for pos in positions:
                        pipe.setbit(BF_BITSET_KEY, pos, 1)
                    pipe.incr(BF_VERSION_KEY)
                    await pipe.execute()

        return CreatedUserRecord(
            user_id=artifacts.user_id,
            username=username,
            created_at=ts,
        )

    async def get_user_crypto_by_username(
        self, username: str
    ) -> StoredUserCrypto | None:
        """Fetch stored authentication and cryptographic fields for a given username."""
        async with (
            self._connect_db() as conn,
            conn.execute(_SELECT_USER_CRYPTO_SQL, (username,)) as cursor,
        ):
            row = await cursor.fetchone()

        match row:
            case None:
                return None
            case (
                str(user_id),
                str(uname),
                str(password_hash),
                bytes(kdf_salt),
                bytes(wrapped_dek),
                bytes(dek_nonce),
                email_ct,
                email_nonce,
            ):
                return StoredUserCrypto(
                    user_id=user_id,
                    username=uname,
                    password_hash=password_hash,
                    kdf_salt=kdf_salt,
                    wrapped_dek=wrapped_dek,
                    dek_nonce=dek_nonce,
                    email_ct=bytes(email_ct) if email_ct is not None else None,
                    email_nonce=bytes(email_nonce) if email_nonce is not None else None,
                )
            case _:
                raise RuntimeError("Unexpected row structure loaded from users table.")

    async def get_bloom_snapshot(self) -> BloomFilterSnapshot:
        """Return the current Redis Bloom Filter snapshot, rebuilding it from SQLite if missing or stale."""
        expected_bytes = self._settings.bf_bit_size // 8
        async with self._bf_lock:
            raw_bitset, raw_version, raw_meta = await self._redis.mget(
                [BF_BITSET_KEY, BF_VERSION_KEY, BF_META_KEY]
            )
            version = _decode_int(raw_version)
            meta = _decode_meta(raw_meta)

            match (raw_bitset, version, meta):
                case (
                    bytes() as bitset,
                    int(ver),
                    {
                        "bit_size": int(bs),
                        "hash_count": int(hc),
                        "salt": str(salt),
                    },
                ) if (
                    ver >= 1
                    and not isinstance(bs, bool)
                    and not isinstance(hc, bool)
                    and len(bitset) == expected_bytes
                    and bs == self._settings.bf_bit_size
                    and hc == self._settings.bf_hash_count
                    and salt == self._settings.bf_salt
                ):
                    return BloomFilter(
                        bit_size=bs,
                        hash_count=hc,
                        salt=salt,
                        version=ver,
                        bitset=bitset,
                    ).to_snapshot()
                case _:
                    return await self._rebuild_bloom_unlocked()
