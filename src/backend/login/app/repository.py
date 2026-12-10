"""Redis session and JWT revocation repository for the Login service."""

from __future__ import annotations

import json
from dataclasses import dataclass

from redis.asyncio import Redis

from .security import TokenClaims

SESSION_KEY_PREFIX = "session:"
REVOKED_KEY_PREFIX = "revoked:"


def _normalize_jti(jti: str) -> str:
    """Validate and normalize a JWT ID (jti) string."""
    if not isinstance(jti, str):
        raise ValueError("jti must be a string.")
    clean = jti.strip()
    if not clean:
        raise ValueError("jti cannot be empty.")
    return clean


def _session_key(jti: str) -> str:
    """Build Redis key for an active session record."""
    return f"{SESSION_KEY_PREFIX}{_normalize_jti(jti)}"


def _revoked_key(jti: str) -> str:
    """Build Redis key for a revoked JWT ID marker."""
    return f"{REVOKED_KEY_PREFIX}{_normalize_jti(jti)}"


@dataclass(frozen=True, slots=True)
class SessionRecord:
    """Serialized session payload stored under session:{jti} in login-redis."""

    user_id: str
    username: str
    jti: str
    expires_at: str
    active: bool = True

    def to_dict(self) -> dict[str, str | bool]:
        """Serialize session fields for Redis JSON storage."""
        return {
            "user_id": self.user_id,
            "username": self.username,
            "jti": self.jti,
            "expires_at": self.expires_at,
            "active": self.active,
        }

    @classmethod
    def from_json(cls, raw: bytes | str) -> SessionRecord | None:
        """Decode and validate a Redis session JSON blob via match/case."""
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
        """Serialize internal session state to JSON-compatible dict."""
        return {
            "jti": self.jti,
            "active": self.active,
            "revoked": self.revoked,
        }


class SessionRepository:
    """Manage active JWT sessions and jti revocation tombstones in login-redis."""

    def __init__(self, redis_client: Redis) -> None:
        self._redis = redis_client

    async def save_session(
        self, claims: TokenClaims, *, ttl_seconds: int
    ) -> SessionRecord:
        """Persist an active session record under session:{jti} with TTL."""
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
        """Fetch raw session:{jti} record if present and valid."""
        raw = await self._redis.get(_session_key(jti))
        if raw is None:
            return None
        return SessionRecord.from_json(raw)

    async def is_revoked(self, jti: str) -> bool:
        """Return True when revoked:{jti} marker is present in login-redis."""
        return bool(await self._redis.exists(_revoked_key(jti)))

    async def get_active_session(self, jti: str) -> SessionRecord | None:
        """Return active SessionRecord only if session:{jti} exists and is not revoked."""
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
        """Atomically mark revoked:{jti} with residual TTL and delete session:{jti}."""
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
        """Inspect whether a jti currently has an active or revoked marker."""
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
