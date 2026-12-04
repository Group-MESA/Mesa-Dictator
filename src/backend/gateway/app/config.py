"""Configuration loader for the Monster Tamers API Gateway.

Uses only the Python standard library so core logic and unit tests can run
without requiring FastAPI, Pydantic, or HTTPX on the host environment.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

# [PLACEHOLDER:SECRETS_PATHS]
# Valore esplicito usato SOLO in placeholder_mode=True finche' scripts/generate_secrets.py
# e compose.yaml non forniscono segreti e certificati reali in ./secrets/.
DEV_PLACEHOLDER_VALUE = "PLACEHOLDER-REPLACE-VIA-ENV"
DEV_PLACEHOLDER_PEM_BANNER = (
    "-----BEGIN PUBLIC KEY-----\n"
    f"{DEV_PLACEHOLDER_VALUE}\n"
    "-----END PUBLIC KEY-----"
)


class ConfigError(RuntimeError):
    """Raised when required gateway configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class GatewaySettings:
    """Immutable runtime settings for the API Gateway."""

    service_name: str = "gateway"
    # [PLACEHOLDER:UPSTREAM_URLS]
    # Hostname DNS interni di Docker Compose (compose.yaml ancora da integrare col team).
    # Verranno sovrascritti via env in compose.yaml (REGISTRATION_URL, LOGIN_URL, CARDS_TEAM_URL, DUELS_URL).
    registration_url: str = "https://registration:8001"
    login_url: str = "https://login:8002"
    cards_team_url: str = "https://cards_team:8003"
    duels_url: str = "https://duels:8004"
    # [PLACEHOLDER:SECRETS_PATHS]
    # Percorsi relativi al WORKDIR /app popolati via bind mount da ./secrets/ dopo scripts/generate_secrets.py.
    ca_cert_path: Path = Path("secrets/ca.crt")
    tls_cert_path: Path = Path("secrets/gateway.crt")
    tls_key_path: Path = Path("secrets/gateway.key")
    jwt_public_key_path: Path = Path("secrets/jwt_public.pem")
    jwt_public_key_pem: str = ""
    internal_service_token: str = ""
    # [PLACEHOLDER:CORS_ORIGINS]
    # Origin del frontend SvelteKit standalone (Enrico); da confermare prima del deploy finale.
    allowed_origins: tuple[str, ...] = (
        "https://localhost:4173",
        "http://localhost:4173",
    )
    auth_rate_limit_requests: int = 20
    auth_rate_limit_window_seconds: int = 60
    upstream_timeout_seconds: float = 10.0
    # [PLACEHOLDER:AVATAR_LIMIT]
    # Soglia anti-DoS del Gateway (2.5 MiB) per lasciare margine all'overhead multipart
    # rispetto al limite 2 MiB lato cards_team (Enrico).
    max_avatar_upload_bytes: int = 2_621_440
    log_buffer_maxlen: int = 1000
    placeholder_mode: bool = False
    skip_remote_session_check: bool = False

    def upstream_base_url(self, service: str) -> str:
        """Resolve the configured HTTPS base URL for an allowed upstream service."""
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


def _parse_bool(raw: str | None, *, default: bool, env_name: str) -> bool:
    if raw is None or not raw.strip():
        return default
    match raw.strip().lower():
        case "1" | "true" | "yes" | "on":
            return True
        case "0" | "false" | "no" | "off":
            return False
        case _:
            raise ConfigError(f"Invalid boolean value for {env_name}: {raw!r}")


def _parse_positive_int(raw: str | None, *, default: int, env_name: str) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"Invalid integer value for {env_name}: {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"{env_name} must be greater than 0, got {value}.")
    return value


def _parse_positive_float(raw: str | None, *, default: float, env_name: str) -> float:
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"Invalid float value for {env_name}: {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"{env_name} must be greater than 0, got {value}.")
    return value


def _validate_https_url(raw: str, *, env_name: str) -> str:
    cleaned = raw.strip().rstrip("/")
    if not cleaned.startswith("https://") or len(cleaned) <= len("https://"):
        raise ConfigError(
            f"{env_name} must be a valid HTTPS URL starting with 'https://', got {raw!r}."
        )
    return cleaned


def _parse_allowed_origins(
    raw: str | None,
    *,
    default: tuple[str, ...],
) -> tuple[str, ...]:
    if raw is None:
        return default
    origins = tuple(item.strip().rstrip("/") for item in raw.split(",") if item.strip())
    if not origins:
        raise ConfigError("ALLOWED_ORIGINS cannot be empty when explicitly set.")
    if "*" in origins:
        raise ConfigError(
            "Wildcard '*' is not allowed in ALLOWED_ORIGINS; specify explicit frontend origins."
        )
    return origins


