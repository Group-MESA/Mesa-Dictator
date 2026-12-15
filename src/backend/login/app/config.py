"""Configuration loader for the Login service."""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

MIN_SECRET_LENGTH = 8
DEFAULT_JWT_TTL_SECONDS = 1800
MIN_JWT_TTL_SECONDS = 60
MAX_JWT_TTL_SECONDS = 86_400
DEFAULT_JWT_KEY_ID = "mesa-rs256-1"
DEFAULT_BF_TTL_SECONDS = 5.0
DEFAULT_REGISTRATION_TIMEOUT_SECONDS = 5.0
DEFAULT_LOG_BUFFER_MAXLEN = 1000


@dataclass(frozen=True, slots=True)
class Settings:
    """Validated runtime configuration for the Login service."""

    service_name: str
    redis_url: str
    registration_url: str
    ca_cert_path: Path
    jwt_private_key_path: Path
    jwt_public_key_path: Path
    jwt_ttl_seconds: int
    jwt_key_id: str
    internal_service_token: str = field(repr=False)
    tls_cert_path: Path
    tls_key_path: Path
    bf_ttl_seconds: float
    registration_timeout_seconds: float
    log_buffer_maxlen: int


def _read_text_file(file_path: Path, key: str) -> str:
    """Read and strip text from a configuration file."""
    if not file_path.is_file():
        raise RuntimeError(f"Configuration file for {key} does not exist: {file_path}")
    try:
        return file_path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError(
            f"Unable to read file for {key} ({file_path}): {exc}"
        ) from exc


def _resolve_required_secret(env: Mapping[str, str], key: str, file_key: str) -> str:
    """Read a required secret from an environment variable or its *_FILE path."""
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
            secret = _read_text_file(Path(path_str), key)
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
    """Read an optional string from an environment variable, a *_FILE path, or a default value."""
    raw_value = env.get(key)
    raw_file = env.get(file_key)

    direct = raw_value.strip() if raw_value is not None else ""
    file_str = raw_file.strip() if raw_file is not None else ""

    match (direct, file_str):
        case (val, _) if val:
            resolved = val
        case ("", path_str) if path_str:
            resolved = _read_text_file(Path(path_str), key)
        case _:
            resolved = default

    if not resolved:
        raise RuntimeError(f"Configuration {key} cannot be empty.")
    return resolved


def _parse_int(env: Mapping[str, str], key: str, default: int) -> int:
    """Parse an integer environment variable or fall back to a default value."""
    raw = env.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise RuntimeError(f"Invalid integer for {key}: {raw!r}") from exc


def _parse_positive_float(env: Mapping[str, str], key: str, default: float) -> float:
    """Parse a positive finite floating-point environment variable or fall back to a default value."""
    raw = env.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise RuntimeError(f"Invalid float for {key}: {raw!r}") from exc
    if not math.isfinite(value) or value <= 0.0:
        raise RuntimeError(f"{key} must be a finite positive number.")
    return value


def _parse_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    """Parse a boolean environment variable or fall back to a default value."""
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
    """Validate that a Redis Uniform Resource Locator (URL) uses redis:// or rediss:// with a host."""
    cleaned = redis_url.strip()
    parsed = urlsplit(cleaned)
    match (parsed.scheme, parsed.hostname):
        case ("redis" | "rediss", host) if host:
            return cleaned
        case _:
            raise RuntimeError(
                f"Invalid REDIS_URL {redis_url!r}: expected redis:// or rediss:// with host."
            )


def _validate_https_url(url: str, key: str) -> str:
    """Validate a Hypertext Transfer Protocol Secure (HTTPS) service Uniform Resource Locator (URL) and strip any trailing slash."""
    cleaned = url.strip()
    parsed = urlsplit(cleaned)
    match (parsed.scheme, parsed.hostname, parsed.query, parsed.fragment):
        case ("https", host, "", "") if host:
            normalized_path = parsed.path.rstrip("/")
            return urlunsplit((parsed.scheme, parsed.netloc, normalized_path, "", ""))
        case _:
            raise RuntimeError(
                f"Invalid {key} {url!r}: expected https:// URL with host and no query/fragment."
            )


