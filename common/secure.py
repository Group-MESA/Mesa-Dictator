"""FastAPI security hardening, strict Pydantic validation, and decentralized JWT RS256 auth."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jwt
from fastapi import FastAPI, HTTPException, Security, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, StrictBool, StrictFloat, StrictInt, StrictStr
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_CONTENT_LENGTH = 10_000
MAX_TEXT_LENGTH = 1_000
JWT_ALGORITHM = "RS256"
JWT_ISSUER = os.environ.get("JWT_ISSUER", "mesa-dictator-auth")
JWT_AUDIENCE = os.environ.get("JWT_AUDIENCE", "mesa-dictator-api")

_DOCKER_SECRET_PATHS = (
    Path("/run/secrets/jwt_public"),
    Path("/run/secrets/jwt_public.pem"),
)
_LOCAL_PUBLIC_KEY_PATH = Path(__file__).resolve().parent.parent / "secrets" / "jwt_public.pem"

_BEARER_SCHEME = HTTPBearer(auto_error=False)
_REQUIRED_JWT_CLAIMS = ["iss", "aud", "sub", "iat", "exp", "jti", "roles"]


class _InvalidJsonConstantError(ValueError):
    """Internal sentinel raised when a JSON payload contains NaN or Infinity."""


class StrictBaseModel(BaseModel):
    """Base Pydantic v2 model enforcing extra='forbid' and rejecting NaN/Infinity."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


