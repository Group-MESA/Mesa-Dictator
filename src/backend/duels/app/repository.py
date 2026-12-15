"""Encrypted Redis (Append-Only File (AOF)) and SQLite (Write-Ahead Logging (WAL)) storage for duel state, progress, and history."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

import aiosqlite
from redis import asyncio as aioredis

from .campaigns import MAX_CAMPAIGN_STAGE
from .security import decrypt_json_for_user, encrypt_json_for_user

logger = logging.getLogger(__name__)


def _utc_now_iso() -> str:
    """Return the current Coordinated Universal Time (UTC) timestamp in International Organization for Standardization (ISO) 8601 format."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _aad(table: str, user_id: str, record_id: str) -> bytes:
    """Build Additional Authenticated Data (AAD) binding ciphertext to table, user, and record."""
    return f"duels:{table}:{user_id}:{record_id}".encode()


class RedisStoreProtocol(Protocol):
    """Minimal asynchronous Redis interface."""

    async def ping(self) -> bool:
        """Check whether Redis is reachable."""
        ...

    async def get(self, key: str) -> str | None:
        """Fetch the string value stored under key, or None if absent."""
        ...

    async def set(self, key: str, value: str) -> None:
        """Store a string value under key."""
        ...

    async def delete(self, *keys: str) -> None:
        """Delete one or more keys from Redis."""
        ...

    async def close(self) -> None:
        """Close the Redis client connection."""
        ...


class AsyncRedisStore:
    """Asynchronous Redis client wrapper."""

    def __init__(self, redis_url: str) -> None:
        """Initialize the asynchronous Redis client from a connection Uniform Resource Locator (URL)."""
        self._client = aioredis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=2.0,
            socket_timeout=2.0,
        )

    async def ping(self) -> bool:
        """Return True if Redis responds to PING."""
        try:
            return bool(await self._client.ping())
        except Exception:
            return False

    async def get(self, key: str) -> str | None:
        """Fetch the string value stored under key from Redis."""
        return await self._client.get(key)

    async def set(self, key: str, value: str) -> None:
        """Store a string value under key in Redis."""
        await self._client.set(key, value)

    async def set_many(self, mapping: dict[str, str]) -> None:
        """Atomically write multiple key-value pairs via Redis multi-set (MSET)."""
        if mapping:
            await self._client.mset(mapping)

    async def delete(self, *keys: str) -> None:
        """Delete one or more keys from Redis when provided."""
        if keys:
            await self._client.delete(*keys)

    async def close(self) -> None:
        """Close the underlying asynchronous Redis client."""
        await self._client.aclose()


