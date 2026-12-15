"""JSON Web Token (JWT) authentication, internal token verification, and per-user Advanced Encryption Standard 256-bit Galois/Counter Mode (AES-256-GCM) encryption."""

from __future__ import annotations

import hmac
import json
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import jwt
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import Header, Request

from .config import Settings

INTERNAL_HEADER_NAME = "X-Internal-Service-Token"
HKDF_INFO = b"duels_v1"
AES_KEY_LENGTH = 32
AES_GCM_NONCE_LENGTH = 12


class AppError(Exception):
    """Application error mapped to a JavaScript Object Notation (JSON) error response."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Initialize the application error with Hypertext Transfer Protocol (HTTP) status code, error code, message, and optional details."""
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


@dataclass(frozen=True)
class AuthenticatedUser:
    """Authenticated user identity extracted from a verified JSON Web Token (JWT)."""

    user_id: str
    username: str | None = None
    jti: str | None = None


def verify_internal_token(provided: str | None, expected: str) -> bool:
    """Compare internal service tokens in constant time using Hash-based Message Authentication Code (HMAC) digest comparison."""
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


@lru_cache(maxsize=16)
def _load_public_key_object(public_key_pem: str) -> Any:
    """Parse and cache a Rivest-Shamir-Adleman (RSA) public key Privacy-Enhanced Mail (PEM) object in a Least Recently Used (LRU) cache for RSA Signature with SHA-256 (RS256) verification."""
    return serialization.load_pem_public_key(public_key_pem.encode("utf-8"))


def decode_access_jwt(token: str, public_key_pem: str) -> AuthenticatedUser:
    """Verify a Rivest-Shamir-Adleman (RSA) Signature with Secure Hash Algorithm 256-bit (SHA-256) (RS256) JSON Web Token (JWT) access token and extract the user identity."""
    if not token or not token.strip():
        raise AppError(401, "UNAUTHORIZED", "Missing bearer token.")

    try:
        key_obj = _load_public_key_object(public_key_pem)
    except (ValueError, TypeError):
        key_obj = public_key_pem

    try:
        claims = jwt.decode(
            token,
            key_obj,
            algorithms=["RS256"],
            options={"require": ["sub", "exp", "iat"]},
        )
    except jwt.PyJWTError as exc:
        raise AppError(401, "UNAUTHORIZED", "Invalid or expired bearer token.") from exc

    match claims:
        case {"sub": str(sub), "token_type": "access", **rest} if sub.strip():
            raw_username = rest.get("username")
            raw_jti = rest.get("jti")
            username = (
                raw_username.strip()
                if isinstance(raw_username, str) and raw_username.strip()
                else None
            )
            jti = (
                raw_jti.strip()
                if isinstance(raw_jti, str) and raw_jti.strip()
                else None
            )
            return AuthenticatedUser(user_id=sub.strip(), username=username, jti=jti)
        case _:
            raise AppError(401, "UNAUTHORIZED", "Invalid bearer token claims.")


def _get_public_key_pem(request: Request, settings: Settings) -> str:
    """Return the cached Rivest-Shamir-Adleman (RSA) Signature with Secure Hash Algorithm 256-bit (SHA-256) (RS256) public key Privacy-Enhanced Mail (PEM) text, loading from disk once if needed."""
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


async def require_authenticated_user(
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> AuthenticatedUser:
    """Require a valid Bearer JSON Web Token (JWT) on the request."""
    settings: Settings = request.app.state.settings
    match authorization:
        case str() as header_val if header_val.startswith("Bearer "):
            token = header_val.removeprefix("Bearer ").strip()
            public_key_pem = _get_public_key_pem(request, settings)
            return decode_access_jwt(token, public_key_pem)
        case _:
            raise AppError(401, "UNAUTHORIZED", "Missing or invalid Bearer token.")


async def require_internal_token(
    request: Request,
    x_internal_service_token: str | None = Header(
        default=None, alias=INTERNAL_HEADER_NAME
    ),
) -> None:
    """Require a valid internal service token."""
    settings: Settings = request.app.state.settings
    if not verify_internal_token(
        x_internal_service_token, settings.internal_service_token
    ):
        raise AppError(
            status_code=403,
            code="INVALID_INTERNAL_TOKEN",
            message="Invalid or missing internal service token.",
        )


@lru_cache(maxsize=4096)
def _derive_user_key_cached(master_key: bytes, user_id: str) -> bytes:
    """Derive and store in a Least Recently Used (LRU) cache a per-user 256-bit key using Hash-based Message Authentication Code (HMAC)-based Key Derivation Function (HKDF) with Secure Hash Algorithm 256-bit (SHA-256)."""
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=AES_KEY_LENGTH,
        salt=user_id.encode("utf-8"),
        info=HKDF_INFO,
    )
    return hkdf.derive(master_key)


def derive_user_key(master_key: bytes, user_id: str) -> bytes:
    """Derive a per-user 256-bit encryption key using Hash-based Message Authentication Code (HMAC)-based Key Derivation Function (HKDF) with Secure Hash Algorithm 256-bit (SHA-256)."""
    if not user_id or not user_id.strip():
        raise ValueError("user_id must not be empty for key derivation.")
    return _derive_user_key_cached(master_key, user_id)


def encrypt_json_for_user(
    master_key: bytes,
    user_id: str,
    payload: dict[str, Any],
    *,
    aad: bytes,
) -> tuple[bytes, bytes]:
    """Encrypt a JavaScript Object Notation (JSON) dictionary for a user with Advanced Encryption Standard 256-bit Galois/Counter Mode (AES-256-GCM) and Additional Authenticated Data (AAD)."""
    user_key = derive_user_key(master_key, user_id)
    nonce = os.urandom(AES_GCM_NONCE_LENGTH)
    plaintext = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode(
        "utf-8"
    )
    ciphertext = AESGCM(user_key).encrypt(nonce, plaintext, aad)
    return nonce, ciphertext


def decrypt_json_for_user(
    master_key: bytes,
    user_id: str,
    nonce: bytes,
    ciphertext: bytes,
    *,
    aad: bytes,
) -> dict[str, Any]:
    """Decrypt a per-user Advanced Encryption Standard 256-bit Galois/Counter Mode (AES-256-GCM) JavaScript Object Notation (JSON) payload verified with Additional Authenticated Data (AAD)."""
    user_key = derive_user_key(master_key, user_id)
    try:
        plaintext = AESGCM(user_key).decrypt(nonce, ciphertext, aad)
        decoded = json.loads(plaintext.decode("utf-8"))
    except (InvalidTag, ValueError, UnicodeDecodeError) as exc:
        raise AppError(
            status_code=500,
            code="DATA_INTEGRITY_ERROR",
            message="Stored duel record failed integrity verification.",
        ) from exc

    match decoded:
        case dict() as mapping:
            return mapping
        case _:
            raise AppError(
                status_code=500,
                code="DATA_INTEGRITY_ERROR",
                message="Stored duel record is malformed.",
            )
