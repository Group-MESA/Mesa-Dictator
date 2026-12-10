"""Crash-safe encrypted persistence combining duels-redis (AOF) and SQLite (duels.db).

Every FSM transition is encrypted per-user (HKDF-SHA256 + AES-256-GCM) and written
to both `duels-redis` and `active_duels_checkpoint` in `duels.db`. If Redis loses
state or restarts, `duels` automatically recovers the exact FSM state from SQLite
and repopulates Redis (US-25).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

import aiosqlite
from redis import asyncio as aioredis

from .campaigns import MAX_CAMPAIGN_STAGE
from .security import decrypt_json_for_user, encrypt_json_for_user

logger = logging.getLogger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _aad(table: str, user_id: str, record_id: str) -> bytes:
    return f"duels:{table}:{user_id}:{record_id}".encode()


class RedisStoreProtocol(Protocol):
    """Minimal async Redis operations used for encrypted active duel storage."""

    async def ping(self) -> bool: ...

    async def get(self, key: str) -> str | None: ...

    async def set(self, key: str, value: str) -> None: ...

    async def delete(self, *keys: str) -> None: ...

    async def close(self) -> None: ...


class AsyncRedisStore:
    """Real Redis client targeting duels-redis (configured with AOF fsync always)."""

    def __init__(self, redis_url: str) -> None:
        self._client = aioredis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=2.0,
            socket_timeout=2.0,
        )

    async def ping(self) -> bool:
        try:
            return bool(await self._client.ping())
        except Exception:
            return False

    async def get(self, key: str) -> str | None:
        return await self._client.get(key)

    async def set(self, key: str, value: str) -> None:
        await self._client.set(key, value)

    async def delete(self, *keys: str) -> None:
        if keys:
            await self._client.delete(*keys)

    async def close(self) -> None:
        await self._client.aclose()


class DuelsRepository:
    """Dual Redis + SQLite repository with per-user AES-256-GCM encryption at rest."""

    def __init__(
        self,
        *,
        sqlite_path: Path,
        master_key: bytes,
        redis_store: RedisStoreProtocol,
    ) -> None:
        self._sqlite_path = sqlite_path
        self._master_key = master_key
        self._redis = redis_store
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    async def initialize(self) -> None:
        """Open SQLite WAL database and create encrypted tables."""
        self._sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self._sqlite_path))
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode = WAL;")
        await self._conn.execute("PRAGMA foreign_keys = ON;")
        await self._conn.execute("PRAGMA busy_timeout = 5000;")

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

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None
        await self._redis.close()

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("DuelsRepository has not been initialized.")
        return self._conn

    async def ping_db(self) -> bool:
        if self._conn is None:
            return False
        try:
            async with self._conn.execute("SELECT 1") as cursor:
                return (await cursor.fetchone()) is not None
        except Exception:
            return False

    async def ping_redis(self) -> bool:
        return await self._redis.ping()

    # ------------------------------------------------------------------
    # Campaign Progression
    # ------------------------------------------------------------------

    async def get_progress(self, user_id: str) -> dict[str, Any]:
        """Return decrypted campaign progression, defaulting to stage 1 unlocked."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT nonce, ciphertext FROM player_progress WHERE user_id = ?",
            (user_id,),
        ) as cursor:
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

    # ------------------------------------------------------------------
    # Crash-Safe Active Duel State (Redis + SQLite Checkpoint)
    # ------------------------------------------------------------------

    def _encode_redis_envelope(
        self, user_id: str, nonce: bytes, ciphertext: bytes
    ) -> str:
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
        try:
            envelope = self._encode_redis_envelope(user_id, nonce, ciphertext)
            await self._redis.set(f"duel:{duel_id}", envelope)
            await self._redis.set(f"active_duel:{user_id}", duel_id)
        except Exception as exc:
            logger.warning(
                "Redis write failed (SQLite checkpoint intact): %s", type(exc).__name__
            )

    async def save_active_duel(self, state: dict[str, Any]) -> None:
        """Atomically persist encrypted active duel to SQLite checkpoint and Redis."""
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
        """Read active duel from Redis; transparently recover from SQLite checkpoint on miss."""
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

        # Crash recovery path (US-25): load checkpoint from SQLite and repopulate Redis.
        conn = self._require_conn()
        async with conn.execute(
            "SELECT duel_id, nonce, ciphertext FROM active_duels_checkpoint WHERE user_id = ?",
            (user_id,),
        ) as cursor:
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
        """Find a duel by ID across Redis, SQLite checkpoint, or SQLite history."""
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

        conn = self._require_conn()
        async with conn.execute(
            "SELECT user_id, nonce, ciphertext FROM active_duels_checkpoint WHERE duel_id = ?",
            (duel_id,),
        ) as cursor:
            row = await cursor.fetchone()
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

        async with conn.execute(
            "SELECT user_id, nonce, ciphertext FROM duel_history WHERE duel_id = ?",
            (duel_id,),
        ) as cursor:
            hrow = await cursor.fetchone()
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

    # ------------------------------------------------------------------
    # Finalization & Encrypted History (US-23, US-24)
    # ------------------------------------------------------------------

    async def finalize_duel(
        self,
        *,
        state: dict[str, Any],
        history_record: dict[str, Any],
    ) -> None:
        """Persist encrypted duel history, update progression on win, and clear active state."""
        user_id = str(state["user_id"])
        duel_id = str(state["duel_id"])
        finished_at = str(history_record["finished_at"])

        async with self._write_lock:
            conn = self._require_conn()

            progress = await self.get_progress(user_id)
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

    async def list_history(self, user_id: str) -> list[dict[str, Any]]:
        """List completed encounters for user_id, newest first (US-23)."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT duel_id, nonce, ciphertext FROM duel_history WHERE user_id = ? ORDER BY finished_at DESC, rowid DESC",
            (user_id,),
        ) as cursor:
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
        """Fetch a single completed duel record with its owner user_id (US-24)."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT user_id, nonce, ciphertext FROM duel_history WHERE duel_id = ?",
            (duel_id,),
        ) as cursor:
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
