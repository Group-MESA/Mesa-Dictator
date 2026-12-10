"""Password hashing, per-user envelope encryption, and internal token auth."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Annotated

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from fastapi import Depends, Header

from .config import DEFAULT_PBKDF2_ITERATIONS, Settings, get_settings

KDF_SALT_BYTES = 16
DEK_BITS = 256
DEK_BYTES = DEK_BITS // 8
AES_GCM_NONCE_BYTES = 12

_PASSWORD_HASHER = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)


class InvalidInternalTokenError(Exception):
    """Raised when X-Internal-Service-Token is missing or invalid."""

    code: str = "INVALID_INTERNAL_TOKEN"
    status_code: int = 403
    message: str = "Invalid or missing internal service token."


@dataclass(frozen=True, slots=True)
class EncryptedUserArtifacts:
    """Hashed password and encrypted key/email fields to store in SQLite."""

    user_id: str
    password_hash: str
    kdf_salt: bytes
    wrapped_dek: bytes
    dek_nonce: bytes
    email_ct: bytes | None
    email_nonce: bytes | None


@dataclass(frozen=True, slots=True)
class StoredUserCrypto:
    """User auth and crypto fields loaded from SQLite."""

    user_id: str
    username: str
    password_hash: str
    kdf_salt: bytes
    wrapped_dek: bytes
    dek_nonce: bytes
    email_ct: bytes | None = None
    email_nonce: bytes | None = None


@dataclass(frozen=True, slots=True)
class CredentialCheckResult:
    """Result of credential verification (user_dek hidden from repr)."""

    valid: bool
    user_id: str | None = None
    username: str | None = None
    user_dek: bytes | None = field(default=None, repr=False)


def _pepper_for_argon2(password: str, pepper: str) -> str:
    """HMAC the password with the app pepper (domain-separated for Argon2id)."""
    return hmac.new(
        pepper.encode("utf-8"),
        b"argon2id:" + password.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def hash_password(password: str, pepper: str) -> str:
    """Hash a password with Argon2id + pepper."""
    return _PASSWORD_HASHER.hash(_pepper_for_argon2(password, pepper))


def verify_password_hash(password_hash: str, password: str, pepper: str) -> bool:
    """Verify a password against a stored Argon2id hash."""
    try:
        return _PASSWORD_HASHER.verify(
            password_hash, _pepper_for_argon2(password, pepper)
        )
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def derive_kek(
    password: str,
    pepper: str,
    kdf_salt: bytes,
    iterations: int = DEFAULT_PBKDF2_ITERATIONS,
) -> bytes:
    """Derive a 256-bit KEK from password + pepper using PBKDF2-HMAC-SHA256."""
    if len(kdf_salt) != KDF_SALT_BYTES:
        raise ValueError(f"kdf_salt must be exactly {KDF_SALT_BYTES} bytes.")
    kek_input = hmac.new(
        pepper.encode("utf-8"),
        b"kek-v1:" + password.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=DEK_BYTES,
        salt=kdf_salt,
        iterations=iterations,
    )
    return kdf.derive(kek_input)


def _dek_aad(user_id: str) -> bytes:
    """AES-GCM associated data tying a wrapped DEK to a user."""
    return f"registration:dek:{user_id}".encode()


def _email_aad(user_id: str) -> bytes:
    """AES-GCM associated data tying an encrypted email to a user."""
    return f"registration:email:{user_id}".encode()


def wrap_user_dek(user_dek: bytes, kek: bytes, *, user_id: str) -> tuple[bytes, bytes]:
    """Encrypt a user's DEK with AES-256-GCM using the KEK."""
    if len(user_dek) != DEK_BYTES or len(kek) != DEK_BYTES:
        raise ValueError("Both user_dek and kek must be 32 bytes.")
    dek_nonce = os.urandom(AES_GCM_NONCE_BYTES)
    wrapped_dek = AESGCM(kek).encrypt(dek_nonce, user_dek, _dek_aad(user_id))
    return wrapped_dek, dek_nonce


def unwrap_user_dek(
    wrapped_dek: bytes, dek_nonce: bytes, kek: bytes, *, user_id: str
) -> bytes:
    """Decrypt a user's DEK with the KEK (raises InvalidTag on mismatch)."""
    if len(dek_nonce) != AES_GCM_NONCE_BYTES or len(kek) != DEK_BYTES:
        raise ValueError("Invalid dek_nonce or kek length.")
    dek = AESGCM(kek).decrypt(dek_nonce, wrapped_dek, _dek_aad(user_id))
    if len(dek) != DEK_BYTES:
        raise ValueError("Unwrapped user_dek must be 32 bytes.")
    return dek


def encrypt_email(email: str, user_dek: bytes, *, user_id: str) -> tuple[bytes, bytes]:
    """Encrypt a user's email with their DEK."""
    if len(user_dek) != DEK_BYTES:
        raise ValueError("user_dek must be 32 bytes.")
    email_nonce = os.urandom(AES_GCM_NONCE_BYTES)
    email_ct = AESGCM(user_dek).encrypt(
        email_nonce, email.encode("utf-8"), _email_aad(user_id)
    )
    return email_ct, email_nonce


