"""Encrypted SQLite storage and avatar file repository for Cards & Team."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from .security import AppError, decrypt_json_for_user, encrypt_json_for_user


def _utc_now_iso() -> str:
    """Return the current Coordinated Universal Time (UTC) timestamp in ISO-8601 format with a trailing Z."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _aad(table: str, user_id: str, record_id: str) -> bytes:
    """Build Advanced Encryption Standard Galois/Counter Mode (AES-GCM) Additional Authenticated Data (AAD) binding the table name, user identifier, and record identifier."""
    return f"cards_team:{table}:{user_id}:{record_id}".encode()


class CardsTeamRepository:
    """Asynchronous SQLite repository storing per-user Advanced Encryption Standard 256-bit Galois/Counter Mode (AES-256-GCM) encrypted records."""

    def __init__(
        self,
        *,
        sqlite_path: Path,
        avatars_dir: Path,
        master_key: bytes,
        read_pool_size: int = 4,
    ) -> None:
        """Configure SQLite paths, avatar storage directory, encryption master key, and read pool size."""
        self._sqlite_path = sqlite_path
        self._avatars_dir = avatars_dir
        self._master_key = master_key
        self._read_pool_size = max(1, read_pool_size)
        self._conn: aiosqlite.Connection | None = None
        self._read_pool: asyncio.Queue[aiosqlite.Connection] | None = None
        self._read_conns: list[aiosqlite.Connection] = []
        self._write_lock = asyncio.Lock()

    async def initialize(self) -> None:
        """Open SQLite in Write-Ahead Logging (WAL) mode, create tables if needed, and populate the read-only connection pool."""
        self._sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self._avatars_dir.mkdir(parents=True, exist_ok=True)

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
            CREATE TABLE IF NOT EXISTS players (
                user_id TEXT PRIMARY KEY,
                nonce BLOB NOT NULL,
                ciphertext BLOB NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS owned_cards (
                instance_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                nonce BLOB NOT NULL,
                ciphertext BLOB NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES players(user_id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_owned_cards_user_id
                ON owned_cards(user_id, created_at);

            CREATE TABLE IF NOT EXISTS teams (
                user_id TEXT PRIMARY KEY,
                nonce BLOB NOT NULL,
                ciphertext BLOB NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES players(user_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS processed_rewards (
                duel_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                nonce BLOB NOT NULL,
                ciphertext BLOB NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES players(user_id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_processed_rewards_user_id
                ON processed_rewards(user_id);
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
        """Close the SQLite read-only connection pool and the primary write connection."""
        for rconn in self._read_conns:
            await rconn.close()
        self._read_conns.clear()
        self._read_pool = None
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    def _require_conn(self) -> aiosqlite.Connection:
        """Return the active SQLite write connection or raise if uninitialized."""
        if self._conn is None:
            raise RuntimeError("CardsTeamRepository has not been initialized.")
        return self._conn

    @asynccontextmanager
    async def _read_conn(
        self, conn: aiosqlite.Connection | None = None
    ) -> AsyncIterator[aiosqlite.Connection]:
        """Yield a pooled read-only connection, or the provided write connection when inside a transaction."""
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

    async def ping(self) -> bool:
        """Check whether the SQLite connection is responsive."""
        if self._conn is None:
            return False
        try:
            async with self._read_conn() as conn, conn.execute("SELECT 1") as cursor:
                row = await cursor.fetchone()
                return row is not None
        except Exception:
            return False

    async def get_player(
        self, user_id: str, *, conn: aiosqlite.Connection | None = None
    ) -> dict[str, Any] | None:
        """Fetch and decrypt a player's profile, or return None."""
        async with (
            self._read_conn(conn) as db_conn,
            db_conn.execute(
                "SELECT nonce, ciphertext FROM players WHERE user_id = ?",
                (user_id,),
            ) as cursor,
        ):
            row = await cursor.fetchone()
        if row is None:
            return None
        return decrypt_json_for_user(
            self._master_key,
            user_id,
            bytes(row["nonce"]),
            bytes(row["ciphertext"]),
            aad=_aad("players", user_id, user_id),
        )

    async def list_owned_cards(self, user_id: str) -> list[dict[str, Any]]:
        """Return all decrypted cards owned by a player."""
        async with (
            self._read_conn() as db_conn,
            db_conn.execute(
                "SELECT instance_id, nonce, ciphertext FROM owned_cards WHERE user_id = ? ORDER BY created_at ASC, rowid ASC",
                (user_id,),
            ) as cursor,
        ):
            rows = await cursor.fetchall()

        cards: list[dict[str, Any]] = []
        for row in rows:
            instance_id = str(row["instance_id"])
            decrypted = decrypt_json_for_user(
                self._master_key,
                user_id,
                bytes(row["nonce"]),
                bytes(row["ciphertext"]),
                aad=_aad("owned_cards", user_id, instance_id),
            )
            decrypted["instance_id"] = instance_id
            cards.append(decrypted)
        return cards

    async def get_team(self, user_id: str) -> dict[str, Any] | None:
        """Fetch and decrypt a player's saved team, or return None."""
        async with (
            self._read_conn() as db_conn,
            db_conn.execute(
                "SELECT nonce, ciphertext FROM teams WHERE user_id = ?",
                (user_id,),
            ) as cursor,
        ):
            row = await cursor.fetchone()
        if row is None:
            return None
        return decrypt_json_for_user(
            self._master_key,
            user_id,
            bytes(row["nonce"]),
            bytes(row["ciphertext"]),
            aad=_aad("teams", user_id, user_id),
        )

    async def initialize_player_atomic(
        self,
        *,
        user_id: str,
        username: str | None,
        faction: str,
        starter_card_ids: list[str],
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Initialize a player profile and insert starter cards within a single atomic transaction."""
        async with self._write_lock:
            conn = self._require_conn()
            now_iso = _utc_now_iso()

            existing = await self.get_player(user_id, conn=conn)
            if existing is not None and existing.get("initialized") is True:
                raise AppError(
                    status_code=409,
                    code="ALREADY_INITIALIZED",
                    message="Player profile has already been initialized.",
                )

            # Keep avatar metadata if uploaded before initialization.
            player_doc: dict[str, Any] = {
                "user_id": user_id,
                "username": username
                or (existing.get("username") if existing else None),
                "initialized": True,
                "faction": faction,
                "avatar_filename": existing.get("avatar_filename")
                if existing
                else None,
                "avatar_content_type": existing.get("avatar_content_type")
                if existing
                else None,
                "avatar_size_bytes": existing.get("avatar_size_bytes")
                if existing
                else None,
                "avatar_updated_at": existing.get("avatar_updated_at")
                if existing
                else None,
                "stats": existing.get(
                    "stats",
                    {"total_encounters": 0, "wins": 0, "losses": 0, "escapes": 0},
                )
                if existing
                else {"total_encounters": 0, "wins": 0, "losses": 0, "escapes": 0},
                "created_at": existing.get("created_at", now_iso)
                if existing
                else now_iso,
                "initialized_at": now_iso,
                "updated_at": now_iso,
            }

            p_nonce, p_ct = encrypt_json_for_user(
                self._master_key,
                user_id,
                player_doc,
                aad=_aad("players", user_id, user_id),
            )

            starter_records: list[dict[str, Any]] = []
            try:
                await conn.execute(
                    """
                    INSERT INTO players (user_id, nonce, ciphertext, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        nonce = excluded.nonce,
                        ciphertext = excluded.ciphertext,
                        updated_at = excluded.updated_at
                    """,
                    (user_id, p_nonce, p_ct, now_iso),
                )

                for card_id in starter_card_ids:
                    instance_id = str(uuid.uuid4())
                    card_doc = {
                        "instance_id": instance_id,
                        "card_id": card_id,
                        "obtained_via": "starter",
                        "obtained_at": now_iso,
                    }
                    c_nonce, c_ct = encrypt_json_for_user(
                        self._master_key,
                        user_id,
                        card_doc,
                        aad=_aad("owned_cards", user_id, instance_id),
                    )
                    await conn.execute(
                        """
                        INSERT INTO owned_cards (instance_id, user_id, nonce, ciphertext, created_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (instance_id, user_id, c_nonce, c_ct, now_iso),
                    )
                    starter_records.append(card_doc)

                await conn.commit()
            except Exception:
                await conn.rollback()
                raise

            return player_doc, starter_records

    async def save_team(
        self, *, user_id: str, card_instance_ids: list[str]
    ) -> dict[str, Any]:
        """Encrypt and save a player's team."""
        async with self._write_lock:
            conn = self._require_conn()
            now_iso = _utc_now_iso()
            team_doc: dict[str, Any] = {
                "card_instance_ids": list(card_instance_ids),
                "updated_at": now_iso,
            }
            nonce, ciphertext = encrypt_json_for_user(
                self._master_key,
                user_id,
                team_doc,
                aad=_aad("teams", user_id, user_id),
            )
            await conn.execute(
                """
                INSERT INTO teams (user_id, nonce, ciphertext, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    nonce = excluded.nonce,
                    ciphertext = excluded.ciphertext,
                    updated_at = excluded.updated_at
                """,
                (user_id, nonce, ciphertext, now_iso),
            )
            await conn.commit()
            return team_doc

    async def save_avatar(
        self,
        *,
        user_id: str,
        username: str | None,
        data: bytes,
        content_type: str,
        extension: str,
    ) -> dict[str, Any]:
        """Save an avatar file with a random Universally Unique Identifier (UUID) filename and update player metadata."""
        async with self._write_lock:
            conn = self._require_conn()
            now_iso = _utc_now_iso()
            avatars_root = self._avatars_dir.resolve()
            avatars_root.mkdir(parents=True, exist_ok=True)

            new_filename = f"{uuid.uuid4()}{extension}"
            target_path = (avatars_root / new_filename).resolve()
            if not target_path.is_relative_to(avatars_root):
                raise AppError(
                    500, "INTERNAL_SERVER_ERROR", "Invalid avatar storage path."
                )

            existing = await self.get_player(user_id, conn=conn)
            old_filename = existing.get("avatar_filename") if existing else None

            target_path.write_bytes(data)

            player_doc: dict[str, Any] = {
                "user_id": user_id,
                "username": username
                or (existing.get("username") if existing else None),
                "initialized": bool(existing.get("initialized", False))
                if existing
                else False,
                "faction": existing.get("faction") if existing else None,
                "avatar_filename": new_filename,
                "avatar_content_type": content_type,
                "avatar_size_bytes": len(data),
                "avatar_updated_at": now_iso,
                "stats": existing.get(
                    "stats",
                    {"total_encounters": 0, "wins": 0, "losses": 0, "escapes": 0},
                )
                if existing
                else {"total_encounters": 0, "wins": 0, "losses": 0, "escapes": 0},
                "created_at": existing.get("created_at", now_iso)
                if existing
                else now_iso,
                "initialized_at": existing.get("initialized_at") if existing else None,
                "updated_at": now_iso,
            }

            nonce, ciphertext = encrypt_json_for_user(
                self._master_key,
                user_id,
                player_doc,
                aad=_aad("players", user_id, user_id),
            )

            try:
                await conn.execute(
                    """
                    INSERT INTO players (user_id, nonce, ciphertext, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        nonce = excluded.nonce,
                        ciphertext = excluded.ciphertext,
                        updated_at = excluded.updated_at
                    """,
                    (user_id, nonce, ciphertext, now_iso),
                )
                await conn.commit()
            except Exception:
                await conn.rollback()
                target_path.unlink(missing_ok=True)
                raise

            if (
                isinstance(old_filename, str)
                and old_filename
                and old_filename != new_filename
            ):
                old_path = (avatars_root / old_filename).resolve()
                if old_path.is_relative_to(avatars_root):
                    old_path.unlink(missing_ok=True)

            return {
                "filename": new_filename,
                "content_type": content_type,
                "size_bytes": len(data),
                "updated_at": now_iso,
            }

    def resolve_avatar_path(self, filename: str | None) -> Path | None:
        """Resolve a stored avatar path while blocking path traversal."""
        if not filename:
            return None
        avatars_root = self._avatars_dir.resolve()
        candidate = (avatars_root / filename).resolve()
        if not candidate.is_relative_to(avatars_root) or not candidate.is_file():
            return None
        return candidate

    async def apply_reward_atomic(
        self,
        *,
        user_id: str,
        duel_id: str,
        outcome: str,
        reward_card_id: str | None,
    ) -> tuple[bool, dict[str, Any], dict[str, Any] | None]:
        """Record a duel outcome, update statistics, and grant an optional reward card atomically (idempotent by duel_id)."""
        async with self._write_lock:
            conn = self._require_conn()
            now_iso = _utc_now_iso()

            player_doc = await self.get_player(user_id, conn=conn)
            if player_doc is None or not player_doc.get("initialized"):
                raise AppError(
                    status_code=404,
                    code="PLAYER_NOT_INITIALIZED",
                    message="Player profile does not exist or is not initialized.",
                )

            async with conn.execute(
                "SELECT user_id, nonce, ciphertext FROM processed_rewards WHERE duel_id = ?",
                (duel_id,),
            ) as cursor:
                existing_reward = await cursor.fetchone()

            if existing_reward is not None:
                if str(existing_reward["user_id"]) != user_id:
                    raise AppError(
                        status_code=409,
                        code="DUEL_ID_CONFLICT",
                        message="This duel_id was already processed for a different player.",
                    )
                prev_doc = decrypt_json_for_user(
                    self._master_key,
                    user_id,
                    bytes(existing_reward["nonce"]),
                    bytes(existing_reward["ciphertext"]),
                    aad=_aad("processed_rewards", user_id, duel_id),
                )
                prev_card: dict[str, Any] | None = None
                prev_instance_id = prev_doc.get("reward_instance_id")
                if isinstance(prev_instance_id, str) and prev_instance_id:
                    prev_card = await self._get_owned_card(user_id, prev_instance_id)
                return True, dict(player_doc["stats"]), prev_card

            stats = dict(
                player_doc.get(
                    "stats",
                    {"total_encounters": 0, "wins": 0, "losses": 0, "escapes": 0},
                )
            )
            stats["total_encounters"] = int(stats.get("total_encounters", 0)) + 1

            match outcome:
                case "win":
                    stats["wins"] = int(stats.get("wins", 0)) + 1
                case "loss":
                    stats["losses"] = int(stats.get("losses", 0)) + 1
                case "escaped":
                    stats["escapes"] = int(stats.get("escapes", 0)) + 1
                case _:
                    raise AppError(
                        422, "INVALID_OUTCOME", f"Unsupported duel outcome: {outcome}."
                    )

            player_doc["stats"] = stats
            player_doc["updated_at"] = now_iso

            reward_card_doc: dict[str, Any] | None = None
            reward_instance_id: str | None = None

            if outcome == "win" and reward_card_id is not None:
                reward_instance_id = str(uuid.uuid4())
                reward_card_doc = {
                    "instance_id": reward_instance_id,
                    "card_id": reward_card_id,
                    "obtained_via": f"reward:{duel_id}",
                    "obtained_at": now_iso,
                }

            processed_doc = {
                "duel_id": duel_id,
                "outcome": outcome,
                "reward_instance_id": reward_instance_id,
                "reward_card_id": reward_card_id,
                "processed_at": now_iso,
            }

            p_nonce, p_ct = encrypt_json_for_user(
                self._master_key,
                user_id,
                player_doc,
                aad=_aad("players", user_id, user_id),
            )
            r_nonce, r_ct = encrypt_json_for_user(
                self._master_key,
                user_id,
                processed_doc,
                aad=_aad("processed_rewards", user_id, duel_id),
            )

            try:
                await conn.execute(
                    """
                    UPDATE players
                    SET nonce = ?, ciphertext = ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (p_nonce, p_ct, now_iso, user_id),
                )

                if reward_card_doc is not None and reward_instance_id is not None:
                    c_nonce, c_ct = encrypt_json_for_user(
                        self._master_key,
                        user_id,
                        reward_card_doc,
                        aad=_aad("owned_cards", user_id, reward_instance_id),
                    )
                    await conn.execute(
                        """
                        INSERT INTO owned_cards (instance_id, user_id, nonce, ciphertext, created_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (reward_instance_id, user_id, c_nonce, c_ct, now_iso),
                    )

                await conn.execute(
                    """
                    INSERT INTO processed_rewards (duel_id, user_id, nonce, ciphertext, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (duel_id, user_id, r_nonce, r_ct, now_iso),
                )
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise

            return False, stats, reward_card_doc

    async def _get_owned_card(
        self, user_id: str, instance_id: str
    ) -> dict[str, Any] | None:
        """Fetch and decrypt a single owned card instance on the write connection."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT nonce, ciphertext FROM owned_cards WHERE instance_id = ? AND user_id = ?",
            (instance_id, user_id),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        decrypted = decrypt_json_for_user(
            self._master_key,
            user_id,
            bytes(row["nonce"]),
            bytes(row["ciphertext"]),
            aad=_aad("owned_cards", user_id, instance_id),
        )
        decrypted["instance_id"] = instance_id
        return decrypted
