"""Settings loader and startup checks for the logger service.

Settings are loaded when the app starts (not at import time) so unit tests
can import the app without needing real environment variables or cert files.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .schemas import ServiceName

ALLOWED_SERVICES: frozenset[str] = frozenset(
    {"gateway", "registration", "login", "cards_team", "duels"}
)

# Default HTTPS addresses for the five backend services inside Docker Compose.
DEFAULT_POLL_TARGETS: dict[ServiceName, str] = {
    "gateway": "https://gateway:8443",
    "registration": "https://registration:8001",
    "login": "https://login:8002",
    "cards_team": "https://cards_team:8003",
    "duels": "https://duels:8004",
}

_TRUE_BOOL_VALUES: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_FALSE_BOOL_VALUES: frozenset[str] = frozenset({"0", "false", "no", "off"})


class ConfigurationError(RuntimeError):
    """Raised when a required setting, URL, or file path is missing or invalid."""


def _validate_target_entry(service: Any, url: Any) -> tuple[ServiceName, str]:
    """Check that a target entry names a known service and uses an HTTPS URL."""
    match (service, url):
        case (str() as raw_service, str() as raw_url):
            # Clean whitespace and check that the name is one of the 5 known services.
            svc = raw_service.strip()
            if svc not in ALLOWED_SERVICES:
                raise ConfigurationError(f"Unsupported poll target service: {svc!r}.")

            # Strip trailing slashes so later f"{base_url}/internal/logs" never produces "//".
            clean_url = raw_url.strip().rstrip("/")
            parsed = urlparse(clean_url)

            # Reject plain HTTP, missing scheme, or empty host to enforce TLS everywhere.
            if (
                not clean_url.startswith("https://")
                or parsed.scheme != "https"
                or not parsed.netloc
            ):
                raise ConfigurationError(
                    f"Poll target URL for {svc!r} must use https:// with a valid host."
                )
            return cast(ServiceName, svc), clean_url
        case _:
            raise ConfigurationError(
                "Poll target entries must map service names to URL strings."
            )


def parse_poll_targets(raw: str | None) -> dict[ServiceName, str]:
    """Read POLL_TARGETS from a JSON object or a comma-separated name=url list."""
    match raw:
        case None:
            # When unset, return a copy of the default 5 Compose service URLs.
            return dict(DEFAULT_POLL_TARGETS)
        case str() as text:
            stripped = text.strip()
            match stripped:
                case "":
                    # Blank string falls back to defaults just like an unset variable.
                    return dict(DEFAULT_POLL_TARGETS)
                case json_text if json_text.startswith("{"):
                    # Parse JSON object format: {"gateway": "https://gateway:8443", ...}.
                    try:
                        decoded = json.loads(json_text)
                    except json.JSONDecodeError as exc:
                        raise ConfigurationError(
                            "POLL_TARGETS contains invalid JSON."
                        ) from exc
                    match decoded:
                        case dict() as mapping if mapping:
                            targets: dict[ServiceName, str] = {}
                            for key, val in mapping.items():
                                svc, clean_url = _validate_target_entry(key, val)
                                targets[svc] = clean_url
                            return targets
                        case _:
                            raise ConfigurationError(
                                "POLL_TARGETS JSON must be a non-empty object."
                            )
                case csv_text:
                    # Parse CSV format: "gateway=https://gateway:8443,login=https://login:8002".
                    targets = {}
                    for part in csv_text.split(","):
                        entry = part.strip()
                        if not entry:
                            raise ConfigurationError(
                                "POLL_TARGETS contains an empty entry."
                            )
                        # Split only on the first '=' in case the URL itself ever contains '='.
                        match entry.split("=", 1):
                            case [svc_part, url_part]:
                                svc, clean_url = _validate_target_entry(
                                    svc_part, url_part
                                )
                                if svc in targets:
                                    raise ConfigurationError(
                                        f"Duplicate poll target service: {svc!r}."
                                    )
                                targets[svc] = clean_url
                            case _:
                                raise ConfigurationError(
                                    "POLL_TARGETS CSV entries must use 'service=https://...' format."
                                )
                    if not targets:
                        raise ConfigurationError(
                            "POLL_TARGETS must define at least one service."
                        )
                    return targets
        case _:
            raise ConfigurationError("POLL_TARGETS must be a string or None.")


class Settings(BaseModel):
    """Read-only runtime configuration for the logger service."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    mongo_uri: str = Field(min_length=1)
    mongo_db: str = Field(default="mesa_logs", min_length=1)
    poll_interval_seconds: float = Field(default=5.0, gt=0)
    poll_batch_limit: int = Field(default=200, ge=1, le=500)
    poll_timeout_seconds: float = Field(default=3.0, gt=0)
    poll_targets: dict[ServiceName, str]
    ca_cert_path: Path
    jwt_public_key_path: Path
    internal_service_token: str = Field(min_length=1)
    enable_background_poller: bool = True

    @field_validator("poll_interval_seconds", "poll_timeout_seconds")
    @classmethod
    def _validate_finite_positive(cls, value: float) -> float:
        """Reject NaN, infinity, or zero/negative durations."""
        # Pydantic's gt=0 check does not catch NaN/inf in all edge cases, so check isfinite.
        if not math.isfinite(value) or value <= 0:
            raise ValueError(
                "Duration settings must be finite numbers greater than zero."
            )
        return value

    @field_validator("poll_targets")
    @classmethod
    def _validate_poll_targets(
        cls, value: dict[ServiceName, str]
    ) -> dict[ServiceName, str]:
        """Make sure poll_targets is not empty and every entry uses HTTPS."""
        if not value:
            raise ValueError("poll_targets must not be empty.")
        # Re-validate even when Settings(...) is constructed directly in Python code or tests.
        normalized: dict[ServiceName, str] = {}
        for svc, url in value.items():
            valid_svc, clean_url = _validate_target_entry(svc, url)
            normalized[valid_svc] = clean_url
        return normalized


