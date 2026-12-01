"""Unit tests for common.encryption."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

import common.encryption as encryption_mod
from common.encryption import (
    DataEncryptionError,
    decrypt_json,
    decrypt_value,
    encrypt_json,
    encrypt_value,
    load_data_key,
)


# Verifica cifratura e decifratura (round-trip) per stringhe, bytes e oggetti JSON.
def test_encrypt_decrypt_roundtrip(temp_data_key: Path) -> None:
    token = encrypt_value("top-secret-value")
    assert token != "top-secret-value"
    assert decrypt_value(token) == "top-secret-value"
    assert decrypt_value(encrypt_value(b"binary-secret").encode("utf-8")) == "binary-secret"

    payload = {"user_id": "u1", "hp": 90, "team": ["c1", "c2"], "active": True}
    assert decrypt_json(encrypt_json(payload)) == payload
    assert load_data_key() == temp_data_key.read_bytes().strip()


# Verifica che la manomissione di un bit nel ciphertext decodificato sollevi DataEncryptionError.
def test_tampered_ciphertext_bit_flip_raises(temp_data_key: Path) -> None:
    token = encrypt_value("sensitive-dictator-payload")
    raw = bytearray(base64.urlsafe_b64decode(token.encode("ascii")))
    # Altera un bit nei byte reali del payload/HMAC Fernet invece che nel padding base64.
    raw[20] ^= 0x01
    tampered = base64.urlsafe_b64encode(bytes(raw)).decode("ascii")

    with pytest.raises(DataEncryptionError, match="Invalid or tampered Fernet token"):
        decrypt_value(tampered)


# Verifica che decrypt_value rifiuti un payload valido cifrato ma non decodificabile in UTF-8.
def test_decrypt_non_utf8_bytes_raises_data_encryption_error(temp_data_key: Path) -> None:
    token = encrypt_value(b"\xff\xfe\xfd")
    with pytest.raises(DataEncryptionError, match="not valid UTF-8"):
        decrypt_value(token)


# Verifica che la decifratura con una chiave Fernet diversa fallisca con DataEncryptionError.
def test_decrypt_with_wrong_key_raises(temp_data_key: Path, tmp_path: Path) -> None:
    other_key = tmp_path / "other_key"
    other_key.write_bytes(Fernet.generate_key())
    other_token = encrypt_value("other", key_path=other_key)

    with pytest.raises(DataEncryptionError, match="Invalid or tampered Fernet token"):
        decrypt_value(other_token)


# Verifica che file chiave mancante, vuoto o malformato sollevi DataEncryptionError.
def test_invalid_or_missing_key_file_raises(tmp_path: Path) -> None:
    with pytest.raises(DataEncryptionError):
        encrypt_value("x", key_path=tmp_path / "missing_key")

    empty_key = tmp_path / "empty_key"
    empty_key.write_text("", encoding="utf-8")
    with pytest.raises(DataEncryptionError):
        encrypt_value("x", key_path=empty_key)

    bad_key = tmp_path / "bad_key"
    bad_key.write_text("not-a-valid-fernet-key", encoding="utf-8")
    with pytest.raises(DataEncryptionError):
        encrypt_value("x", key_path=bad_key)


# Verifica il rifiuto di NaN in encrypt_json e di JSON malformato in decrypt_json.
def test_encrypt_and_decrypt_json_reject_invalid_payloads(temp_data_key: Path) -> None:
    with pytest.raises(DataEncryptionError, match="strict JSON"):
        encrypt_json({"value": float("nan")})

    not_json_tok = encrypt_value("{invalid-json")
    with pytest.raises(DataEncryptionError, match="not valid JSON"):
        decrypt_json(not_json_tok)


# Verifica l'ordine di priorità nella ricerca di data_key (esplicito > env > Docker secret > locale).
def test_resolve_key_path_fallback_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    explicit = tmp_path / "explicit_key"
    env_key = tmp_path / "env_key"
    docker_key = tmp_path / "docker_secret_key"
    local_key = tmp_path / "local_secret_key"

    monkeypatch.setattr(encryption_mod, "_DOCKER_SECRET_PATH", docker_key)
    monkeypatch.setattr(encryption_mod, "_LOCAL_SECRET_PATH", local_key)
    monkeypatch.delenv("DATA_KEY_PATH", raising=False)

    assert encryption_mod._resolve_key_path() == local_key

    docker_key.write_bytes(Fernet.generate_key())
    assert encryption_mod._resolve_key_path() == docker_key

    monkeypatch.setenv("DATA_KEY_PATH", str(env_key))
    assert encryption_mod._resolve_key_path() == env_key

    assert encryption_mod._resolve_key_path(explicit) == explicit
