"""Redis repository for active sessions and revoked JSON Web Token IDs (jti)."""

from __future__ import annotations

import json
from dataclasses import dataclass

from redis.asyncio import Redis

from .security import TokenClaims

SESSION_KEY_PREFIX = "session:"
REVOKED_KEY_PREFIX = "revoked:"


def _normalize_jti(jti: str) -> str:
    """Strip whitespace from and validate a JSON Web Token ID (jti)."""
    if not isinstance(jti, str):
        raise ValueError("jti must be a string.")
    clean = jti.strip()
    if not clean:
        raise ValueError("jti cannot be empty.")
    return clean


def _session_key(jti: str) -> str:
    """Build the Redis key for an active session record."""
    return f"{SESSION_KEY_PREFIX}{_normalize_jti(jti)}"


def _revoked_key(jti: str) -> str:
    """Build the Redis key for a revoked JSON Web Token ID (jti) marker."""
    return f"{REVOKED_KEY_PREFIX}{_normalize_jti(jti)}"


@dataclass(frozen=True, slots=True)
class SessionRecord:
    """Session payload stored under session:{jti} in Redis, keyed by JSON Web Token ID (jti)."""

    user_id: str
    username: str
    jti: str
    expires_at: str
    active: bool = True

    def to_dict(self) -> dict[str, str | bool]:
        """Convert session fields to a JavaScript Object Notation (JSON)-serializable dictionary."""
        return {
            "user_id": self.user_id,
            "username": self.username,
            "jti": self.jti,
            "expires_at": self.expires_at,
            "active": self.active,
        }

    @classmethod
    def from_json(cls, raw: bytes | str) -> SessionRecord | None:
        """Parse a session JavaScript Object Notation (JSON) record from Redis, or return None if invalid."""
        try:
            text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            decoded = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
            return None

        match decoded:
            case {
                "user_id": str(user_id),
                "username": str(username),
                "jti": str(jti),
                "expires_at": str(expires_at),
                "active": bool(active),
            } if (
                user_id.strip()
                and username.strip()
                and jti.strip()
                and expires_at.strip()
            ):
                return cls(
                    user_id=user_id.strip(),
                    username=username.strip(),
                    jti=jti.strip(),
                    expires_at=expires_at.strip(),
                    active=active,
                )
            case _:
                return None


@dataclass(frozen=True, slots=True)
class InternalSessionState:
    """Session status returned by GET /internal/sessions/{jti}."""

    jti: str
    active: bool
    revoked: bool

    def to_dict(self) -> dict[str, str | bool]:
        """Convert the session state to a dictionary."""
        return {
            "jti": self.jti,
            "active": self.active,
            "revoked": self.revoked,
        }


class SessionRepository:
    """Repository storing active JSON Web Token (JWT) sessions and revocation markers in Redis."""

    def __init__(self, redis_client: Redis) -> None:
        """Initialize the session repository with an asynchronous Redis client."""
        self._redis = redis_client

    async def save_session(
        self, claims: TokenClaims, *, ttl_seconds: int
    ) -> SessionRecord:
        """Save an active session under session:{jti} with a Time-To-Live (TTL) in seconds."""
        if isinstance(ttl_seconds, bool) or ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be a positive integer.")

        clean_jti = _normalize_jti(claims.jti)
        record = SessionRecord(
            user_id=claims.user_id,
            username=claims.username,
            jti=clean_jti,
            expires_at=claims.expires_at,
            active=True,
        )
        await self._redis.set(
            f"{SESSION_KEY_PREFIX}{clean_jti}",
            json.dumps(record.to_dict()),
            ex=ttl_seconds,
        )
        return record

    async def get_session(self, jti: str) -> SessionRecord | None:
        """Load a session record from Redis by JSON Web Token ID (jti)."""
        raw = await self._redis.get(_session_key(jti))
        if raw is None:
            return None
        return SessionRecord.from_json(raw)

    async def is_revoked(self, jti: str) -> bool:
        """Check whether a revoked:{jti} revocation marker exists in Redis."""
        return bool(await self._redis.exists(_revoked_key(jti)))

    async def get_active_session(self, jti: str) -> SessionRecord | None:
        """Return the session only if it exists, is active, and is not revoked."""
        clean_jti = _normalize_jti(jti)
        sess_key = f"{SESSION_KEY_PREFIX}{clean_jti}"
        rev_key = f"{REVOKED_KEY_PREFIX}{clean_jti}"

        async with self._redis.pipeline(transaction=False) as pipe:
            pipe.get(sess_key)
            pipe.exists(rev_key)
            raw_session, revoked_count = await pipe.execute()

        if bool(revoked_count) or raw_session is None:
            return None

        record = SessionRecord.from_json(raw_session)
        if record is None or not record.active:
            return None
        return record

    async def revoke_session(self, jti: str, *, remaining_ttl: int) -> None:
        """Mark a JSON Web Token ID (jti) as revoked for its remaining Time-To-Live (TTL) and delete the active session."""
        if isinstance(remaining_ttl, bool):
            raise ValueError("remaining_ttl must be an integer.")

        clean_jti = _normalize_jti(jti)
        effective_ttl = max(1, int(remaining_ttl))
        sess_key = f"{SESSION_KEY_PREFIX}{clean_jti}"
        rev_key = f"{REVOKED_KEY_PREFIX}{clean_jti}"

        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.set(rev_key, "1", ex=effective_ttl)
            pipe.delete(sess_key)
            await pipe.execute()

    async def get_internal_status(self, jti: str) -> InternalSessionState:
        """Check whether a JSON Web Token ID (jti) is currently active or revoked in Redis."""
        clean_jti = _normalize_jti(jti)
        sess_key = f"{SESSION_KEY_PREFIX}{clean_jti}"
        rev_key = f"{REVOKED_KEY_PREFIX}{clean_jti}"

        async with self._redis.pipeline(transaction=False) as pipe:
            pipe.exists(sess_key)
            pipe.exists(rev_key)
            sess_count, rev_count = await pipe.execute()

        revoked = bool(rev_count)
        active = bool(sess_count) and not revoked
        return InternalSessionState(jti=clean_jti, active=active, revoked=revoked)
