"""Core gateway logic: acyclic routing, JSON Web Token (JWT) verification, rate limiting, and error formatting."""

from __future__ import annotations

import hmac
import math
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal

import jwt
from cryptography.hazmat.primitives import serialization

CARD_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
REQUEST_ID_PATTERN = re.compile(r"^[a-zA-Z0-9._-]{1,128}$")

HOP_BY_HOP_HEADERS = frozenset(
    {
        "host",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "content-length",
    }
)


class GatewayError(Exception):
    """Error raised by the gateway and formatted as a standard JavaScript Object Notation (JSON) error response."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Initialize a gateway error with status code, error code, message, and optional metadata."""
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        self.headers = dict(headers) if headers else {}


@dataclass(frozen=True, slots=True)
class VerifiedTokenClaims:
    """Claims extracted from a verified RSA Signature with SHA-256 (RS256) access token."""

    user_id: str
    jti: str
    username: str | None
    exp: int
    iat: int


@dataclass(frozen=True, slots=True)
class UpstreamRouteTarget:
    """Upstream service target for a gateway route."""

    service: Literal["registration", "login", "cards_team", "duels"]
    upstream_path: str
    requires_auth: bool
    rate_limited: bool = False
    is_binary_response: bool = False
    max_body_bytes: int | None = None


