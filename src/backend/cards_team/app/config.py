"""Environment settings loader for the Cards & Team service."""

from __future__ import annotations

import base64
import binascii
import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

DEFAULT_SQLITE_PATH = "/app/db/cards_team.db"
DEFAULT_CATALOG_PATH = "/app/cards/catalog.json"
DEFAULT_CARDS_IMG_DIR = "/app/cards/img"
DEFAULT_AVATARS_DIR = "/app/avatars"
DEFAULT_AVATAR_MAX_BYTES = 2 * 1024 * 1024  # 2 mebibytes (MiB)
DEFAULT_LOG_BUFFER_MAX_EVENTS = 1000
MIN_MASTER_KEY_BYTES = 16


class ConfigurationError(RuntimeError):
    """Raised on missing or invalid configuration."""


def decode_master_key(raw_key: str) -> bytes:
    """Decode the database master key (DB_MASTER_KEY) from URL-safe Base64 or raw Unicode Transformation Format 8-bit (UTF-8) bytes."""
    stripped = raw_key.strip()
    if not stripped:
        raise ConfigurationError("DB_MASTER_KEY must not be empty.")

    # Try URL-safe Base64 first (the format produced by generate_secrets.py).
    padded = stripped + "=" * (-len(stripped) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, UnicodeEncodeError, binascii.Error):
        decoded = b""

    if len(decoded) >= 32:
        return decoded

    raw_bytes = stripped.encode("utf-8")
    if len(raw_bytes) < MIN_MASTER_KEY_BYTES:
        raise ConfigurationError(
            f"DB_MASTER_KEY must provide at least {MIN_MASTER_KEY_BYTES} bytes of key material."
        )
    return raw_bytes


class Settings(BaseModel):
    """Validated runtime configuration for the Cards & Team service."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    sqlite_path: Path
    catalog_path: Path
    cards_img_dir: Path
    avatars_dir: Path
    jwt_public_key_path: Path
    db_master_key: bytes = Field(min_length=MIN_MASTER_KEY_BYTES)
    internal_service_token: str = Field(min_length=1)
    avatar_max_bytes: int = Field(
        default=DEFAULT_AVATAR_MAX_BYTES, ge=1024, le=10 * 1024 * 1024
    )
    log_buffer_max_events: int = Field(
        default=DEFAULT_LOG_BUFFER_MAX_EVENTS, ge=1, le=10000
    )


def _require_non_empty_env(source: Mapping[str, str], name: str) -> str:
    """Read a required non-empty environment variable."""
    value = source.get(name)
    if value is None or not value.strip():
        raise ConfigurationError(
            f"Missing or empty required environment variable: {name}."
        )
    return value.strip()


def _parse_int_env(
    raw: str | None,
    *,
    default: int,
    name: str,
    minimum: int,
    maximum: int,
) -> int:
    """Parse an integer environment variable within [minimum, maximum]."""
    match raw:
        case None:
            return default
        case str() as text if not text.strip():
            return default
        case str() as text:
            try:
                parsed = int(text.strip())
            except ValueError as exc:
                raise ConfigurationError(f"Invalid integer value for {name}.") from exc
            if parsed < minimum or parsed > maximum:
                raise ConfigurationError(
                    f"{name} must be between {minimum} and {maximum}."
                )
            return parsed
        case _:
            raise ConfigurationError(f"Invalid integer value for {name}.")


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Load and validate runtime settings from environment variables."""
    source = os.environ if env is None else env

    sqlite_path = Path(
        source.get("SQLITE_PATH", DEFAULT_SQLITE_PATH).strip() or DEFAULT_SQLITE_PATH
    )
    catalog_path = Path(
        source.get("CATALOG_PATH", DEFAULT_CATALOG_PATH).strip() or DEFAULT_CATALOG_PATH
    )
    cards_img_dir = Path(
        source.get("CARDS_IMG_DIR", DEFAULT_CARDS_IMG_DIR).strip()
        or DEFAULT_CARDS_IMG_DIR
    )
    avatars_dir = Path(
        source.get("AVATARS_DIR", DEFAULT_AVATARS_DIR).strip() or DEFAULT_AVATARS_DIR
    )

    jwt_pub_raw = _require_non_empty_env(source, "JWT_PUBLIC_KEY_PATH")
    db_master_key_raw = _require_non_empty_env(source, "DB_MASTER_KEY")
    internal_service_token = _require_non_empty_env(source, "INTERNAL_SERVICE_TOKEN")

    jwt_public_key_path = Path(jwt_pub_raw)
    if not jwt_public_key_path.is_file():
        raise ConfigurationError(
            f"JWT_PUBLIC_KEY_PATH file does not exist: {jwt_public_key_path}."
        )
    if not catalog_path.is_file():
        raise ConfigurationError(f"CATALOG_PATH file does not exist: {catalog_path}.")
    if not cards_img_dir.is_dir():
        raise ConfigurationError(
            f"CARDS_IMG_DIR directory does not exist: {cards_img_dir}."
        )

    db_master_key = decode_master_key(db_master_key_raw)
    avatar_max_bytes = _parse_int_env(
        source.get("AVATAR_MAX_BYTES"),
        default=DEFAULT_AVATAR_MAX_BYTES,
        name="AVATAR_MAX_BYTES",
        minimum=1024,
        maximum=10 * 1024 * 1024,
    )
    log_buffer_max_events = _parse_int_env(
        source.get("LOG_BUFFER_MAX_EVENTS"),
        default=DEFAULT_LOG_BUFFER_MAX_EVENTS,
        name="LOG_BUFFER_MAX_EVENTS",
        minimum=1,
        maximum=10000,
    )

    try:
        return Settings(
            sqlite_path=sqlite_path,
            catalog_path=catalog_path,
            cards_img_dir=cards_img_dir,
            avatars_dir=avatars_dir,
            jwt_public_key_path=jwt_public_key_path,
            db_master_key=db_master_key,
            internal_service_token=internal_service_token,
            avatar_max_bytes=avatar_max_bytes,
            log_buffer_max_events=log_buffer_max_events,
        )
    except ValidationError as exc:
        raise ConfigurationError("Invalid Cards & Team configuration.") from exc
