"""Unit tests for config loading, JWT auth, HKDF+AES-GCM crypto, and avatar validation."""

from __future__ import annotations

import base64
import sqlite3
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.backend.cards_team.app.config import (
    ConfigurationError,
    decode_master_key,
    load_settings,
)
from src.backend.cards_team.app.security import (
    AppError,
    decode_access_jwt,
    decrypt_json_for_user,
    derive_user_key,
    detect_avatar_image_format,
    encrypt_json_for_user,
    verify_internal_token,
)

REPO_ROOT = Path(__file__).resolve().parents[5]


def test_decode_master_key_accepts_base64url_and_rejects_short() -> None:
    raw = b"A" * 32
    encoded = base64.urlsafe_b64encode(raw).decode("ascii")
    assert decode_master_key(encoded) == raw

    with pytest.raises(ConfigurationError):
        decode_master_key("too-short")
    with pytest.raises(ConfigurationError):
        decode_master_key("   ")


def test_load_settings_valid_and_fail_fast(
    tmp_path: Path,
    jwt_keys,
    master_key_b64: str,
) -> None:
    valid_env = {
        "SQLITE_PATH": str(tmp_path / "cards_team.db"),
        "CATALOG_PATH": str(REPO_ROOT / "cards" / "catalog.json"),
        "CARDS_IMG_DIR": str(REPO_ROOT / "cards" / "img"),
        "AVATARS_DIR": str(tmp_path / "avatars"),
        "JWT_PUBLIC_KEY_PATH": str(jwt_keys.jwt_public_key_path),
        "DB_MASTER_KEY": master_key_b64,
        "INTERNAL_SERVICE_TOKEN": "internal-secret-token",
    }
    loaded = load_settings(valid_env)
    assert loaded.sqlite_path == tmp_path / "cards_team.db"
    assert len(loaded.db_master_key) == 32

    missing_token = dict(valid_env)
    missing_token.pop("INTERNAL_SERVICE_TOKEN")
    with pytest.raises(ConfigurationError):
        load_settings(missing_token)

    missing_file = dict(valid_env)
    missing_file["JWT_PUBLIC_KEY_PATH"] = str(tmp_path / "missing.pem")
    with pytest.raises(ConfigurationError):
        load_settings(missing_file)


def test_hkdf_per_user_key_isolation_and_aes_gcm_roundtrip(
    master_key_bytes: bytes,
) -> None:
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())

    key_a1 = derive_user_key(master_key_bytes, user_a)
    key_a2 = derive_user_key(master_key_bytes, user_a)
    key_b = derive_user_key(master_key_bytes, user_b)

    assert len(key_a1) == 32
    assert key_a1 == key_a2
    assert key_a1 != key_b

    payload = {"faction": "DX", "username": "enrico", "stats": {"wins": 3}}
    aad = f"cards_team:players:{user_a}:{user_a}".encode()
    nonce, ciphertext = encrypt_json_for_user(
        master_key_bytes, user_a, payload, aad=aad
    )

    assert b"enrico" not in ciphertext
    assert b"DX" not in ciphertext

    decrypted = decrypt_json_for_user(
        master_key_bytes, user_a, nonce, ciphertext, aad=aad
    )
    assert decrypted == payload

    # Cross-user decryption must fail integrity check.
    with pytest.raises(AppError) as cross_err:
        decrypt_json_for_user(master_key_bytes, user_b, nonce, ciphertext, aad=aad)
    assert cross_err.value.code == "DATA_INTEGRITY_ERROR"

    # AAD mismatch must fail integrity check.
    with pytest.raises(AppError):
        decrypt_json_for_user(
            master_key_bytes, user_a, nonce, ciphertext, aad=b"wrong-aad"
        )

    # Tampered ciphertext must fail integrity check.
    tampered = bytearray(ciphertext)
    tampered[0] ^= 0xFF
    with pytest.raises(AppError):
        decrypt_json_for_user(master_key_bytes, user_a, nonce, bytes(tampered), aad=aad)


def test_sqlite_at_rest_stores_no_plaintext_user_data(
    client: TestClient,
    jwt_helper,
    cards_team_settings,
) -> None:
    user_id = str(uuid.uuid4())
    token = jwt_helper.valid(sub=user_id, username="secret_player_name")
    headers = {"Authorization": f"Bearer {token}"}

    init_res = client.post(
        "/player/initialize", json={"faction": "SX"}, headers=headers
    )
    assert init_res.status_code == 201
    starter_ids = [card["instance_id"] for card in init_res.json()["starter_cards"]]
    first_card_id = init_res.json()["starter_cards"][0]["card_id"]

    team_res = client.put(
        "/team", json={"card_instance_ids": starter_ids}, headers=headers
    )
    assert team_res.status_code == 200

    # Inspect raw SQLite file directly from disk.
    raw_db_bytes = cards_team_settings.sqlite_path.read_bytes()
    assert b"secret_player_name" not in raw_db_bytes
    assert first_card_id.encode("utf-8") not in raw_db_bytes

    with sqlite3.connect(cards_team_settings.sqlite_path) as conn:
        row = conn.execute(
            "SELECT nonce, ciphertext FROM players WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        assert row is not None
        assert len(row[0]) == 12
        assert b"SX" not in row[1]


def test_detect_avatar_image_format_magic_bytes() -> None:
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    jpeg_bytes = b"\xff\xd8\xff\xe0" + b"\x00" * 32

    assert detect_avatar_image_format(png_bytes) == ("image/png", ".png")
    assert detect_avatar_image_format(jpeg_bytes) == ("image/jpeg", ".jpg")

    for bad_data in (b"", b"GIF89a1234", b"<html>not an image</html>", b"\x89PNG"):
        with pytest.raises(AppError) as err:
            detect_avatar_image_format(bad_data)
        assert err.value.status_code == 400
        assert err.value.code == "INVALID_AVATAR_IMAGE"


def test_jwt_and_internal_token_verification(jwt_keys, jwt_helper) -> None:
    user_id = str(uuid.uuid4())
    valid_token = jwt_helper.valid(sub=user_id, username="enrico")
    principal = decode_access_jwt(valid_token, jwt_keys.public_key_pem)
    assert principal.user_id == user_id
    assert principal.username == "enrico"

    for bad_token in (
        jwt_helper.expired(user_id),
        jwt_helper.wrong_key(user_id),
        jwt_helper.wrong_type(user_id),
        jwt_helper.mint(sub=None),
        "not.a.jwt",
        "",
    ):
        with pytest.raises(AppError) as err:
            decode_access_jwt(bad_token, jwt_keys.public_key_pem)
        assert err.value.status_code == 401

    assert verify_internal_token("secret-123", "secret-123") is True
    assert verify_internal_token("secret-124", "secret-123") is False
    assert verify_internal_token(None, "secret-123") is False


def test_hkdf_key_derivation_cache_and_isolation(master_key_bytes: bytes) -> None:
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())
    key_a_1 = derive_user_key(master_key_bytes, user_a)
    key_a_2 = derive_user_key(master_key_bytes, user_a)
    key_b = derive_user_key(master_key_bytes, user_b)
    assert key_a_1 == key_a_2
    assert len(key_a_1) == 32
    assert key_a_1 != key_b
