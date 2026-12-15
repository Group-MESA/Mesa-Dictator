"""Environment configuration loader for the duels service."""

from __future__ import annotations

import base64
import binascii
import math
import os
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, ValidationError

DEFAULT_REDIS_URL = "redis://duels-redis:6379/0"
DEFAULT_SQLITE_PATH = "/app/db/duels.db"
DEFAULT_CARDS_TEAM_URL = "https://cards_team:8003"
DEFAULT_CATALOG_PATH = "/app/cards/catalog.json"
DEFAULT_LOG_BUFFER_MAX_EVENTS = 1000
DEFAULT_HTTP_TIMEOUT_SECONDS = 5.0
MIN_MASTER_KEY_BYTES = 16


class ConfigurationError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


def decode_master_key(raw_key: str) -> bytes:
    """Decode DB_MASTER_KEY from URL-safe Base64 or raw Unicode Transformation Format 8-bit (UTF-8) bytes."""
    stripped = raw_key.strip()
    if not stripped:
        raise ConfigurationError("DB_MASTER_KEY must not be empty.")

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


def validate_https_url(raw_url: str, *, name: str) -> str:
    """Validate that an internal service Uniform Resource Locator (URL) uses https://."""
    clean = raw_url.strip().rstrip("/")
    parsed = urlparse(clean)
    if (
        not clean.startswith("https://")
        or parsed.scheme != "https"
        or not parsed.netloc
    ):
        raise ConfigurationError(f"{name} must use https:// with a valid host.")
    return clean


class Settings(BaseModel):
    """Runtime configuration for the duels service."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    redis_url: str = Field(min_length=1)
    sqlite_path: Path
    cards_team_url: str = Field(min_length=1)
    catalog_path: Path
    ca_cert_path: Path
    jwt_public_key_path: Path
    db_master_key: bytes = Field(min_length=MIN_MASTER_KEY_BYTES)
    internal_service_token: str = Field(min_length=1)
    http_timeout_seconds: float = Field(default=DEFAULT_HTTP_TIMEOUT_SECONDS, gt=0)
    log_buffer_max_events: int = Field(
        default=DEFAULT_LOG_BUFFER_MAX_EVENTS, ge=1, le=10000
    )


def _require_non_empty_env(source: Mapping[str, str], name: str) -> str:
    """Read a required environment variable and reject missing or blank values."""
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
    """Parse an optional bounded integer environment variable with a default fallback."""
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


def _parse_float_env(raw: str | None, *, default: float, name: str) -> float:
    """Parse an optional positive finite floating-point environment variable with a default fallback."""
    match raw:
        case None:
            return default
        case str() as text if not text.strip():
            return default
        case str() as text:
            try:
                parsed = float(text.strip())
            except ValueError as exc:
                raise ConfigurationError(f"Invalid float value for {name}.") from exc
            if not math.isfinite(parsed) or parsed <= 0:
                raise ConfigurationError(f"{name} must be a finite positive number.")
            return parsed
        case _:
            raise ConfigurationError(f"Invalid float value for {name}.")


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Load and validate service settings from environment variables, including Certificate Authority (CA) and JSON Web Token (JWT) key paths."""
    source = os.environ if env is None else env

    redis_url = source.get("REDIS_URL", DEFAULT_REDIS_URL).strip() or DEFAULT_REDIS_URL
    sqlite_path = Path(
        source.get("SQLITE_PATH", DEFAULT_SQLITE_PATH).strip() or DEFAULT_SQLITE_PATH
    )
    cards_team_url = validate_https_url(
        source.get("CARDS_TEAM_URL", DEFAULT_CARDS_TEAM_URL).strip()
        or DEFAULT_CARDS_TEAM_URL,
        name="CARDS_TEAM_URL",
    )
    catalog_path = Path(
        source.get("CATALOG_PATH", DEFAULT_CATALOG_PATH).strip() or DEFAULT_CATALOG_PATH
    )

    ca_cert_path = Path(_require_non_empty_env(source, "CA_CERT_PATH"))
    jwt_public_key_path = Path(_require_non_empty_env(source, "JWT_PUBLIC_KEY_PATH"))
    db_master_key = decode_master_key(_require_non_empty_env(source, "DB_MASTER_KEY"))
    internal_service_token = _require_non_empty_env(source, "INTERNAL_SERVICE_TOKEN")

    if not ca_cert_path.is_file():
        raise ConfigurationError(f"CA_CERT_PATH file does not exist: {ca_cert_path}.")
    if not jwt_public_key_path.is_file():
        raise ConfigurationError(
            f"JWT_PUBLIC_KEY_PATH file does not exist: {jwt_public_key_path}."
        )
    if not catalog_path.is_file():
        raise ConfigurationError(f"CATALOG_PATH file does not exist: {catalog_path}.")

    http_timeout_seconds = _parse_float_env(
        source.get("HTTP_TIMEOUT_SECONDS"),
        default=DEFAULT_HTTP_TIMEOUT_SECONDS,
        name="HTTP_TIMEOUT_SECONDS",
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
            redis_url=redis_url,
            sqlite_path=sqlite_path,
            cards_team_url=cards_team_url,
            catalog_path=catalog_path,
            ca_cert_path=ca_cert_path,
            jwt_public_key_path=jwt_public_key_path,
            db_master_key=db_master_key,
            internal_service_token=internal_service_token,
            http_timeout_seconds=http_timeout_seconds,
            log_buffer_max_events=log_buffer_max_events,
        )
    except ValidationError as exc:
        raise ConfigurationError("Invalid Duels configuration.") from exc
