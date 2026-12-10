"""RS256 JWT issuance/verification, RSA JWKS construction, and internal token guard."""

from __future__ import annotations

import base64
import hmac
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from .config import Settings


class InvalidTokenError(Exception):
    """Raised when a bearer JWT is missing, malformed, expired, or revoked (401)."""

    status_code = 401
    code = "INVALID_TOKEN"

    def __init__(
        self, message: str = "Invalid, expired, or revoked bearer token."
    ) -> None:
        super().__init__(message)
        self.message = message


class InvalidInternalTokenError(Exception):
    """Raised when X-Internal-Service-Token is missing or invalid (403)."""

    status_code = 403
    code = "INVALID_INTERNAL_TOKEN"

    def __init__(
        self, message: str = "Invalid or missing internal service token."
    ) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True, slots=True)
class TokenClaims:
    """Validated claims extracted from a verified RS256 access JWT."""

    user_id: str
    username: str
    jti: str
    iat: int
    exp: int
    token_type: str = "access"

    @property
    def expires_at(self) -> str:
        """Return ISO-8601 UTC expiration timestamp ending with Z."""
        return (
            datetime.fromtimestamp(self.exp, tz=UTC).isoformat().replace("+00:00", "Z")
        )

    def remaining_ttl(self, *, now: float | None = None) -> int:
        """Compute remaining lifetime in seconds (clamped to >= 0)."""
        current = int(time.time()) if now is None else int(now)
        return max(0, self.exp - current)


@dataclass(frozen=True, slots=True)
class IssuedToken:
    """Signed access token bundle returned on successful authentication."""

    access_token: str
    token_type: str
    expires_in: int
    claims: TokenClaims


def verify_internal_token(provided: str | None, expected: str) -> bool:
    """Compare X-Internal-Service-Token values in constant time."""
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def _int_to_base64url(value: int) -> str:
    """Encode a positive RSA integer as unpadded RFC 7517 Base64URL."""
    if value <= 0:
        raise ValueError("RSA integer components must be strictly positive.")
    byte_len = (value.bit_length() + 7) // 8
    raw = value.to_bytes(byte_len, byteorder="big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _load_rsa_private_key(path: Path) -> rsa.RSAPrivateKey:
    """Load an unencrypted PKCS8/RSA PEM private key fail-fast."""
    try:
        pem_bytes = path.read_bytes()
        key = serialization.load_pem_private_key(pem_bytes, password=None)
    except (OSError, TypeError, ValueError) as exc:
        raise RuntimeError(f"Unable to load RSA private key ({path}): {exc}") from exc
    if not isinstance(key, rsa.RSAPrivateKey):
        raise RuntimeError(f"JWT private key must be RSA ({path}).")
    return key


def _load_rsa_public_key(path: Path) -> rsa.RSAPublicKey:
    """Load a PEM RSA public key fail-fast."""
    try:
        pem_bytes = path.read_bytes()
        key = serialization.load_pem_public_key(pem_bytes)
    except (OSError, TypeError, ValueError) as exc:
        raise RuntimeError(f"Unable to load RSA public key ({path}): {exc}") from exc
    if not isinstance(key, rsa.RSAPublicKey):
        raise RuntimeError(f"JWT public key must be RSA ({path}).")
    return key


class JWTManager:
    """RS256 JWT issuer, verifier, and RFC 7517 JWKS provider."""

    def __init__(
        self,
        *,
        private_key_path: Path,
        public_key_path: Path,
        ttl_seconds: int,
        key_id: str,
    ) -> None:
        if isinstance(ttl_seconds, bool) or ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be a positive integer.")
        clean_kid = key_id.strip()
        if not clean_kid:
            raise ValueError("key_id cannot be empty.")

        private_key = _load_rsa_private_key(private_key_path)
        public_key = _load_rsa_public_key(public_key_path)
        if private_key.public_key().public_numbers() != public_key.public_numbers():
            raise RuntimeError(
                "JWT private and public key files do not form a matching RSA keypair."
            )

        self._private_key = private_key
        self._public_key = public_key
        self._ttl_seconds = ttl_seconds
        self._key_id = clean_kid

    @classmethod
    def from_settings(cls, settings: Settings) -> JWTManager:
        """Construct JWTManager from validated Login Settings."""
        return cls(
            private_key_path=settings.jwt_private_key_path,
            public_key_path=settings.jwt_public_key_path,
            ttl_seconds=settings.jwt_ttl_seconds,
            key_id=settings.jwt_key_id,
        )

    @property
    def key_id(self) -> str:
        """Return configured JWK kid header value."""
        return self._key_id

    @property
    def ttl_seconds(self) -> int:
        """Return access token TTL in seconds."""
        return self._ttl_seconds

    def issue_access_token(
        self,
        *,
        user_id: str,
        username: str,
        now: int | None = None,
        jti: str | None = None,
    ) -> IssuedToken:
        """Issue and sign a short-lived RS256 access JWT."""
        clean_user_id = user_id.strip()
        clean_username = username.strip()
        if not clean_user_id:
            raise ValueError("user_id cannot be empty.")
        if not clean_username:
            raise ValueError("username cannot be empty.")

        issued_at = int(time.time()) if now is None else int(now)
        token_jti = jti.strip() if jti is not None else str(uuid.uuid4())
        if not token_jti:
            raise ValueError("jti cannot be empty.")

        expires_at = issued_at + self._ttl_seconds
        payload = {
            "sub": clean_user_id,
            "username": clean_username,
            "jti": token_jti,
            "iat": issued_at,
            "exp": expires_at,
            "token_type": "access",
        }
        encoded = jwt.encode(
            payload,
            self._private_key,
            algorithm="RS256",
            headers={"kid": self._key_id},
        )
        claims = TokenClaims(
            user_id=clean_user_id,
            username=clean_username,
            jti=token_jti,
            iat=issued_at,
            exp=expires_at,
            token_type="access",
        )
        return IssuedToken(
            access_token=encoded,
            token_type="bearer",
            expires_in=self._ttl_seconds,
            claims=claims,
        )

    def verify_access_token(self, token: str) -> TokenClaims:
        """Verify RS256 signature, expiration, and required claims via match/case."""
        if not isinstance(token, str) or not token.strip():
            raise InvalidTokenError("Missing bearer token.")

        try:
            decoded = jwt.decode(
                token.strip(),
                self._public_key,
                algorithms=["RS256"],
                options={
                    "require": ["sub", "username", "jti", "iat", "exp", "token_type"],
                },
            )
        except jwt.PyJWTError as exc:
            raise InvalidTokenError() from exc

        match decoded:
            case {
                "sub": str(user_id),
                "username": str(username),
                "jti": str(jti),
                "iat": int(iat),
                "exp": int(exp),
                "token_type": "access",
            } if (
                not isinstance(iat, bool)
                and not isinstance(exp, bool)
                and user_id.strip()
                and username.strip()
                and jti.strip()
            ):
                return TokenClaims(
                    user_id=user_id.strip(),
                    username=username.strip(),
                    jti=jti.strip(),
                    iat=iat,
                    exp=exp,
                    token_type="access",
                )
            case _:
                raise InvalidTokenError("Invalid bearer token claims.")

    def build_jwks(self) -> dict[str, Any]:
        """Build an RFC 7517 JWKS payload exposing the active RSA public key."""
        numbers = self._public_key.public_numbers()
        return {
            "keys": [
                {
                    "kty": "RSA",
                    "use": "sig",
                    "alg": "RS256",
                    "kid": self._key_id,
                    "n": _int_to_base64url(numbers.n),
                    "e": _int_to_base64url(numbers.e),
                }
            ]
        }