def _load_internal_credential(
    source: Mapping[str, str],
    *,
    placeholder_mode: bool,
) -> str:
    direct_value = source.get("INTERNAL_SERVICE_TOKEN", "").strip()
    if direct_value:
        if not placeholder_mode and direct_value == DEV_PLACEHOLDER_VALUE:
            raise ConfigError(
                "Placeholder internal credential value is forbidden when GATEWAY_PLACEHOLDER_MODE=false."
            )
        return direct_value

    file_env = source.get("INTERNAL_SERVICE_TOKEN_FILE", "").strip()
    if file_env:
        cred_path = Path(file_env)
        if cred_path.is_file():
            file_value = cred_path.read_text(encoding="utf-8").strip()
            if file_value:
                if not placeholder_mode and file_value == DEV_PLACEHOLDER_VALUE:
                    raise ConfigError(
                        "Placeholder internal credential value is forbidden when GATEWAY_PLACEHOLDER_MODE=false."
                    )
                return file_value
        if not placeholder_mode:
            raise ConfigError(
                f"INTERNAL_SERVICE_TOKEN_FILE does not exist or is empty: {cred_path}"
            )

    if placeholder_mode:
        # [PLACEHOLDER:INTERNAL_SERVICE_TOKEN]
        # Fallback consentito solo con GATEWAY_PLACEHOLDER_MODE=true;
        # in compose.yaml va iniettato il token condiviso da ./secrets/ o .env.
        return DEV_PLACEHOLDER_VALUE

    raise ConfigError(
        "INTERNAL_SERVICE_TOKEN (or readable INTERNAL_SERVICE_TOKEN_FILE) is required."
    )


def _load_jwt_public_key(
    source: Mapping[str, str],
    *,
    jwt_public_key_path: Path,
    placeholder_mode: bool,
) -> str:
    raw_pem = source.get("JWT_PUBLIC_KEY_PEM", "").strip()
    if raw_pem:
        if "\\n" in raw_pem and "\n" not in raw_pem:
            return raw_pem.replace("\\n", "\n")
        return raw_pem

    if jwt_public_key_path.is_file():
        file_pem = jwt_public_key_path.read_text(encoding="utf-8").strip()
        if file_pem:
            return file_pem

    if placeholder_mode:
        # [PLACEHOLDER:JWT_PUBLIC_KEY]
        # Fallback consentito solo con GATEWAY_PLACEHOLDER_MODE=true prima che
        # scripts/generate_secrets.py generi secrets/jwt_public.pem per RS256.
        return DEV_PLACEHOLDER_PEM_BANNER

    raise ConfigError(
        "JWT public key missing: provide JWT_PUBLIC_KEY_PEM or an existing "
        f"JWT_PUBLIC_KEY_PATH ({jwt_public_key_path})."
    )


def load_settings(env: Mapping[str, str] | None = None) -> GatewaySettings:
    """Load and validate GatewaySettings from an env mapping or os.environ."""
    source: Mapping[str, str] = os.environ if env is None else env
    defaults = GatewaySettings()

    service_name = source.get("SERVICE_NAME", defaults.service_name).strip() or defaults.service_name

    placeholder_mode = _parse_bool(
        source.get("GATEWAY_PLACEHOLDER_MODE"),
        default=defaults.placeholder_mode,
        env_name="GATEWAY_PLACEHOLDER_MODE",
    )
    requested_skip_session = _parse_bool(
        source.get("GATEWAY_SKIP_REMOTE_SESSION_CHECK"),
        default=defaults.skip_remote_session_check,
        env_name="GATEWAY_SKIP_REMOTE_SESSION_CHECK",
    )
    skip_remote_session_check = placeholder_mode and requested_skip_session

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

    ca_cert_path = Path(source.get("CA_CERT_PATH", str(defaults.ca_cert_path)).strip())
    tls_cert_path = Path(source.get("TLS_CERT_PATH", str(defaults.tls_cert_path)).strip())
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
    log_buffer_maxlen = _parse_positive_int(
        source.get("LOG_BUFFER_MAXLEN"),
        default=defaults.log_buffer_maxlen,
        env_name="LOG_BUFFER_MAXLEN",
    )

    raw_origins = source.get("ALLOWED_ORIGINS")
    if raw_origins is None:
        raw_origins = source.get("ALLOWED_ORIGIN")
    allowed_origins = _parse_allowed_origins(raw_origins, default=defaults.allowed_origins)

    if not placeholder_mode and not ca_cert_path.is_file():
        raise ConfigError(f"CA certificate file not found at CA_CERT_PATH: {ca_cert_path}")

    internal_cred = _load_internal_credential(source, placeholder_mode=placeholder_mode)
    jwt_public_key_pem = _load_jwt_public_key(
        source,
        jwt_public_key_path=jwt_public_key_path,
        placeholder_mode=placeholder_mode,
    )

    return GatewaySettings(
        service_name=service_name,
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
        upstream_timeout_seconds=upstream_timeout_seconds,
        max_avatar_upload_bytes=max_avatar_upload_bytes,
        log_buffer_maxlen=log_buffer_maxlen,
        placeholder_mode=placeholder_mode,
        skip_remote_session_check=skip_remote_session_check,
    )