def _resolve_file_path(env: Mapping[str, str], key: str, default: str) -> Path:
    """Resolve a file path from an environment variable and ensure it is not a directory."""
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
    require_jwt_keys: bool | None = None,
) -> Settings:
    """Load and validate Login configuration, including Transport Layer Security (TLS), Certificate Authority (CA), JSON Web Token (JWT), and Bloom Filter Time-To-Live (TTL) settings."""
    source = os.environ if env is None else env

    redis_url = _validate_redis_url(
        source.get("REDIS_URL", "redis://login-redis:6379/0")
    )
    registration_url = _validate_https_url(
        source.get("REGISTRATION_URL", "https://registration:8001"),
        "REGISTRATION_URL",
    )

    ca_cert_path = _resolve_file_path(source, "CA_CERT_PATH", "/app/secrets/ca.crt")
    jwt_private_key_path = _resolve_file_path(
        source, "JWT_PRIVATE_KEY_PATH", "/app/secrets/jwt_private.pem"
    )
    jwt_public_key_path = _resolve_file_path(
        source, "JWT_PUBLIC_KEY_PATH", "/app/secrets/jwt_public.pem"
    )
    tls_cert_path = _resolve_file_path(
        source, "TLS_CERT_PATH", "/app/secrets/login.crt"
    )
    tls_key_path = _resolve_file_path(source, "TLS_KEY_PATH", "/app/secrets/login.key")

    internal_service_token = _resolve_required_secret(
        source, "INTERNAL_SERVICE_TOKEN", "INTERNAL_SERVICE_TOKEN_FILE"
    )

    must_check_tls = (
        _parse_bool(source, "REQUIRE_TLS_FILES", True)
        if require_tls_files is None
        else require_tls_files
    )
    if must_check_tls:
        if not ca_cert_path.is_file():
            raise RuntimeError(f"CA certificate file not found: {ca_cert_path}")
        if not tls_cert_path.is_file():
            raise RuntimeError(f"TLS certificate file not found: {tls_cert_path}")
        if not tls_key_path.is_file():
            raise RuntimeError(f"TLS private key file not found: {tls_key_path}")

    must_check_jwt = (
        _parse_bool(source, "REQUIRE_JWT_KEYS", True)
        if require_jwt_keys is None
        else require_jwt_keys
    )
    if must_check_jwt:
        if not jwt_private_key_path.is_file():
            raise RuntimeError(
                f"JWT private key file not found: {jwt_private_key_path}"
            )
        if not jwt_public_key_path.is_file():
            raise RuntimeError(f"JWT public key file not found: {jwt_public_key_path}")

    jwt_ttl_seconds = _parse_int(source, "JWT_TTL_SECONDS", DEFAULT_JWT_TTL_SECONDS)
    if jwt_ttl_seconds < MIN_JWT_TTL_SECONDS or jwt_ttl_seconds > MAX_JWT_TTL_SECONDS:
        raise RuntimeError(
            "JWT_TTL_SECONDS must be between "
            f"{MIN_JWT_TTL_SECONDS} and {MAX_JWT_TTL_SECONDS}."
        )

    jwt_key_id = _resolve_optional_text(
        source, "JWT_KEY_ID", "JWT_KEY_ID_FILE", DEFAULT_JWT_KEY_ID
    )

    bf_ttl_seconds = _parse_positive_float(
        source, "BF_TTL_SECONDS", DEFAULT_BF_TTL_SECONDS
    )
    registration_timeout_seconds = _parse_positive_float(
        source, "REGISTRATION_TIMEOUT_SECONDS", DEFAULT_REGISTRATION_TIMEOUT_SECONDS
    )

    log_buffer_maxlen = _parse_int(
        source, "LOG_BUFFER_MAXLEN", DEFAULT_LOG_BUFFER_MAXLEN
    )
    if log_buffer_maxlen < 10:
        raise RuntimeError("LOG_BUFFER_MAXLEN must be at least 10.")

    return Settings(
        service_name="login",
        redis_url=redis_url,
        registration_url=registration_url,
        ca_cert_path=ca_cert_path,
        jwt_private_key_path=jwt_private_key_path,
        jwt_public_key_path=jwt_public_key_path,
        jwt_ttl_seconds=jwt_ttl_seconds,
        jwt_key_id=jwt_key_id,
        internal_service_token=internal_service_token,
        tls_cert_path=tls_cert_path,
        tls_key_path=tls_key_path,
        bf_ttl_seconds=bf_ttl_seconds,
        registration_timeout_seconds=registration_timeout_seconds,
        log_buffer_maxlen=log_buffer_maxlen,
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Login service configuration."""
    return load_settings()
