"""Environment-based configuration loader for the registration service."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

MIN_SECRET_LENGTH = 8
MIN_PBKDF2_ITERATIONS = 100_000
DEFAULT_BF_BIT_SIZE = 8192
DEFAULT_BF_HASH_COUNT = 5
DEFAULT_BF_SALT = "mesa-registration-bf-v1"
DEFAULT_PBKDF2_ITERATIONS = 600_000
DEFAULT_LOG_BUFFER_MAXLEN = 1000


@dataclass(frozen=True, slots=True)
class Settings:
    """Immutable runtime configuration settings for the registration service."""

    service_name: str
    sqlite_path: Path
    redis_url: str
    password_pepper: str = field(repr=False)
    internal_service_token: str = field(repr=False)
    tls_cert_path: Path
    tls_key_path: Path
    bf_bit_size: int
    bf_hash_count: int
    bf_salt: str
    pbkdf2_iterations: int
    log_buffer_maxlen: int


def _resolve_required_secret(env: Mapping[str, str], key: str, file_key: str) -> str:
    """Read a required secret from an environment variable or its corresponding *_FILE path."""
    raw_value = env.get(key)
    raw_file = env.get(file_key)

    direct = raw_value.strip() if raw_value is not None else ""
    file_str = raw_file.strip() if raw_file is not None else ""

    match (direct, file_str):
        case ("", ""):
            raise RuntimeError(f"Missing required secret: set {key} or {file_key}.")
        case (val, _) if val:
            secret = val
        case ("", path_str):
            secret_path = Path(path_str)
            if not secret_path.is_file():
                raise RuntimeError(
                    f"Secret file for {key} does not exist: {secret_path}"
                )
            try:
                secret = secret_path.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeDecodeError) as exc:
                raise RuntimeError(
                    f"Unable to read file for {key} ({secret_path}): {exc}"
                ) from exc
        case _:
            raise RuntimeError(f"Unable to resolve secret {key}.")

    if len(secret) < MIN_SECRET_LENGTH:
        raise RuntimeError(
            f"Secret {key} must be at least {MIN_SECRET_LENGTH} characters long."
        )
    return secret


def _resolve_optional_text(
    env: Mapping[str, str], key: str, file_key: str, default: str
) -> str:
    """Read an optional text setting from an environment variable, *_FILE path, or default value."""
    raw_value = env.get(key)
    raw_file = env.get(file_key)

    direct = raw_value.strip() if raw_value is not None else ""
    file_str = raw_file.strip() if raw_file is not None else ""

    match (direct, file_str):
        case (val, _) if val:
            resolved = val
        case ("", path_str) if path_str:
            file_path = Path(path_str)
            if not file_path.is_file():
                raise RuntimeError(
                    f"Configuration file for {key} not found: {file_path}"
                )
            try:
                resolved = file_path.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeDecodeError) as exc:
                raise RuntimeError(
                    f"Unable to read file for {key} ({file_path}): {exc}"
                ) from exc
        case ("", ""):
            resolved = default
        case _:
            resolved = default

    if not resolved:
        raise RuntimeError(f"Configuration {key} cannot be empty.")
    return resolved


def _parse_int(env: Mapping[str, str], key: str, default: int) -> int:
    """Parse an integer configuration value from an environment variable."""
    raw = env.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise RuntimeError(f"Invalid integer for {key}: {raw!r}") from exc


def _parse_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    """Parse a boolean configuration value from an environment variable."""
    raw = env.get(key)
    if raw is None or not raw.strip():
        return default

    match raw.strip().lower():
        case "1" | "true" | "yes" | "on":
            return True
        case "0" | "false" | "no" | "off":
            return False
        case other:
            raise RuntimeError(f"Invalid boolean for {key}: {other!r}")


def _validate_redis_url(redis_url: str) -> str:
    """Validate that REDIS_URL uses a redis:// or rediss:// Uniform Resource Locator (URL) with a host."""
    parsed = urlsplit(redis_url.strip())
    match (parsed.scheme, parsed.hostname):
        case ("redis" | "rediss", host) if host:
            return redis_url.strip()
        case _:
            raise RuntimeError(
                f"Invalid REDIS_URL {redis_url!r}: expected redis:// or rediss:// with host."
            )