def is_clean_text(value: str, max_length: int = MAX_TEXT_LENGTH) -> bool:
    """Return True if value is non-empty, not whitespace-only, printable, and within max_length."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= max_length
        and bool(value.strip())
        and value.isprintable()
    )


def validate_clean_text(
    value: str,
    field_name: str = "value",
    max_length: int = MAX_TEXT_LENGTH,
) -> str:
    """Validate text against control characters and max_length, raising ValueError on failure."""
    if not is_clean_text(value, max_length=max_length):
        raise ValueError(
            f"{field_name} must be a non-empty printable string of at most {max_length} characters"
        )
    return value


def sanitize_log_text(value: Any, max_length: int = MAX_TEXT_LENGTH) -> str:
    """Replace non-printable characters and truncate text safely for logging (anti CWE-117)."""
    cleaned = "".join(ch if ch.isprintable() else " " for ch in str(value))
    return cleaned[:max_length]


def _resolve_public_key_path(public_key_path: str | Path | None = None) -> Path:
    if public_key_path is not None:
        return Path(public_key_path)
    env_path = os.environ.get("JWT_PUBLIC_KEY_PATH")
    if env_path:
        return Path(env_path)
    for candidate in _DOCKER_SECRET_PATHS:
        if candidate.is_file():
            return candidate
    return _LOCAL_PUBLIC_KEY_PATH


def load_jwt_public_key(public_key_path: str | Path | None = None) -> bytes:
    """Load the RSA public key used to verify RS256 JWT tokens."""
    resolved = _resolve_public_key_path(public_key_path)
    try:
        key_bytes = resolved.read_bytes().strip()
    except OSError as exc:
        raise RuntimeError(f"Unable to read JWT public key at {resolved}: {exc}") from exc

    if not key_bytes:
        raise RuntimeError(f"JWT public key at {resolved} is empty")
    return key_bytes


def _default_error_code(status_code: int) -> str:
    mapping = {
        400: "bad_request",
        401: "unauthorized",
        403: "forbidden",
        404: "not_found",
        405: "method_not_allowed",
        409: "conflict",
        413: "payload_too_large",
        415: "unsupported_media_type",
        429: "rate_limit_exceeded",
        500: "internal_server_error",
        502: "bad_gateway",
        503: "service_unavailable",
        504: "upstream_timeout",
    }
    return mapping.get(status_code, f"http_{status_code}")


def _reject_json_constant(constant: str) -> Any:
    raise _InvalidJsonConstantError(f"Invalid JSON constant: {constant}")


def _is_json_content_type(headers: list[tuple[bytes, bytes]]) -> bool:
    for name, raw_val in headers:
        if name.lower() == b"content-type":
            media_type = raw_val.decode("latin-1").split(";", 1)[0].strip().lower()
            return media_type == "application/json" or media_type.endswith("+json")
    return False


def _extract_content_length(headers: list[tuple[bytes, bytes]]) -> int | None:
    for name, raw_val in headers:
        if name.lower() == b"content-length":
            try:
                value = int(raw_val.decode("ascii").strip())
            except ValueError as exc:
                raise ValueError("Invalid Content-Length header") from exc
            if value < 0:
                raise ValueError("Negative Content-Length header")
            return value
    return None


async def _send_json_error(
    send: Send,
    *,
    status_code: int,
    error: str,
    message: str,
) -> None:
    response = JSONResponse(
        status_code=status_code,
        content={"error": error, "message": message},
    )
    await response(scope={"type": "http"}, receive=_empty_receive, send=send)


async def _empty_receive() -> Message:
    return {"type": "http.request", "body": b"", "more_body": False}


class SecurityHardeningMiddleware:
    """ASGI middleware enforcing payload size limits and rejecting NaN/Infinity in JSON bodies."""

    def __init__(self, app: ASGIApp, max_content_length: int = MAX_CONTENT_LENGTH) -> None:
        self.app = app
        self.max_content_length = max_content_length

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers: list[tuple[bytes, bytes]] = scope.get("headers", [])
        try:
            declared_length = _extract_content_length(headers)
        except ValueError:
            await _send_json_error(
                send,
                status_code=status.HTTP_400_BAD_REQUEST,
                error="invalid_content_length",
                message="Invalid Content-Length header",
            )
            return

        if declared_length is not None and declared_length > self.max_content_length:
            await _send_json_error(
                send,
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                error="payload_too_large",
                message=f"Payload exceeds maximum allowed size of {self.max_content_length} bytes",
            )
            return

        body_chunks: list[bytes] = []
        total_bytes = 0
        disconnected = False

        while True:
            message = await receive()
            msg_type = message.get("type")
            if msg_type == "http.disconnect":
                disconnected = True
                break
            if msg_type != "http.request":
                continue

            chunk = message.get("body", b"")
            total_bytes += len(chunk)
            if total_bytes > self.max_content_length:
                await _send_json_error(
                    send,
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    error="payload_too_large",
                    message=(
                        f"Payload exceeds maximum allowed size of {self.max_content_length} bytes"
                    ),
                )
                return

            body_chunks.append(chunk)
            if not message.get("more_body", False):
                break

        full_body = b"".join(body_chunks)
        if full_body and _is_json_content_type(headers):
            try:
                text = full_body.decode("utf-8")
                json.loads(text, parse_constant=_reject_json_constant)
            except _InvalidJsonConstantError:
                await _send_json_error(
                    send,
                    status_code=status.HTTP_400_BAD_REQUEST,
                    error="invalid_json",
                    message="JSON constants NaN and Infinity are not allowed",
                )
                return
            except (UnicodeDecodeError, json.JSONDecodeError):
                await _send_json_error(
                    send,
                    status_code=status.HTTP_400_BAD_REQUEST,
                    error="invalid_json",
                    message="Malformed JSON request body",
                )
                return

        body_sent = False

        async def replay_receive() -> Message:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": full_body, "more_body": False}
            if disconnected:
                return {"type": "http.disconnect"}
            return await receive()

        await self.app(scope, replay_receive, send)


def _format_validation_error(exc: RequestValidationError) -> str:
    errors = exc.errors()
    if not errors:
        return "Request validation failed"
    first = errors[0]
    loc = ".".join(str(part) for part in first.get("loc", ()) if part != "body")
    msg = str(first.get("msg", "Invalid input"))
    return f"{loc}: {msg}" if loc else msg


def harden(app: FastAPI, max_content_length: int = MAX_CONTENT_LENGTH) -> FastAPI:
    """Apply payload caps, strict JSON checks, and uniform error handlers to a FastAPI app."""
    app.add_middleware(SecurityHardeningMiddleware, max_content_length=max_content_length)

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(_request: Any, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "error": "validation_error",
                "message": sanitize_log_text(_format_validation_error(exc)),
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(_request: Any, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail
        if isinstance(detail, dict):
            error_code = str(detail.get("error") or _default_error_code(exc.status_code))
            message = str(detail.get("message") or detail.get("detail") or error_code)
        else:
            error_code = _default_error_code(exc.status_code)
            message = str(detail) if detail else error_code

        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": error_code,
                "message": sanitize_log_text(message),
            },
            headers=exc.headers,
        )

    return app


def verify_jwt_token(
    token: str,
    public_key_path: str | Path | None = None,
) -> dict[str, Any]:
    """Decode and validate an RS256 JWT, enforcing required claims and returning its payload."""
    if not token or not isinstance(token, str):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error": "unauthorized", "message": "Missing authentication token"},
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        public_key = load_jwt_public_key(public_key_path)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"error": "auth_configuration_error", "message": str(exc)},
        ) from exc

    try:
        claims = jwt.decode(
            token,
            public_key,
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            audience=JWT_AUDIENCE,
            options={"require": _REQUIRED_JWT_CLAIMS},
        )
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error": "token_expired", "message": "Authentication token has expired"},
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error": "invalid_token", "message": "Invalid authentication token"},
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    sub = claims.get("sub")
    jti = claims.get("jti")
    roles = claims.get("roles")
    if (
        not isinstance(sub, str)
        or not sub.strip()
        or not isinstance(jti, str)
        or not jti.strip()
        or not isinstance(roles, list)
        or not roles
        or not all(isinstance(r, str) and r.strip() for r in roles)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error": "invalid_token", "message": "Token claims have invalid structure"},
            headers={"WWW-Authenticate": "Bearer"},
        )

    return claims


def require_auth(
    *allowed_roles: str,
    public_key_path: str | Path | None = None,
) -> Callable[..., dict[str, Any]]:
    """FastAPI dependency validating Bearer RS256 JWT and optional allowed roles."""

    def _dependency(
        credentials: HTTPAuthorizationCredentials | None = Security(_BEARER_SCHEME),
    ) -> dict[str, Any]:
        if (
            credentials is None
            or credentials.scheme.lower() != "bearer"
            or not credentials.credentials
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"error": "unauthorized", "message": "Bearer token required"},
                headers={"WWW-Authenticate": "Bearer"},
            )

        claims = verify_jwt_token(credentials.credentials, public_key_path=public_key_path)
        if allowed_roles and not any(role in claims["roles"] for role in allowed_roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"error": "forbidden", "message": "Insufficient permissions"},
            )

        return {**claims, "raw_token": credentials.credentials}

    return _dependency


__all__ = [
    "JWT_ALGORITHM",
    "JWT_AUDIENCE",
    "JWT_ISSUER",
    "MAX_CONTENT_LENGTH",
    "MAX_TEXT_LENGTH",
    "SecurityHardeningMiddleware",
    "StrictBaseModel",
    "StrictBool",
    "StrictFloat",
    "StrictInt",
    "StrictStr",
    "harden",
    "is_clean_text",
    "load_jwt_public_key",
    "require_auth",
    "sanitize_log_text",
    "validate_clean_text",
    "verify_jwt_token",
]
