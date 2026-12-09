"""Unit tests for Registration Argon2id+pepper, envelope encryption, and token guard."""

from __future__ import annotations

import os
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import pytest

from src.backend.registration.app.config import DEFAULT_PBKDF2_ITERATIONS, Settings
from src.backend.registration.app.security import (
    InvalidInternalTokenError,
    StoredUserCrypto,
    decrypt_email,
    derive_kek,
    encrypt_email,
    hash_password,
    prepare_registration_crypto,
    require_internal_token,
    unwrap_user_dek,
    verify_credentials,
    verify_internal_token,
    verify_password_hash,
    warmup_dummy_crypto,
    wrap_user_dek,
)


def test_argon2id_hashing_and_verification() -> None:
    pepper = "pepper-secret-01"
    h1 = hash_password("StrongPass!123", pepper)
    h2 = hash_password("StrongPass!123", pepper)

    assert h1.startswith("$argon2id$")
    assert h1 != h2
    assert verify_password_hash(h1, "StrongPass!123", pepper) is True
    assert verify_password_hash(h1, "WrongPass!123", pepper) is False
    assert verify_password_hash(h1, "StrongPass!123", "wrong-pepper") is False
    assert verify_password_hash("not-a-valid-hash", "StrongPass!123", pepper) is False


def test_derive_kek_and_wrap_unwrap_aad() -> None:
    salt = os.urandom(16)
    kek = derive_kek("StrongPass!123", "pepper-secret-01", salt, iterations=100_000)
    kek_same = derive_kek(
        "StrongPass!123", "pepper-secret-01", salt, iterations=100_000
    )
    kek_other_pw = derive_kek(
        "OtherPass!123", "pepper-secret-01", salt, iterations=100_000
    )
    kek_other_pepper = derive_kek(
        "StrongPass!123", "other-pepper-01", salt, iterations=100_000
    )

    assert len(kek) == 32
    assert kek == kek_same
    assert kek != kek_other_pw
    assert kek != kek_other_pepper

    with pytest.raises(ValueError, match="kdf_salt must be exactly 16 bytes"):
        derive_kek("StrongPass!123", "pepper-secret-01", b"short", iterations=100_000)

    uid = str(uuid.uuid4())
    dek = AESGCM.generate_key(bit_length=256)
    wrapped, nonce = wrap_user_dek(dek, kek, user_id=uid)

    assert unwrap_user_dek(wrapped, nonce, kek, user_id=uid) == dek

    with pytest.raises(InvalidTag):
        unwrap_user_dek(wrapped, nonce, kek_other_pw, user_id=uid)

    with pytest.raises(InvalidTag):
        unwrap_user_dek(wrapped, nonce, kek, user_id=str(uuid.uuid4()))

    with pytest.raises(ValueError, match="Invalid dek_nonce or kek length"):
        unwrap_user_dek(wrapped, b"short-nonce", kek, user_id=uid)

    short_nonce = os.urandom(12)
    short_ct = AESGCM(kek).encrypt(
        short_nonce, b"not-32-bytes", f"registration:dek:{uid}".encode("utf-8")
    )
    with pytest.raises(ValueError, match="Unwrapped user_dek must be 32 bytes"):
        unwrap_user_dek(short_ct, short_nonce, kek, user_id=uid)


def test_encrypt_and_decrypt_email() -> None:
    uid = str(uuid.uuid4())
    dek = AESGCM.generate_key(bit_length=256)
    email = "simone.tamer+münchen@example.com"

    email_ct, email_nonce = encrypt_email(email, dek, user_id=uid)
    assert b"simone.tamer" not in email_ct
    assert decrypt_email(email_ct, email_nonce, dek, user_id=uid) == email
    assert decrypt_email(None, None, dek, user_id=uid) is None

    with pytest.raises(InvalidTag):
        decrypt_email(email_ct, email_nonce, dek, user_id=str(uuid.uuid4()))

    with pytest.raises(ValueError, match="Inconsistent email ciphertext/nonce state"):
        decrypt_email(email_ct, None, dek, user_id=uid)

    with pytest.raises(ValueError, match="Inconsistent email ciphertext/nonce state"):
        decrypt_email(None, email_nonce, dek, user_id=uid)

    with pytest.raises(ValueError, match="Invalid email_nonce length"):
        decrypt_email(email_ct, b"bad-nonce", dek, user_id=uid)


