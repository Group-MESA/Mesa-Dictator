"""Authentication helpers and error classes for the logger endpoints."""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Any, Literal

import jwt
from fastapi import Header, Request

from .config import Settings

INTERNAL_HEADER_NAME = "X-Internal-Service-Token"


class AppError(Exception):
    """Error raised by routes or dependencies and returned as a JavaScript Object Notation (JSON) ErrorResponse."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Initialize a structured Hypertext Transfer Protocol (HTTP) error with status code, machine code, and message."""
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


@dataclass(frozen=True)
class AuthPrincipal:
    """Caller identity resolved for GET /logs ('user' or 'internal')."""

    kind: Literal["user", "internal"]
    user_id: str | None = None


def verify_internal_token(provided: str | None, expected: str) -> bool:
    """Compare the internal service token in constant time using Hash-based Message Authentication Code (HMAC) digest comparison to avoid timing leaks."""
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def decode_access_jwt(token: str, public_key_pem: str) -> str:
    """Verify a Rivest-Shamir-Adleman with Secure Hash Algorithm 256-bit (RS256) JSON Web Token (JWT) access token and return the user identifier from its subject ('sub') claim."""
    if not token or not token.strip():
        raise AppError(401, "UNAUTHORIZED", "Missing bearer token.")

    try:
        claims = jwt.decode(
            token,
            public_key_pem,
            algorithms=["RS256"],
            options={"require": ["sub", "exp", "iat"]},
        )
    except jwt.PyJWTError as exc:
        raise AppError(401, "UNAUTHORIZED", "Invalid or expired bearer token.") from exc

    # Only accept access tokens with a non-empty subject.
    match claims:
        case {"sub": str(sub), "token_type": "access"} if sub.strip():
            return sub.strip()
        case _:
            raise AppError(401, "UNAUTHORIZED", "Invalid bearer token claims.")


def _get_public_key_pem(request: Request, settings: Settings) -> str:
    """Return the cached Rivest-Shamir-Adleman (RSA) Privacy-Enhanced Mail (PEM) public key, or read it from disk once."""
    cached_pem = getattr(request.app.state, "jwt_public_key_pem", None)
    if isinstance(cached_pem, str) and cached_pem:
        return cached_pem
    try:
        loaded_pem = settings.jwt_public_key_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise AppError(
            500, "INTERNAL_SERVER_ERROR", "JWT verification key unavailable."
        ) from exc
    request.app.state.jwt_public_key_pem = loaded_pem
    return loaded_pem


async def require_internal_token(
    request: Request,
    x_internal_service_token: str | None = Header(
        default=None, alias=INTERNAL_HEADER_NAME
    ),
) -> None:
    """FastAPI dependency that rejects requests without a valid internal service token with Hypertext Transfer Protocol (HTTP) 403."""
    settings: Settings = request.app.state.settings
    if not verify_internal_token(
        x_internal_service_token, settings.internal_service_token
    ):
        raise AppError(
            status_code=403,
            code="INVALID_INTERNAL_TOKEN",
            message="Invalid or missing internal service token.",
        )


async def resolve_logs_principal(
    request: Request,
    x_internal_service_token: str | None = Header(
        default=None, alias=INTERNAL_HEADER_NAME
    ),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> AuthPrincipal:
    """Authenticate GET /logs using either the internal service token or a Bearer JSON Web Token (JWT)."""
    settings: Settings = request.app.state.settings

    match (x_internal_service_token, authorization):
        # Reject an invalid internal token immediately without falling back to Bearer.
        case (str() as internal_tok, _):
            if verify_internal_token(internal_tok, settings.internal_service_token):
                return AuthPrincipal(kind="internal", user_id=None)
            raise AppError(401, "UNAUTHORIZED", "Invalid internal service token.")
        case (None, str() as auth_header) if auth_header.startswith("Bearer "):
            bearer_token = auth_header.removeprefix("Bearer ").strip()
            public_key_pem = _get_public_key_pem(request, settings)
            subject = decode_access_jwt(bearer_token, public_key_pem)
            return AuthPrincipal(kind="user", user_id=subject)
        case _:
            raise AppError(
                401,
                "UNAUTHORIZED",
                "Missing or invalid authentication credentials.",
            )
