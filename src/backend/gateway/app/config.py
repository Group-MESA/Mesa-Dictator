"""Configuration loading and validation for the Application Programming Interface (API) Gateway."""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


class ConfigError(RuntimeError):
    """Raised when required gateway configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class GatewaySettings:
    """Immutable runtime configuration settings for the API Gateway."""

    service_name: str = "gateway"
    port: int = 8443
    registration_url: str = "https://registration:8001"
    login_url: str = "https://login:8002"
    cards_team_url: str = "https://cards_team:8003"
    duels_url: str = "https://duels:8004"
    ca_cert_path: Path = Path("/app/secrets/ca.crt")
    tls_cert_path: Path = Path("/app/secrets/gateway.crt")
    tls_key_path: Path = Path("/app/secrets/gateway.key")
    jwt_public_key_path: Path = Path("/app/secrets/jwt_public.pem")
    jwt_public_key_pem: str = ""
    internal_service_token: str = ""
    allowed_origins: tuple[str, ...] = (
        "https://localhost:4173",
        "http://localhost:4173",
    )
    auth_rate_limit_requests: int = 200
    auth_rate_limit_window_seconds: int = 60
    session_cache_ttl_seconds: float = 0.0
    upstream_timeout_seconds: float = 10.0
    # 2 mebibytes (MiB) avatar limit plus multipart overhead (2.5 MiB total).
    max_avatar_upload_bytes: int = 2_621_440
    # Default 1 mebibyte (MiB) limit for regular request bodies.
    max_request_body_bytes: int = 1_048_576
    log_buffer_maxlen: int = 1000

    def upstream_base_url(self, service: str) -> str:
        """Return the Hypertext Transfer Protocol Secure (HTTPS) base Uniform Resource Locator (URL) for an upstream service."""
        match service:
            case "registration":
                return self.registration_url
            case "login":
                return self.login_url
            case "cards_team":
                return self.cards_team_url
            case "duels":
                return self.duels_url
            case _:
                raise ConfigError(f"Unsupported upstream service target: {service!r}")


def _parse_positive_int(
    raw: str | None,
    *,
    default: int,
    env_name: str,
    maximum: int | None = None,
) -> int:
    """Parse a positive integer environment variable with an optional upper bound."""
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"Invalid integer value for {env_name}: {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"{env_name} must be greater than 0, got {value}.")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{env_name} must be at most {maximum}, got {value}.")
    return value


def _parse_positive_float(raw: str | None, *, default: float, env_name: str) -> float:
    """Parse a finite positive float environment variable."""
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"Invalid float value for {env_name}: {raw!r}") from exc
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(
            f"{env_name} must be a finite number greater than 0, got {value}."
        )
    return value


def _validate_https_url(raw: str, *, env_name: str) -> str:
    """Validate that an upstream service Uniform Resource Locator (URL) uses HTTPS and specifies a host."""
    cleaned = raw.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if (
        not cleaned.startswith("https://")
        or parsed.scheme != "https"
        or not parsed.netloc
    ):
        raise ConfigError(
            f"{env_name} must be a valid HTTPS URL starting with 'https://', got {raw!r}."
        )
    return cleaned


def _parse_allowed_origins(
    raw: str | None,
    *,
    default: tuple[str, ...],
) -> tuple[str, ...]:
    """Parse comma-separated Cross-Origin Resource Sharing (CORS) origins and reject wildcard entries."""
    if raw is None:
        return default
    origins = tuple(item.strip().rstrip("/") for item in raw.split(",") if item.strip())
    if not origins:
        raise ConfigError(
            "ALLOWED_ORIGIN / ALLOWED_ORIGINS cannot be empty when explicitly set."
        )
    if "*" in origins:
        raise ConfigError(
            "Wildcard '*' is not allowed in ALLOWED_ORIGIN; specify explicit frontend origins."
        )
    return origins


def _load_internal_credential(source: Mapping[str, str]) -> str:
    """Load INTERNAL_SERVICE_TOKEN from the environment or a referenced secret file."""
    match source.get("INTERNAL_SERVICE_TOKEN"):
        case str(direct_raw) if direct_raw.strip():
            return direct_raw.strip()
        case _:
            pass

    file_env = source.get("INTERNAL_SERVICE_TOKEN_FILE", "").strip()
    if file_env:
        cred_path = Path(file_env)
        if not cred_path.is_file():
            raise ConfigError(
                f"INTERNAL_SERVICE_TOKEN_FILE does not exist: {cred_path}"
            )
        file_value = cred_path.read_text(encoding="utf-8").strip()
        if file_value:
            return file_value
        raise ConfigError(f"INTERNAL_SERVICE_TOKEN_FILE is empty: {cred_path}")

    raise ConfigError(
        "INTERNAL_SERVICE_TOKEN (from secrets/backend.env or INTERNAL_SERVICE_TOKEN_FILE) is required."
    )


def _validate_jwt_public_key_pem(pem_text: str) -> str:
    """Verify that the JSON Web Token (JWT) public key is a valid Rivest-Shamir-Adleman (RSA) Privacy-Enhanced Mail (PEM) key."""
    if (
        "-----BEGIN PUBLIC KEY-----" not in pem_text
        and "-----BEGIN RSA PUBLIC KEY-----" not in pem_text
    ):
        raise ConfigError(
            "Invalid JWT public key PEM: expected a PEM-encoded RSA public key."
        )
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
    except ImportError:  # pragma: no cover - cryptography is pinned in requirements.txt
        return pem_text

    try:
        loaded_key = serialization.load_pem_public_key(pem_text.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise ConfigError("Invalid or corrupted JWT public key PEM.") from exc
    if not isinstance(loaded_key, rsa.RSAPublicKey):
        raise ConfigError("JWT public key must be an RSA key for RS256 verification.")
    return pem_text


def _load_jwt_public_key(
    source: Mapping[str, str],
    *,
    jwt_public_key_path: Path,
) -> str:
    """Load and validate the RSA JSON Web Token (JWT) public key from environment variables or a Privacy-Enhanced Mail (PEM) file."""
    raw_pem = source.get("JWT_PUBLIC_KEY_PEM", "").strip()
    if raw_pem:
        normalized_pem = (
            raw_pem.replace("\\n", "\n")
            if "\\n" in raw_pem and "\n" not in raw_pem
            else raw_pem
        )
        return _validate_jwt_public_key_pem(normalized_pem)

    if jwt_public_key_path.is_file():
        file_pem = jwt_public_key_path.read_text(encoding="utf-8").strip()
        if file_pem:
            return _validate_jwt_public_key_pem(file_pem)

    raise ConfigError(
        "JWT public key missing: provide JWT_PUBLIC_KEY_PEM or an existing "
        f"JWT_PUBLIC_KEY_PATH ({jwt_public_key_path})."
    )


def load_settings(env: Mapping[str, str] | None = None) -> GatewaySettings:
    """Load and validate gateway settings from environment variables."""
    source: Mapping[str, str] = os.environ if env is None else env
    defaults = GatewaySettings()

    service_name = (
        source.get("SERVICE_NAME", defaults.service_name).strip()
        or defaults.service_name
    )
    port = _parse_positive_int(
        source.get("PORT"),
        default=defaults.port,
        env_name="PORT",
        maximum=65535,
    )

    registration_url = _validate_https_url(
        source.get("REGISTRATION_URL", defaults.registration_url),
        env_name="REGISTRATION_URL",
    )
    login_url = _validate_https_url(
        source.get("LOGIN_URL", defaults.login_url),
        env_name="LOGIN_URL",
    )
    cards_team_url = _validate_https_url(
        source.get("CARDS_TEAM_URL", defaults.cards_team_url),
        env_name="CARDS_TEAM_URL",
    )
    duels_url = _validate_https_url(
        source.get("DUELS_URL", defaults.duels_url),
        env_name="DUELS_URL",
    )

    ca_cert_raw = source.get("CA_CERT_PATH", str(defaults.ca_cert_path)).strip()
    if not ca_cert_raw:
        raise ConfigError("CA_CERT_PATH cannot be empty.")
    ca_cert_path = Path(ca_cert_raw)
    if not ca_cert_path.is_file():
        raise ConfigError(
            f"CA certificate file not found at CA_CERT_PATH: {ca_cert_path}"
        )

    tls_cert_path = Path(
        source.get("TLS_CERT_PATH", str(defaults.tls_cert_path)).strip()
    )
    tls_key_path = Path(source.get("TLS_KEY_PATH", str(defaults.tls_key_path)).strip())
    jwt_public_key_path = Path(
        source.get("JWT_PUBLIC_KEY_PATH", str(defaults.jwt_public_key_path)).strip()
    )

    auth_rate_limit_requests = _parse_positive_int(
        source.get("AUTH_RATE_LIMIT_REQUESTS"),
        default=defaults.auth_rate_limit_requests,
        env_name="AUTH_RATE_LIMIT_REQUESTS",
    )
    auth_rate_limit_window_seconds = _parse_positive_int(
        source.get("AUTH_RATE_LIMIT_WINDOW_SECONDS"),
        default=defaults.auth_rate_limit_window_seconds,
        env_name="AUTH_RATE_LIMIT_WINDOW_SECONDS",
    )
    raw_session_cache_ttl = source.get("SESSION_CACHE_TTL_SECONDS")
    if raw_session_cache_ttl is None or not raw_session_cache_ttl.strip():
        session_cache_ttl_seconds = defaults.session_cache_ttl_seconds
    else:
        try:
            session_cache_ttl_seconds = float(raw_session_cache_ttl.strip())
        except ValueError as exc:
            raise ConfigError(
                f"Invalid float value for SESSION_CACHE_TTL_SECONDS: {raw_session_cache_ttl!r}"
            ) from exc
        if (
            not math.isfinite(session_cache_ttl_seconds)
            or session_cache_ttl_seconds < 0
        ):
            raise ConfigError("SESSION_CACHE_TTL_SECONDS must be a finite number >= 0.")
    upstream_timeout_seconds = _parse_positive_float(
        source.get("UPSTREAM_TIMEOUT_SECONDS"),
        default=defaults.upstream_timeout_seconds,
        env_name="UPSTREAM_TIMEOUT_SECONDS",
    )
    max_avatar_upload_bytes = _parse_positive_int(
        source.get("MAX_AVATAR_UPLOAD_BYTES"),
        default=defaults.max_avatar_upload_bytes,
        env_name="MAX_AVATAR_UPLOAD_BYTES",
    )
    max_request_body_bytes = _parse_positive_int(
        source.get("MAX_REQUEST_BODY_BYTES"),
        default=defaults.max_request_body_bytes,
        env_name="MAX_REQUEST_BODY_BYTES",
    )
    log_buffer_maxlen = _parse_positive_int(
        source.get("LOG_BUFFER_MAXLEN"),
        default=defaults.log_buffer_maxlen,
        env_name="LOG_BUFFER_MAXLEN",
    )

    # Accept both ALLOWED_ORIGIN and ALLOWED_ORIGINS.
    raw_origins = source.get("ALLOWED_ORIGINS")
    if raw_origins is None:
        raw_origins = source.get("ALLOWED_ORIGIN")
    allowed_origins = _parse_allowed_origins(
        raw_origins, default=defaults.allowed_origins
    )

    internal_cred = _load_internal_credential(source)
    jwt_public_key_pem = _load_jwt_public_key(
        source,
        jwt_public_key_path=jwt_public_key_path,
    )

    return GatewaySettings(
        service_name=service_name,
        port=port,
        registration_url=registration_url,
        login_url=login_url,
        cards_team_url=cards_team_url,
        duels_url=duels_url,
        ca_cert_path=ca_cert_path,
        tls_cert_path=tls_cert_path,
        tls_key_path=tls_key_path,
        jwt_public_key_path=jwt_public_key_path,
        jwt_public_key_pem=jwt_public_key_pem,
        internal_service_token=internal_cred,
        allowed_origins=allowed_origins,
        auth_rate_limit_requests=auth_rate_limit_requests,
        auth_rate_limit_window_seconds=auth_rate_limit_window_seconds,
        session_cache_ttl_seconds=session_cache_ttl_seconds,
        upstream_timeout_seconds=upstream_timeout_seconds,
        max_avatar_upload_bytes=max_avatar_upload_bytes,
        max_request_body_bytes=max_request_body_bytes,
        log_buffer_maxlen=log_buffer_maxlen,
    )