@pytest.mark.anyio
async def test_registration_and_verify_credentials_flow(
    test_settings: Settings,
) -> None:
    warmup_dummy_crypto()
    uid = str(uuid.uuid4())
    email = "player_one@mesa.it"

    artifacts = await prepare_registration_crypto(
        user_id=uid,
        password="ValidPassword!99",
        email=email,
        settings=test_settings,
    )
    assert artifacts.password_hash.startswith("$argon2id$")
    assert artifacts.email_ct is not None
    assert artifacts.email_nonce is not None
    assert b"player_one@mesa.it" not in artifacts.email_ct
    assert artifacts.dek_nonce != artifacts.email_nonce

    stored = StoredUserCrypto(
        user_id=uid,
        username="player_one",
        password_hash=artifacts.password_hash,
        kdf_salt=artifacts.kdf_salt,
        wrapped_dek=artifacts.wrapped_dek,
        dek_nonce=artifacts.dek_nonce,
        email_ct=artifacts.email_ct,
        email_nonce=artifacts.email_nonce,
    )

    ok = await verify_credentials(
        password="ValidPassword!99", record=stored, settings=test_settings
    )
    assert ok.valid is True
    assert ok.user_id == uid
    assert ok.username == "player_one"
    assert ok.user_dek is not None and len(ok.user_dek) == 32
    assert "user_dek" not in repr(ok)
    assert (
        decrypt_email(
            artifacts.email_ct, artifacts.email_nonce, ok.user_dek, user_id=uid
        )
        == email
    )

    wrong_pw = await verify_credentials(
        password="WrongPassword!99", record=stored, settings=test_settings
    )
    assert wrong_pw.valid is False
    assert wrong_pw.user_dek is None

    missing_user = await verify_credentials(
        password="ValidPassword!99", record=None, settings=test_settings
    )
    assert missing_user.valid is False
    assert missing_user.user_dek is None

    row_swapped = StoredUserCrypto(
        user_id=str(uuid.uuid4()),
        username="attacker",
        password_hash=artifacts.password_hash,
        kdf_salt=artifacts.kdf_salt,
        wrapped_dek=artifacts.wrapped_dek,
        dek_nonce=artifacts.dek_nonce,
    )
    swapped_res = await verify_credentials(
        password="ValidPassword!99", record=row_swapped, settings=test_settings
    )
    assert swapped_res.valid is False

    tampered_dek = StoredUserCrypto(
        user_id=uid,
        username="player_one",
        password_hash=artifacts.password_hash,
        kdf_salt=artifacts.kdf_salt,
        wrapped_dek=b"\x00" * len(artifacts.wrapped_dek),
        dek_nonce=artifacts.dek_nonce,
    )
    tampered_res = await verify_credentials(
        password="ValidPassword!99", record=tampered_dek, settings=test_settings
    )
    assert tampered_res.valid is False


@pytest.mark.anyio
async def test_prepare_registration_crypto_without_email(
    test_settings: Settings,
) -> None:
    uid = str(uuid.uuid4())
    artifacts = await prepare_registration_crypto(
        user_id=uid,
        password="ValidPassword!99",
        email=None,
        settings=test_settings,
    )
    assert artifacts.email_ct is None
    assert artifacts.email_nonce is None


@pytest.mark.anyio
async def test_internal_service_token_guard(test_settings: Settings) -> None:
    expected = test_settings.internal_service_token
    assert verify_internal_token(expected, expected) is True
    assert verify_internal_token("wrong-token", expected) is False
    assert verify_internal_token("", expected) is False
    assert verify_internal_token(None, expected) is False

    await require_internal_token(
        settings=test_settings, x_internal_service_token=expected
    )

    for bad in ("wrong-token", "", None):
        with pytest.raises(InvalidInternalTokenError) as exc_info:
            await require_internal_token(
                settings=test_settings, x_internal_service_token=bad
            )
        assert exc_info.value.status_code == 403
        assert exc_info.value.code == "INVALID_INTERNAL_TOKEN"


def test_default_600k_pbkdf2_iterations_unwrap_correct_vs_wrong_password() -> None:
    assert DEFAULT_PBKDF2_ITERATIONS == 600_000
    uid = str(uuid.uuid4())
    pepper = "prod-pepper-secret-01"
    salt = os.urandom(16)
    dek = AESGCM.generate_key(bit_length=256)

    kek_right = derive_kek("CorrectPassword!600k", pepper, salt)
    wrapped, nonce = wrap_user_dek(dek, kek_right, user_id=uid)

    assert unwrap_user_dek(wrapped, nonce, kek_right, user_id=uid) == dek

    kek_wrong = derive_kek("WrongPassword!600k", pepper, salt)
    with pytest.raises(InvalidTag):
        unwrap_user_dek(wrapped, nonce, kek_wrong, user_id=uid)