def decrypt_email(
    email_ct: bytes | None,
    email_nonce: bytes | None,
    user_dek: bytes,
    *,
    user_id: str,
) -> str | None:
    """Decrypt a user's email with their DEK."""
    if len(user_dek) != DEK_BYTES:
        raise ValueError("user_dek must be 32 bytes.")
    match (email_ct, email_nonce):
        case (None, None):
            return None
        case (bytes() as ct, bytes() as nonce):
            if len(nonce) != AES_GCM_NONCE_BYTES:
                raise ValueError("Invalid email_nonce length.")
            plaintext = AESGCM(user_dek).decrypt(nonce, ct, _email_aad(user_id))
            return plaintext.decode("utf-8")
        case _:
            raise ValueError("Inconsistent email ciphertext/nonce state.")


@lru_cache(maxsize=1)
def _get_dummy_crypto() -> tuple[str, bytes]:
    """Generate a dummy Argon2id hash and salt for timing-safe failed logins."""
    dummy_secret = os.urandom(32).hex()
    return _PASSWORD_HASHER.hash(dummy_secret), os.urandom(KDF_SALT_BYTES)


def warmup_dummy_crypto() -> None:
    """Precompute dummy Argon2id hash and salt at startup."""
    _get_dummy_crypto()


def prepare_registration_crypto_sync(
    *,
    user_id: str,
    password: str,
    email: str | None,
    settings: Settings,
) -> EncryptedUserArtifacts:
    """Hash password, wrap a fresh per-user DEK, and encrypt optional email."""
    password_hash = hash_password(password, settings.password_pepper)
    kdf_salt = os.urandom(KDF_SALT_BYTES)
    kek = derive_kek(
        password,
        settings.password_pepper,
        kdf_salt,
        iterations=settings.pbkdf2_iterations,
    )
    user_dek = AESGCM.generate_key(bit_length=DEK_BITS)
    wrapped_dek, dek_nonce = wrap_user_dek(user_dek, kek, user_id=user_id)

    match email:
        case None:
            email_ct, email_nonce = None, None
        case str() as email_str:
            email_ct, email_nonce = encrypt_email(email_str, user_dek, user_id=user_id)

    return EncryptedUserArtifacts(
        user_id=user_id,
        password_hash=password_hash,
        kdf_salt=kdf_salt,
        wrapped_dek=wrapped_dek,
        dek_nonce=dek_nonce,
        email_ct=email_ct,
        email_nonce=email_nonce,
    )


async def prepare_registration_crypto(
    *,
    user_id: str,
    password: str,
    email: str | None,
    settings: Settings,
) -> EncryptedUserArtifacts:
    """Run registration crypto off the event loop."""
    return await asyncio.to_thread(
        prepare_registration_crypto_sync,
        user_id=user_id,
        password=password,
        email=email,
        settings=settings,
    )


def verify_credentials_sync(
    *,
    password: str,
    record: StoredUserCrypto | None,
    settings: Settings,
) -> CredentialCheckResult:
    """Verify password and unwrap DEK, doing dummy work if the user doesn't exist."""
    match record:
        case None:
            # Do dummy Argon2id + PBKDF2 work to keep missing-user timing similar.
            dummy_hash, dummy_salt = _get_dummy_crypto()
            verify_password_hash(dummy_hash, password, settings.password_pepper)
            derive_kek(
                password,
                settings.password_pepper,
                dummy_salt,
                iterations=settings.pbkdf2_iterations,
            )
            return CredentialCheckResult(valid=False)
        case StoredUserCrypto() as stored:
            argon_ok = verify_password_hash(
                stored.password_hash, password, settings.password_pepper
            )
            kek = derive_kek(
                password,
                settings.password_pepper,
                stored.kdf_salt,
                iterations=settings.pbkdf2_iterations,
            )
            if not argon_ok:
                return CredentialCheckResult(valid=False)
            try:
                user_dek = unwrap_user_dek(
                    stored.wrapped_dek,
                    stored.dek_nonce,
                    kek,
                    user_id=stored.user_id,
                )
            except (InvalidTag, ValueError):
                return CredentialCheckResult(valid=False)
            return CredentialCheckResult(
                valid=True,
                user_id=stored.user_id,
                username=stored.username,
                user_dek=user_dek,
            )


async def verify_credentials(
    *,
    password: str,
    record: StoredUserCrypto | None,
    settings: Settings,
) -> CredentialCheckResult:
    """Run credential verification off the event loop."""
    return await asyncio.to_thread(
        verify_credentials_sync,
        password=password,
        record=record,
        settings=settings,
    )


def verify_internal_token(provided_token: str | None, expected_token: str) -> bool:
    """Constant-time check for X-Internal-Service-Token."""
    match provided_token:
        case str() as token if token:
            return hmac.compare_digest(
                token.encode("utf-8"), expected_token.encode("utf-8")
            )
        case _:
            return False


async def require_internal_token(
    settings: Annotated[Settings, Depends(get_settings)],
    x_internal_service_token: Annotated[
        str | None, Header(alias="X-Internal-Service-Token")
    ] = None,
) -> None:
    """FastAPI dependency that checks X-Internal-Service-Token."""
    if not verify_internal_token(
        x_internal_service_token, settings.internal_service_token
    ):
        raise InvalidInternalTokenError()