def build_error_payload(
    code: str,
    message: str,
    *,
    request_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a standard error response dictionary."""
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "request_id": request_id,
        }
    }


def _default_error_code(status_code: int) -> str:
    """Return a default machine-readable error code for a Hypertext Transfer Protocol (HTTP) status code."""
    match status_code:
        case 400:
            return "BAD_REQUEST"
        case 401:
            return "UNAUTHORIZED"
        case 403:
            return "FORBIDDEN"
        case 404:
            return "NOT_FOUND"
        case 405:
            return "METHOD_NOT_ALLOWED"
        case 409:
            return "CONFLICT"
        case 413:
            return "PAYLOAD_TOO_LARGE"
        case 415:
            return "UNSUPPORTED_MEDIA_TYPE"
        case 422:
            return "VALIDATION_ERROR"
        case 429:
            return "RATE_LIMIT_EXCEEDED"
        case 502:
            return "UPSTREAM_BAD_GATEWAY"
        case 503:
            return "SERVICE_UNAVAILABLE"
        case 504:
            return "UPSTREAM_TIMEOUT"
        case _:
            return "UPSTREAM_ERROR"


def normalize_upstream_error(
    status_code: int,
    payload: Any,
    *,
    request_id: str,
) -> dict[str, Any]:
    """Convert an upstream error payload into the standard gateway error format."""
    match payload:
        case {"error": {"code": str(code), "message": str(msg), **rest}} if (
            code.strip() and msg.strip()
        ):
            raw_details = rest.get("details")
            details = (
                raw_details
                if isinstance(raw_details, dict)
                else ({"value": raw_details} if raw_details is not None else None)
            )
            upstream_req_id = rest.get("request_id")
            effective_req_id = (
                upstream_req_id
                if isinstance(upstream_req_id, str) and upstream_req_id.strip()
                else request_id
            )
            return build_error_payload(
                code.strip(),
                msg.strip(),
                request_id=effective_req_id,
                details=details,
            )
        case {"detail": str(detail)} if detail.strip():
            return build_error_payload(
                _default_error_code(status_code),
                detail.strip(),
                request_id=request_id,
            )
        case {"detail": list(items)}:
            return build_error_payload(
                "VALIDATION_ERROR"
                if status_code == 422
                else _default_error_code(status_code),
                "Request validation failed.",
                request_id=request_id,
                details={"errors": items},
            )
        case {"detail": dict() as detail_map}:
            raw_code = detail_map.get("code")
            raw_msg = detail_map.get("message")
            code = (
                raw_code
                if isinstance(raw_code, str) and raw_code
                else _default_error_code(status_code)
            )
            msg = (
                raw_msg
                if isinstance(raw_msg, str) and raw_msg
                else f"Upstream service returned HTTP {status_code}."
            )
            return build_error_payload(
                code,
                msg,
                request_id=request_id,
                details=detail_map,
            )
        case _:
            return build_error_payload(
                _default_error_code(status_code),
                f"Upstream service returned HTTP {status_code}.",
                request_id=request_id,
            )


def verify_internal_token(provided_token: str | None, expected_token: str) -> bool:
    """Constant-time verification of X-Internal-Service-Token."""
    if not provided_token or not expected_token:
        return False
    return hmac.compare_digest(
        provided_token.encode("utf-8"),
        expected_token.encode("utf-8"),
    )


def extract_bearer_token(authorization_header: str | None) -> str:
    """Extract the raw JSON Web Token (JWT) from a Bearer Authorization header."""
    if not authorization_header or not authorization_header.strip():
        raise GatewayError(
            401,
            "MISSING_TOKEN",
            "Missing Authorization Bearer header.",
        )

    parts = authorization_header.strip().split()
    match parts:
        case [scheme, raw_token] if scheme.lower() == "bearer" and raw_token:
            return raw_token
        case _:
            raise GatewayError(
                401,
                "INVALID_AUTH_HEADER",
                "Authorization header must follow 'Bearer <token>' format.",
            )


@lru_cache(maxsize=16)
def _load_public_key_object(public_key_pem: str) -> Any:
    """Parse and cache a Rivest-Shamir-Adleman (RSA) Privacy-Enhanced Mail (PEM) public key using Least Recently Used (LRU) caching for fast RS256 verification."""
    return serialization.load_pem_public_key(public_key_pem.encode("utf-8"))


def decode_and_verify_jwt(raw_token: str, public_key_pem: str) -> VerifiedTokenClaims:
    """Verify an RSA Signature with SHA-256 (RS256) access JSON Web Token (JWT) signature, expiration, and required claims."""
    if not raw_token or not raw_token.strip():
        raise GatewayError(401, "INVALID_TOKEN", "Empty access token.")
    if not public_key_pem or not public_key_pem.strip():
        raise GatewayError(401, "INVALID_TOKEN", "JWT verification key is unavailable.")

    try:
        key_obj = _load_public_key_object(public_key_pem)
    except (ValueError, TypeError):
        key_obj = public_key_pem

    try:
        claims = jwt.decode(
            raw_token,
            key_obj,
            algorithms=["RS256"],
            options={"require": ["sub", "jti", "exp", "iat"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise GatewayError(401, "TOKEN_EXPIRED", "Access token has expired.") from exc
    except (jwt.PyJWTError, ValueError, TypeError) as exc:
        raise GatewayError(401, "INVALID_TOKEN", "Invalid access token.") from exc

    # Expect access token claims issued by the login service.
    match claims:
        case {
            "sub": str(user_id),
            "jti": str(jti),
            "token_type": "access",
            "exp": (int() | float()) as exp,
            "iat": (int() | float()) as iat,
        } if (
            user_id.strip()
            and jti.strip()
            and not isinstance(exp, bool)
            and not isinstance(iat, bool)
        ):
            raw_username = claims.get("username")
            username = (
                raw_username.strip()
                if isinstance(raw_username, str) and raw_username.strip()
                else None
            )
            return VerifiedTokenClaims(
                user_id=user_id.strip(),
                jti=jti.strip(),
                username=username,
                exp=int(exp),
                iat=int(iat),
            )
        case _:
            raise GatewayError(
                401,
                "INVALID_TOKEN",
                "Access token claims are missing, malformed, or have an invalid type.",
            )


def evaluate_session_status(
    status_code: int,
    payload: Any,
    *,
    expected_jti: str | None = None,
) -> None:
    """Check the login service session status response and fail closed on errors."""
    # Login returns 200 with {jti, active, revoked}; non-200 or JSON Web Token ID (jti) mismatch fails closed with 502.
    match (status_code, payload):
        case (200, {"active": bool(active), "revoked": bool(revoked), **rest}):
            match rest.get("jti"):
                case None:
                    pass
                case str(resp_jti) if resp_jti.strip() and (
                    expected_jti is None or resp_jti.strip() == expected_jti
                ):
                    pass
                case _:
                    raise GatewayError(
                        502,
                        "AUTH_UPSTREAM_ERROR",
                        "Invalid or mismatched jti in session verification response.",
                        details={"upstream_status": status_code},
                    )
            match (active, revoked):
                case (True, False):
                    return
                case _:
                    raise GatewayError(
                        401,
                        "SESSION_REVOKED",
                        "Session has been revoked or is no longer active.",
                    )
        case _:
            raise GatewayError(
                502,
                "AUTH_UPSTREAM_ERROR",
                "Unable to verify session revocation status with login service.",
                details={"upstream_status": status_code},
            )


class SlidingWindowRateLimiter:
    """In-memory per-Internet Protocol (IP) sliding-window rate limiter."""

    def __init__(
        self,
        max_requests: int = 200,
        window_seconds: int = 60,
        clock: Callable[[], float] = time.monotonic,
        max_buckets: int = 10_000,
    ) -> None:
        """Initialize the rate limiter with request cap, window duration, clock source, and bucket limit."""
        if max_requests <= 0:
            raise ValueError("max_requests must be greater than 0.")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be greater than 0.")
        if max_buckets <= 0:
            raise ValueError("max_buckets must be greater than 0.")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.max_buckets = max_buckets
        self._clock = clock
        self._buckets: dict[tuple[str, str], deque[float]] = {}
        self._lock = threading.Lock()

    def _prune_expired_locked(self, now: float) -> None:
        """Remove buckets with no timestamps inside the current window."""
        stale_keys = [
            bucket_key
            for bucket_key, dq in self._buckets.items()
            if not dq or (now - dq[-1]) >= self.window_seconds
        ]
        for stale_key in stale_keys:
            del self._buckets[stale_key]

    def check(self, client_ip: str, route_bucket: str = "auth") -> tuple[bool, int]:
        """Check whether a request is allowed; returns (allowed, retry_after_seconds)."""
        now = self._clock()
        key = (client_ip or "unknown", route_bucket)

        with self._lock:
            timestamps = self._buckets.get(key)
            if timestamps is None:
                if len(self._buckets) >= self.max_buckets:
                    self._prune_expired_locked(now)
                if len(self._buckets) >= self.max_buckets:
                    oldest_key = next(iter(self._buckets))
                    del self._buckets[oldest_key]
                timestamps = deque()
                self._buckets[key] = timestamps

            while timestamps and (now - timestamps[0]) >= self.window_seconds:
                timestamps.popleft()

            if len(timestamps) >= self.max_requests:
                oldest = timestamps[0]
                retry_after = max(1, math.ceil(self.window_seconds - (now - oldest)))
                return False, retry_after

            timestamps.append(now)
            return True, 0


class ActiveSessionCache:
    """Short Time-To-Live (TTL) in-memory cache of active session JSON Web Token IDs (jti) with instant logout eviction."""

    def __init__(
        self,
        ttl_seconds: float = 0.0,
        *,
        max_entries: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        """Initialize the session cache with Time-To-Live (TTL), maximum capacity, and clock sources."""
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self.max_entries = max(1, max_entries)
        self._clock = clock
        self._wall_clock = wall_clock
        self._entries: dict[str, float] = {}
        self._lock = threading.Lock()

    def is_active(self, jti: str) -> bool:
        """Return True if the JSON Web Token ID (jti) is cached and not yet expired."""
        if self.ttl_seconds <= 0.0 or not jti:
            return False
        now = self._clock()
        with self._lock:
            deadline = self._entries.get(jti)
            if deadline is None:
                return False
            if now >= deadline:
                self._entries.pop(jti, None)
                return False
            return True

    def mark_active(self, jti: str, *, token_exp: int) -> None:
        """Cache a JSON Web Token ID (jti) as active up to the shorter of ttl_seconds and remaining token lifetime."""
        if self.ttl_seconds <= 0.0 or not jti:
            return
        remaining = token_exp - self._wall_clock()
        if remaining <= 0:
            return
        deadline = self._clock() + min(self.ttl_seconds, remaining)
        with self._lock:
            if len(self._entries) >= self.max_entries and jti not in self._entries:
                now = self._clock()
                stale = [k for k, v in self._entries.items() if now >= v]
                for k in stale:
                    del self._entries[k]
                if len(self._entries) >= self.max_entries:
                    self._entries.pop(next(iter(self._entries)), None)
            self._entries[jti] = deadline

    def evict(self, jti: str | None) -> None:
        """Immediately remove a JSON Web Token ID (jti) from the cache, such as on logout or revocation."""
        if not jti:
            return
        with self._lock:
            self._entries.pop(jti, None)


def validate_card_id(card_id: str) -> str:
    """Validate card_id to block path traversal."""
    if (
        not isinstance(card_id, str)
        or ".." in card_id
        or "/" in card_id
        or "\\" in card_id
        or not CARD_ID_PATTERN.fullmatch(card_id)
    ):
        raise GatewayError(
            422,
            "INVALID_CARD_ID",
            "Invalid card_id path parameter.",
        )
    return card_id


def validate_duel_id(duel_id: str) -> str:
    """Validate duel_id as a Universally Unique Identifier (UUID) and return its canonical string form."""
    if (
        not isinstance(duel_id, str)
        or "/" in duel_id
        or "\\" in duel_id
        or ".." in duel_id
    ):
        raise GatewayError(
            422,
            "INVALID_DUEL_ID",
            "Invalid duel_id path parameter; expected a valid UUID.",
        )
    try:
        parsed = uuid.UUID(duel_id)
    except ValueError as exc:
        raise GatewayError(
            422,
            "INVALID_DUEL_ID",
            "Invalid duel_id path parameter; expected a valid UUID.",
        ) from exc
    return str(parsed)


def resolve_request_id(incoming_request_id: str | None) -> str:
    """Reuse a valid X-Request-ID header or generate a new Universally Unique Identifier (UUID)."""
    if isinstance(incoming_request_id, str):
        candidate = incoming_request_id.strip()
        if REQUEST_ID_PATTERN.fullmatch(candidate):
            return candidate
    return str(uuid.uuid4())


def _is_safe_ascii_header(name: str, value: str) -> bool:
    """Check that header name and value contain safe printable American Standard Code for Information Interchange (ASCII) characters."""
    if not name or not name.isascii() or not value.isascii():
        return False
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in name):
        return False
    return not any((ord(ch) < 0x20 and ch != "\t") or ord(ch) == 0x7F for ch in value)


def sanitize_forward_headers(
    incoming_headers: Mapping[str, str],
    *,
    request_id: str,
) -> dict[str, str]:
    """Strip hop-by-hop, non-ASCII, and x-internal-* headers before forwarding."""
    connection_tokens: set[str] = set()
    for raw_name, raw_val in incoming_headers.items():
        if raw_name.lower() == "connection":
            for item in raw_val.split(","):
                cleaned = item.strip().lower()
                if cleaned:
                    connection_tokens.add(cleaned)

    forwarded: dict[str, str] = {}
    for raw_name, raw_val in incoming_headers.items():
        lower_name = raw_name.lower()
        if lower_name in HOP_BY_HOP_HEADERS or lower_name in connection_tokens:
            continue
        if lower_name.startswith("x-internal-"):
            continue
        if lower_name == "x-request-id":
            continue
        if not _is_safe_ascii_header(raw_name, raw_val):
            continue
        forwarded[raw_name] = raw_val

    forwarded["X-Request-ID"] = request_id
    return forwarded


def resolve_gateway_route(
    method: str,
    path: str,
    *,
    max_avatar_bytes: int = 2_621_440,
) -> UpstreamRouteTarget:
    """Map a public /api/v1/* request along the Directed Acyclic Graph (DAG) to its upstream service and path."""
    clean_path = path.split("?", 1)[0]
    segments = [segment for segment in clean_path.strip("/").split("/") if segment]
    normalized_method = method.upper()

    match (normalized_method, segments):
        # Authentication -> registration and login
        case ("POST", ["api", "v1", "auth", "register"]):
            return UpstreamRouteTarget(
                service="registration",
                upstream_path="/register",
                requires_auth=False,
                rate_limited=True,
            )
        case ("POST", ["api", "v1", "auth", "token"]):
            return UpstreamRouteTarget(
                service="login",
                upstream_path="/token",
                requires_auth=False,
                rate_limited=True,
            )
        case ("POST", ["api", "v1", "auth", "logout"]):
            return UpstreamRouteTarget(
                service="login",
                upstream_path="/logout",
                requires_auth=True,
            )
        case ("GET", ["api", "v1", "auth", "session"]):
            return UpstreamRouteTarget(
                service="login",
                upstream_path="/session",
                requires_auth=True,
            )

        # Player and Avatar -> cards_team
        case ("POST", ["api", "v1", "player", "initialize"]):
            return UpstreamRouteTarget(
                service="cards_team",
                upstream_path="/player/initialize",
                requires_auth=True,
            )
        case ("GET", ["api", "v1", "player", "profile"]):
            return UpstreamRouteTarget(
                service="cards_team",
                upstream_path="/player/profile",
                requires_auth=True,
            )
        case ("PUT", ["api", "v1", "player", "avatar"]):
            return UpstreamRouteTarget(
                service="cards_team",
                upstream_path="/player/avatar",
                requires_auth=True,
                max_body_bytes=max_avatar_bytes,
            )
        case ("GET", ["api", "v1", "player", "avatar"]):
            return UpstreamRouteTarget(
                service="cards_team",
                upstream_path="/player/avatar",
                requires_auth=True,
                is_binary_response=True,
            )

        # Public Card Catalog -> cards_team
        case ("GET", ["api", "v1", "cards"]):
            return UpstreamRouteTarget(
                service="cards_team",
                upstream_path="/cards",
                requires_auth=False,
            )
        case ("GET", ["api", "v1", "cards", card_id]):
            safe_card_id = validate_card_id(card_id)
            return UpstreamRouteTarget(
                service="cards_team",
                upstream_path=f"/cards/{safe_card_id}",
                requires_auth=False,
            )
        case ("GET", ["api", "v1", "cards", card_id, "image"]):
            safe_card_id = validate_card_id(card_id)
            return UpstreamRouteTarget(
                service="cards_team",
                upstream_path=f"/cards/{safe_card_id}/image",
                requires_auth=False,
                is_binary_response=True,
            )

        # Collection and Team -> cards_team
        case ("GET", ["api", "v1", "collection"]):
            return UpstreamRouteTarget(
                service="cards_team",
                upstream_path="/collection",
                requires_auth=True,
            )
        case ("GET", ["api", "v1", "team"]):
            return UpstreamRouteTarget(
                service="cards_team",
                upstream_path="/team",
                requires_auth=True,
            )
        case ("PUT", ["api", "v1", "team"]):
            return UpstreamRouteTarget(
                service="cards_team",
                upstream_path="/team",
                requires_auth=True,
            )
        case ("PATCH", ["api", "v1", "team", "swap"]):
            return UpstreamRouteTarget(
                service="cards_team",
                upstream_path="/team/swap",
                requires_auth=True,
            )
        case ("POST", ["api", "v1", "team", "validate"]):
            return UpstreamRouteTarget(
                service="cards_team",
                upstream_path="/team/validate",
                requires_auth=True,
            )

        # Encounters and Duels -> duels
        # Static /active and /history routes must precede /{duel_id}.
        case ("GET", ["api", "v1", "encounters"]):
            return UpstreamRouteTarget(
                service="duels",
                upstream_path="/encounters",
                requires_auth=True,
            )
        case ("POST", ["api", "v1", "duels"]):
            return UpstreamRouteTarget(
                service="duels",
                upstream_path="/duels",
                requires_auth=True,
            )
        case ("GET", ["api", "v1", "duels", "active"]):
            return UpstreamRouteTarget(
                service="duels",
                upstream_path="/duels/active",
                requires_auth=True,
            )
        case ("GET", ["api", "v1", "duels", "history"]):
            return UpstreamRouteTarget(
                service="duels",
                upstream_path="/duels/history",
                requires_auth=True,
            )
        case ("GET", ["api", "v1", "duels", "history", duel_id]):
            safe_duel_id = validate_duel_id(duel_id)
            return UpstreamRouteTarget(
                service="duels",
                upstream_path=f"/duels/history/{safe_duel_id}",
                requires_auth=True,
            )
        case ("GET", ["api", "v1", "duels", duel_id]):
            safe_duel_id = validate_duel_id(duel_id)
            return UpstreamRouteTarget(
                service="duels",
                upstream_path=f"/duels/{safe_duel_id}",
                requires_auth=True,
            )
        case ("POST", ["api", "v1", "duels", duel_id, "action"]):
            safe_duel_id = validate_duel_id(duel_id)
            return UpstreamRouteTarget(
                service="duels",
                upstream_path=f"/duels/{safe_duel_id}/action",
                requires_auth=True,
            )

        case _:
            raise GatewayError(
                404,
                "ROUTE_NOT_FOUND",
                f"No gateway route registered for {normalized_method} {clean_path}.",
            )
