"""Symmetric at-rest encryption helpers backed by Fernet."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

_DOCKER_SECRET_PATH = Path("/run/secrets/data_key")
_LOCAL_SECRET_PATH = Path(__file__).resolve().parent.parent / "secrets" / "data_key"


class DataEncryptionError(ValueError):
    """Raised when loading the Fernet key or encrypting/decrypting data fails."""


def _resolve_key_path(key_path: str | Path | None = None) -> Path:
    if key_path is not None:
        return Path(key_path)
    env_path = os.environ.get("DATA_KEY_PATH")
    if env_path:
        return Path(env_path)
    if _DOCKER_SECRET_PATH.is_file():
        return _DOCKER_SECRET_PATH
    return _LOCAL_SECRET_PATH


def load_data_key(key_path: str | Path | None = None) -> bytes:
    """Load the Fernet key from Docker secrets, env override, or local secrets/."""
    resolved = _resolve_key_path(key_path)
    try:
        raw_key = resolved.read_bytes().strip()
    except OSError as exc:
        raise DataEncryptionError(f"Unable to read data encryption key at {resolved}: {exc}") from exc

    if not raw_key:
        raise DataEncryptionError(f"Data encryption key at {resolved} is empty")
    return raw_key


def get_fernet(key_path: str | Path | None = None) -> Fernet:
    """Create a Fernet instance configured with the resolved data encryption key."""
    key = load_data_key(key_path)
    try:
        return Fernet(key)
    except (TypeError, ValueError) as exc:
        raise DataEncryptionError(f"Invalid Fernet data encryption key: {exc}") from exc


def _to_bytes(value: str | bytes, label: str) -> bytes:
    if isinstance(value, str):
        return value.encode("utf-8")
    if isinstance(value, bytes):
        return value
    raise DataEncryptionError(f"{label} must be str or bytes")


def encrypt_value(plaintext: str | bytes, key_path: str | Path | None = None) -> str:
    """Encrypt a string or bytes payload and return a UTF-8 Fernet token."""
    raw = _to_bytes(plaintext, "Plaintext")
    fernet = get_fernet(key_path)
    return fernet.encrypt(raw).decode("utf-8")


def decrypt_value(token: str | bytes, key_path: str | Path | None = None) -> str:
    """Decrypt a Fernet token back into a UTF-8 string."""
    raw_token = _to_bytes(token, "Token")
    fernet = get_fernet(key_path)
    try:
        decrypted = fernet.decrypt(raw_token)
    except InvalidToken as exc:
        raise DataEncryptionError("Invalid or tampered Fernet token") from exc

    try:
        return decrypted.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DataEncryptionError("Decrypted payload is not valid UTF-8") from exc


def encrypt_json(payload: Any, key_path: str | Path | None = None) -> str:
    """Serialize a JSON-compatible payload (rejecting NaN/Infinity) and encrypt it."""
    try:
        serialized = json.dumps(payload, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise DataEncryptionError(f"Payload is not valid strict JSON: {exc}") from exc
    return encrypt_value(serialized, key_path=key_path)


def decrypt_json(token: str | bytes, key_path: str | Path | None = None) -> Any:
    """Decrypt a Fernet token and deserialize its JSON content."""
    plaintext = decrypt_value(token, key_path=key_path)
    try:
        return json.loads(plaintext)
    except json.JSONDecodeError as exc:
        raise DataEncryptionError(f"Decrypted payload is not valid JSON: {exc}") from exc