def _resolve_file_path(env: Mapping[str, str], key: str, default: str) -> Path:
    """Resolve a file path from an environment variable and verify it is not a directory."""
    raw = env.get(key, default).strip()
    if not raw:
        raise RuntimeError(f"{key} cannot be empty.")
    path = Path(raw)
    if path.exists() and path.is_dir():
        raise RuntimeError(f"{key} must point to a file, not a directory: {path}")
    return path


def load_settings(
    env: Mapping[str, str] | None = None,
    *,
    require_tls_files: bool | None = None,
) -> Settings:
    """Load and validate service configuration, Transport Layer Security (TLS) paths, Bloom Filter settings, and Password-Based Key Derivation Function 2 (PBKDF2) iterations."""
    source = os.environ if env is None else env

    sqlite_path = _resolve_file_path(source, "SQLITE_PATH", "/app/db/registration.db")

    redis_url = _validate_redis_url(
        source.get("REDIS_URL", "redis://registration-redis:6379/0")
    )
    password_pepper = _resolve_required_secret(
        source, "PASSWORD_PEPPER", "PASSWORD_PEPPER_FILE"
    )
    internal_service_token = _resolve_required_secret(
        source, "INTERNAL_SERVICE_TOKEN", "INTERNAL_SERVICE_TOKEN_FILE"
    )

    tls_cert_path = _resolve_file_path(
        source, "TLS_CERT_PATH", "/app/secrets/registration.crt"
    )
    tls_key_path = _resolve_file_path(
        source, "TLS_KEY_PATH", "/app/secrets/registration.key"
    )

    must_check_tls = (
        _parse_bool(source, "REQUIRE_TLS_FILES", True)
        if require_tls_files is None
        else require_tls_files
    )
    if must_check_tls:
        if not tls_cert_path.is_file():
            raise RuntimeError(f"TLS certificate file not found: {tls_cert_path}")
        if not tls_key_path.is_file():
            raise RuntimeError(f"TLS private key file not found: {tls_key_path}")

    bf_bit_size = _parse_int(source, "BF_BIT_SIZE", DEFAULT_BF_BIT_SIZE)
    if bf_bit_size <= 0 or bf_bit_size % 8 != 0:
        raise RuntimeError("BF_BIT_SIZE must be a positive multiple of 8.")

    bf_hash_count = _parse_int(source, "BF_HASH_COUNT", DEFAULT_BF_HASH_COUNT)
    if bf_hash_count <= 0:
        raise RuntimeError("BF_HASH_COUNT must be a positive integer.")

    bf_salt = _resolve_optional_text(source, "BF_SALT", "BF_SALT_FILE", DEFAULT_BF_SALT)

    pbkdf2_iterations = _parse_int(
        source, "PBKDF2_ITERATIONS", DEFAULT_PBKDF2_ITERATIONS
    )
    if pbkdf2_iterations < MIN_PBKDF2_ITERATIONS:
        raise RuntimeError(
            f"PBKDF2_ITERATIONS must be at least {MIN_PBKDF2_ITERATIONS}."
        )

    log_buffer_maxlen = _parse_int(
        source, "LOG_BUFFER_MAXLEN", DEFAULT_LOG_BUFFER_MAXLEN
    )
    if log_buffer_maxlen < 10:
        raise RuntimeError("LOG_BUFFER_MAXLEN must be at least 10.")

    return Settings(
        service_name="registration",
        sqlite_path=sqlite_path,
        redis_url=redis_url,
        password_pepper=password_pepper,
        internal_service_token=internal_service_token,
        tls_cert_path=tls_cert_path,
        tls_key_path=tls_key_path,
        bf_bit_size=bf_bit_size,
        bf_hash_count=bf_hash_count,
        bf_salt=bf_salt,
        pbkdf2_iterations=pbkdf2_iterations,
        log_buffer_maxlen=log_buffer_maxlen,
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide cached service configuration."""
    return load_settings()