class DuelsRepository:
    """Stores encrypted duel state in Redis with a SQLite checkpoint fallback."""

    def __init__(
        self,
        *,
        sqlite_path: Path,
        master_key: bytes,
        redis_store: RedisStoreProtocol,
        read_pool_size: int = 4,
    ) -> None:
        """Configure the SQLite path, encryption master key, Redis store, and read pool size."""
        self._sqlite_path = sqlite_path
        self._master_key = master_key
        self._redis = redis_store
        self._read_pool_size = max(1, read_pool_size)
        self._conn: aiosqlite.Connection | None = None
        self._read_pool: asyncio.Queue[aiosqlite.Connection] | None = None
        self._read_conns: list[aiosqlite.Connection] = []
        self._write_lock = asyncio.Lock()

    async def initialize(self) -> None:
        """Open the SQLite database in Write-Ahead Logging (WAL) mode with a read pool and create tables if missing."""
        self._sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self._sqlite_path))
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode = WAL;")
        await self._conn.execute("PRAGMA synchronous = NORMAL;")
        await self._conn.execute("PRAGMA foreign_keys = ON;")
        await self._conn.execute("PRAGMA busy_timeout = 5000;")
        await self._conn.execute("PRAGMA temp_store = MEMORY;")
        await self._conn.execute("PRAGMA cache_size = -16000;")

        await self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS player_progress (
                user_id TEXT PRIMARY KEY,
                nonce BLOB NOT NULL,
                ciphertext BLOB NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS active_duels_checkpoint (
                user_id TEXT PRIMARY KEY,
                duel_id TEXT UNIQUE NOT NULL,
                nonce BLOB NOT NULL,
                ciphertext BLOB NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_active_duels_duel_id
                ON active_duels_checkpoint(duel_id);

            CREATE TABLE IF NOT EXISTS duel_history (
                duel_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                nonce BLOB NOT NULL,
                ciphertext BLOB NOT NULL,
                finished_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_duel_history_user_id
                ON duel_history(user_id, finished_at DESC);
            """
        )
        await self._conn.commit()

        if str(self._sqlite_path) != ":memory:":
            pool: asyncio.Queue[aiosqlite.Connection] = asyncio.Queue()
            for _ in range(self._read_pool_size):
                rconn = await aiosqlite.connect(str(self._sqlite_path))
                rconn.row_factory = aiosqlite.Row
                await rconn.execute("PRAGMA query_only = ON;")
                await rconn.execute("PRAGMA busy_timeout = 5000;")
                await rconn.execute("PRAGMA temp_store = MEMORY;")
                await rconn.execute("PRAGMA cache_size = -8000;")
                self._read_conns.append(rconn)
                pool.put_nowait(rconn)
            self._read_pool = pool

    async def close(self) -> None:
        """Close the SQLite read pool, write connection, and Redis client."""
        for rconn in self._read_conns:
            await rconn.close()
        self._read_conns.clear()
        self._read_pool = None
        if self._conn is not None:
            await self._conn.close()
            self._conn = None
        await self._redis.close()

    def _require_conn(self) -> aiosqlite.Connection:
        """Return the active SQLite write connection or raise if not initialized."""
        if self._conn is None:
            raise RuntimeError("DuelsRepository has not been initialized.")
        return self._conn

    @asynccontextmanager
    async def _read_conn(
        self, conn: aiosqlite.Connection | None = None
    ) -> AsyncIterator[aiosqlite.Connection]:
        """Yield a pooled read connection (or the provided write connection)."""
        if conn is not None:
            yield conn
            return
        if self._read_pool is None:
            yield self._require_conn()
            return
        rconn = await self._read_pool.get()
        try:
            yield rconn
        finally:
            self._read_pool.put_nowait(rconn)

    async def ping_db(self) -> bool:
        """Verify SQLite availability with a lightweight SELECT 1 query."""
        if self._conn is None:
            return False
        try:
            async with self._read_conn() as conn, conn.execute("SELECT 1") as cursor:
                return (await cursor.fetchone()) is not None
        except Exception:
            return False

    async def ping_redis(self) -> bool:
        """Verify Redis availability via PING."""
        return await self._redis.ping()

    async def get_progress(
        self, user_id: str, *, conn: aiosqlite.Connection | None = None
    ) -> dict[str, Any]:
        """Load campaign progress for a user (defaults to stage 1 unlocked)."""
        async with (
            self._read_conn(conn) as db_conn,
            db_conn.execute(
                "SELECT nonce, ciphertext FROM player_progress WHERE user_id = ?",
                (user_id,),
            ) as cursor,
        ):
            row = await cursor.fetchone()
        if row is None:
            return {"highest_unlocked_stage": 1, "completed_stages": []}
        doc = decrypt_json_for_user(
            self._master_key,
            user_id,
            bytes(row["nonce"]),
            bytes(row["ciphertext"]),
            aad=_aad("player_progress", user_id, user_id),
        )
        return {
            "highest_unlocked_stage": int(doc.get("highest_unlocked_stage", 1)),
            "completed_stages": list(doc.get("completed_stages", [])),
        }

    def _encode_redis_envelope(
        self, user_id: str, nonce: bytes, ciphertext: bytes
    ) -> str:
        """Serialize user identifier, Base64 nonce, and Base64 ciphertext for Redis storage."""
        return json.dumps(
            {
                "user_id": user_id,
                "nonce_b64": base64.b64encode(nonce).decode("ascii"),
                "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
            },
            separators=(",", ":"),
        )

    def _decode_redis_envelope(
        self, duel_id: str, raw: str
    ) -> tuple[str, dict[str, Any]] | None:
        """Parse a Redis envelope and decrypt the active duel state with Additional Authenticated Data (AAD)."""
        try:
            envelope = json.loads(raw)
        except ValueError:
            return None
        match envelope:
            case {
                "user_id": str(user_id),
                "nonce_b64": str(nonce_b64),
                "ciphertext_b64": str(ct_b64),
            }:
                nonce = base64.b64decode(nonce_b64.encode("ascii"))
                ciphertext = base64.b64decode(ct_b64.encode("ascii"))
                state = decrypt_json_for_user(
                    self._master_key,
                    user_id,
                    nonce,
                    ciphertext,
                    aad=_aad("active_duel", user_id, duel_id),
                )
                return user_id, state
            case _:
                return None

    async def _write_redis_active(
        self,
        *,
        user_id: str,
        duel_id: str,
        nonce: bytes,
        ciphertext: bytes,
    ) -> None:
        """Write the encrypted active duel envelope to Redis without failing if the SQLite checkpoint succeeded."""
        try:
            envelope = self._encode_redis_envelope(user_id, nonce, ciphertext)
            set_many = getattr(self._redis, "set_many", None)
            if callable(set_many):
                await set_many(
                    {
                        f"duel:{duel_id}": envelope,
                        f"active_duel:{user_id}": duel_id,
                    }
                )
            else:
                await self._redis.set(f"duel:{duel_id}", envelope)
                await self._redis.set(f"active_duel:{user_id}", duel_id)
        except Exception as exc:
            logger.warning(
                "Redis write failed (SQLite checkpoint intact): %s", type(exc).__name__
            )

    async def save_active_duel(self, state: dict[str, Any]) -> None:
        """Save the encrypted active duel to both SQLite checkpoint and Redis."""
        user_id = str(state["user_id"])
        duel_id = str(state["duel_id"])
        now_iso = _utc_now_iso()

        nonce, ciphertext = encrypt_json_for_user(
            self._master_key,
            user_id,
            state,
            aad=_aad("active_duel", user_id, duel_id),
        )

        async with self._write_lock:
            conn = self._require_conn()
            await conn.execute(
                """
                INSERT INTO active_duels_checkpoint (user_id, duel_id, nonce, ciphertext, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    duel_id = excluded.duel_id,
                    nonce = excluded.nonce,
                    ciphertext = excluded.ciphertext,
                    updated_at = excluded.updated_at
                """,
                (user_id, duel_id, nonce, ciphertext, now_iso),
            )
            await conn.commit()

        await self._write_redis_active(
            user_id=user_id,
            duel_id=duel_id,
            nonce=nonce,
            ciphertext=ciphertext,
        )

    async def get_active_duel_for_user(self, user_id: str) -> dict[str, Any] | None:
        """Load active duel from Redis, falling back to the SQLite checkpoint."""
        try:
            duel_id = await self._redis.get(f"active_duel:{user_id}")
            if duel_id:
                raw = await self._redis.get(f"duel:{duel_id}")
                if raw:
                    decoded = self._decode_redis_envelope(duel_id, raw)
                    if decoded is not None and decoded[0] == user_id:
                        return decoded[1]
        except Exception as exc:
            logger.warning(
                "Redis read failed; falling back to SQLite checkpoint: %s",
                type(exc).__name__,
            )

        # Crash recovery: reload from SQLite checkpoint and restore Redis.
        async with (
            self._read_conn() as conn,
            conn.execute(
                "SELECT duel_id, nonce, ciphertext FROM active_duels_checkpoint WHERE user_id = ?",
                (user_id,),
            ) as cursor,
        ):
            row = await cursor.fetchone()
        if row is None:
            return None

        duel_id = str(row["duel_id"])
        nonce = bytes(row["nonce"])
        ciphertext = bytes(row["ciphertext"])
        state = decrypt_json_for_user(
            self._master_key,
            user_id,
            nonce,
            ciphertext,
            aad=_aad("active_duel", user_id, duel_id),
        )
        await self._write_redis_active(
            user_id=user_id,
            duel_id=duel_id,
            nonce=nonce,
            ciphertext=ciphertext,
        )
        return state

    async def get_duel_by_id(
        self,
        duel_id: str,
    ) -> tuple[Literal["active", "history"], str, dict[str, Any]] | None:
        """Find a duel by identifier across Redis, the SQLite checkpoint, or SQLite history."""
        try:
            raw = await self._redis.get(f"duel:{duel_id}")
            if raw:
                decoded = self._decode_redis_envelope(duel_id, raw)
                if decoded is not None:
                    return "active", decoded[0], decoded[1]
        except Exception as exc:
            logger.warning(
                "Redis lookup failed for duel %s: %s", duel_id, type(exc).__name__
            )

        async with self._read_conn() as conn:
            async with conn.execute(
                "SELECT user_id, nonce, ciphertext FROM active_duels_checkpoint WHERE duel_id = ?",
                (duel_id,),
            ) as cursor:
                row = await cursor.fetchone()
            if row is None:
                async with conn.execute(
                    "SELECT user_id, nonce, ciphertext FROM duel_history WHERE duel_id = ?",
                    (duel_id,),
                ) as cursor:
                    hrow = await cursor.fetchone()
            else:
                hrow = None

        if row is not None:
            owner_id = str(row["user_id"])
            nonce = bytes(row["nonce"])
            ciphertext = bytes(row["ciphertext"])
            state = decrypt_json_for_user(
                self._master_key,
                owner_id,
                nonce,
                ciphertext,
                aad=_aad("active_duel", owner_id, duel_id),
            )
            await self._write_redis_active(
                user_id=owner_id,
                duel_id=duel_id,
                nonce=nonce,
                ciphertext=ciphertext,
            )
            return "active", owner_id, state

        if hrow is not None:
            owner_id = str(hrow["user_id"])
            history_doc = decrypt_json_for_user(
                self._master_key,
                owner_id,
                bytes(hrow["nonce"]),
                bytes(hrow["ciphertext"]),
                aad=_aad("duel_history", owner_id, duel_id),
            )
            return "history", owner_id, history_doc

        return None

    async def finalize_duel(
        self,
        *,
        state: dict[str, Any],
        history_record: dict[str, Any],
    ) -> None:
        """Commit duel history and stage progress in one SQLite transaction, then clear active state."""
        user_id = str(state["user_id"])
        duel_id = str(state["duel_id"])
        finished_at = str(history_record["finished_at"])

        async with self._write_lock:
            conn = self._require_conn()

            progress = await self.get_progress(user_id, conn=conn)
            highest = int(progress["highest_unlocked_stage"])
            completed = {int(s) for s in progress["completed_stages"]}

            if state.get("outcome") == "win":
                stage_num = int(state["stage_number"])
                completed.add(stage_num)
                if stage_num == highest and highest < MAX_CAMPAIGN_STAGE:
                    highest = stage_num + 1

            progress_doc = {
                "highest_unlocked_stage": highest,
                "completed_stages": sorted(completed),
                "updated_at": finished_at,
            }
            p_nonce, p_ct = encrypt_json_for_user(
                self._master_key,
                user_id,
                progress_doc,
                aad=_aad("player_progress", user_id, user_id),
            )
            h_nonce, h_ct = encrypt_json_for_user(
                self._master_key,
                user_id,
                history_record,
                aad=_aad("duel_history", user_id, duel_id),
            )

            try:
                await conn.execute(
                    """
                    INSERT INTO duel_history (duel_id, user_id, nonce, ciphertext, finished_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (duel_id, user_id, h_nonce, h_ct, finished_at),
                )
                await conn.execute(
                    """
                    INSERT INTO player_progress (user_id, nonce, ciphertext, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        nonce = excluded.nonce,
                        ciphertext = excluded.ciphertext,
                        updated_at = excluded.updated_at
                    """,
                    (user_id, p_nonce, p_ct, finished_at),
                )
                await conn.execute(
                    "DELETE FROM active_duels_checkpoint WHERE user_id = ?",
                    (user_id,),
                )
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise

        try:
            await self._redis.delete(f"active_duel:{user_id}", f"duel:{duel_id}")
        except Exception as exc:
            logger.warning(
                "Redis cleanup failed after duel finalization: %s", type(exc).__name__
            )

    async def list_history(
        self, user_id: str, *, limit: int = 50
    ) -> list[dict[str, Any]]:
        """List completed duels for a user, newest first, bounded by limit."""
        async with (
            self._read_conn() as conn,
            conn.execute(
                "SELECT duel_id, nonce, ciphertext FROM duel_history WHERE user_id = ? ORDER BY finished_at DESC, rowid DESC LIMIT ?",
                (user_id, limit),
            ) as cursor,
        ):
            rows = await cursor.fetchall()

        records: list[dict[str, Any]] = []
        for row in rows:
            duel_id = str(row["duel_id"])
            records.append(
                decrypt_json_for_user(
                    self._master_key,
                    user_id,
                    bytes(row["nonce"]),
                    bytes(row["ciphertext"]),
                    aad=_aad("duel_history", user_id, duel_id),
                )
            )
        return records

    async def get_history_record(
        self, duel_id: str
    ) -> tuple[str, dict[str, Any]] | None:
        """Load a single completed duel and its owner user_id."""
        async with (
            self._read_conn() as conn,
            conn.execute(
                "SELECT user_id, nonce, ciphertext FROM duel_history WHERE duel_id = ?",
                (duel_id,),
            ) as cursor,
        ):
            row = await cursor.fetchone()
        if row is None:
            return None
        owner_id = str(row["user_id"])
        doc = decrypt_json_for_user(
            self._master_key,
            owner_id,
            bytes(row["nonce"]),
            bytes(row["ciphertext"]),
            aad=_aad("duel_history", owner_id, duel_id),
        )
        return owner_id, doc