def _require_non_empty_env(source: Mapping[str, str], name: str) -> str:
    """Return a required environment variable or fail if missing or blank."""
    value = source.get(name)
    if value is None or not value.strip():
        raise ConfigurationError(
            f"Missing or empty required environment variable: {name}."
        )
    return value.strip()


def _parse_bool_env(raw: str | None, *, default: bool, name: str) -> bool:
    """Convert an environment string into a boolean, or raise ConfigurationError."""
    match raw:
        case None:
            return default
        case str() as text:
            normalized = text.strip().lower()
            if not normalized:
                return default
            # Accept common true/false strings explicitly instead of using Python bool(str).
            if normalized in _TRUE_BOOL_VALUES:
                return True
            if normalized in _FALSE_BOOL_VALUES:
                return False
            raise ConfigurationError(f"Invalid boolean value for {name}.")
        case _:
            raise ConfigurationError(f"Invalid boolean value for {name}.")


def _parse_float_env(raw: str | None, *, default: float, name: str) -> float:
    """Read a positive finite float from an environment variable."""
    if raw is None or not raw.strip():
        return default
    try:
        parsed = float(raw.strip())
    except ValueError as exc:
        raise ConfigurationError(f"Invalid float value for {name}.") from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise ConfigurationError(f"{name} must be a finite number greater than 0.")
    return parsed


def _parse_int_env(
    raw: str | None,
    *,
    default: int,
    name: str,
    minimum: int,
    maximum: int,
) -> int:
    """Read an integer from an environment variable and check its min/max bounds."""
    if raw is None or not raw.strip():
        return default
    try:
        parsed = int(raw.strip())
    except ValueError as exc:
        raise ConfigurationError(f"Invalid integer value for {name}.") from exc
    if parsed < minimum or parsed > maximum:
        raise ConfigurationError(f"{name} must be between {minimum} and {maximum}.")
    return parsed


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Load and validate all logger settings from environment variables."""
    # Allow passing a custom mapping in unit tests without mutating os.environ.
    source = os.environ if env is None else env

    # Read required secrets and paths first; never include their values in errors or logs.
    mongo_uri = _require_non_empty_env(source, "MONGO_URI")
    ca_cert_raw = _require_non_empty_env(source, "CA_CERT_PATH")
    jwt_pub_raw = _require_non_empty_env(source, "JWT_PUBLIC_KEY_PATH")
    internal_service_token = _require_non_empty_env(source, "INTERNAL_SERVICE_TOKEN")

    # Use default database name when unset, but reject an explicitly blank MONGO_DB.
    raw_mongo_db = source.get("MONGO_DB")
    if raw_mongo_db is None:
        mongo_db = "mesa_logs"
    else:
        mongo_db = raw_mongo_db.strip()
        if not mongo_db:
            raise ConfigurationError("MONGO_DB must not be empty when set.")

    # Fail fast if the CA cert or JWT public key path is missing or points to a folder.
    ca_cert_path = Path(ca_cert_raw)
    if not ca_cert_path.is_file():
        raise ConfigurationError(f"CA_CERT_PATH file does not exist: {ca_cert_path}.")

    jwt_public_key_path = Path(jwt_pub_raw)
    if not jwt_public_key_path.is_file():
        raise ConfigurationError(
            f"JWT_PUBLIC_KEY_PATH file does not exist: {jwt_public_key_path}."
        )

    # Parse polling timing and target URLs with strict range checks.
    poll_interval_seconds = _parse_float_env(
        source.get("POLL_INTERVAL_SECONDS"),
        default=5.0,
        name="POLL_INTERVAL_SECONDS",
    )
    poll_batch_limit = _parse_int_env(
        source.get("POLL_BATCH_LIMIT"),
        default=200,
        name="POLL_BATCH_LIMIT",
        minimum=1,
        maximum=500,
    )
    poll_timeout_seconds = _parse_float_env(
        source.get("POLL_TIMEOUT_SECONDS"),
        default=3.0,
        name="POLL_TIMEOUT_SECONDS",
    )
    poll_targets = parse_poll_targets(source.get("POLL_TARGETS"))
    enable_background_poller = _parse_bool_env(
        source.get("ENABLE_BACKGROUND_POLLER"),
        default=True,
        name="ENABLE_BACKGROUND_POLLER",
    )

    try:
        return Settings(
            mongo_uri=mongo_uri,
            mongo_db=mongo_db,
            poll_interval_seconds=poll_interval_seconds,
            poll_batch_limit=poll_batch_limit,
            poll_timeout_seconds=poll_timeout_seconds,
            poll_targets=poll_targets,
            ca_cert_path=ca_cert_path,
            jwt_public_key_path=jwt_public_key_path,
            internal_service_token=internal_service_token,
            enable_background_poller=enable_background_poller,
        )
    except ValidationError as exc:
        raise ConfigurationError("Invalid logger configuration.") from exc
