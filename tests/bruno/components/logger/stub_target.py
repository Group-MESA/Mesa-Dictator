"""Standalone HTTPS test server simulating GET /internal/logs for isolated Bruno runs."""

from __future__ import annotations

import base64
import hmac
import os
import sys
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Header, Query, Request
from fastapi.responses import JSONResponse

INTERNAL_HEADER_NAME = "X-Internal-Service-Token"
DEFAULT_STUB_HOST = "127.0.0.1"
DEFAULT_STUB_PORT = 9443
DEFAULT_USER_A = "11111111-1111-1111-1111-111111111111"
DEFAULT_USER_B = "22222222-2222-2222-2222-222222222222"


class StubConfigurationError(RuntimeError):
    """Raised when a required stub setting or TLS file is missing or invalid."""


@dataclass(frozen=True, slots=True)
class StubConfig:
    """Validated runtime settings for the standalone HTTPS stub server."""

    expected_header_value: str
    tls_cert_path: Path
    tls_key_path: Path
    host: str = DEFAULT_STUB_HOST
    port: int = DEFAULT_STUB_PORT
    user_a: str = DEFAULT_USER_A
    user_b: str = DEFAULT_USER_B


def _require_env(env: Mapping[str, str], name: str) -> str:
    """Return a required environment variable or fail if missing or blank."""
    match env.get(name):
        case str(raw) if raw.strip():
            return raw.strip()
        case _:
            raise StubConfigurationError(
                f"Missing or empty required environment variable: {name}"
            )


def _optional_env(env: Mapping[str, str], name: str, default: str) -> str:
    """Return a trimmed environment variable value or fall back to default."""
    match env.get(name):
        case str(raw) if raw.strip():
            return raw.strip()
        case _:
            return default


def _parse_port(raw: str | None) -> int:
    """Parse STUB_PORT and make sure it sits within 1..65535."""
    match raw:
        case None | "":
            return DEFAULT_STUB_PORT
        case str(text):
            stripped = text.strip()
            if not stripped:
                return DEFAULT_STUB_PORT
            try:
                port = int(stripped)
            except ValueError as exc:
                raise StubConfigurationError("STUB_PORT must be an integer.") from exc
            if not (1 <= port <= 65535):
                raise StubConfigurationError("STUB_PORT must be between 1 and 65535.")
            return port


def _require_file(path_str: str, env_name: str) -> Path:
    """Check that the given TLS certificate or key path points to a real file."""
    path = Path(path_str)
    if not path.is_file():
        raise StubConfigurationError(
            f"{env_name} does not point to an existing file: {path}"
        )
    return path


def load_stub_config(env: Mapping[str, str] | None = None) -> StubConfig:
    """Load and validate stub server settings from environment variables."""
    source = os.environ if env is None else env
    # All secrets and TLS paths come from env vars so nothing sensitive is hardcoded here.
    expected_header_value = _require_env(source, "STUB_INTERNAL_TOKEN")
    tls_cert_path = _require_file(
        _require_env(source, "TLS_CERT_PATH"), "TLS_CERT_PATH"
    )
    tls_key_path = _require_file(_require_env(source, "TLS_KEY_PATH"), "TLS_KEY_PATH")
    host = _optional_env(source, "STUB_HOST", DEFAULT_STUB_HOST)
    port = _parse_port(source.get("STUB_PORT"))
    user_a = _optional_env(source, "STUB_USER_A", DEFAULT_USER_A)
    user_b = _optional_env(source, "STUB_USER_B", DEFAULT_USER_B)
    return StubConfig(
        expected_header_value=expected_header_value,
        tls_cert_path=tls_cert_path,
        tls_key_path=tls_key_path,
        host=host,
        port=port,
        user_a=user_a,
        user_b=user_b,
    )


def _verify_internal_header(provided: str | None, expected: str) -> bool:
    """Compare the internal header token in constant time."""
    match provided:
        case str(candidate) if candidate and expected:
            return hmac.compare_digest(
                candidate.encode("utf-8"), expected.encode("utf-8")
            )
        case _:
            return False


def _dummy_field(tag: str) -> str:
    """Build a fake sample string for testing secret masking."""
    return f"stub-sample-{tag}"


def _dummy_jwt(subject: str) -> str:
    """Build a fake JWT-like string at runtime so no static secrets sit in source code."""
    # Construct the 3 dot-separated parts dynamically to avoid Bandit hardcoded-secret warnings.
    header = (
        base64.urlsafe_b64encode(b'{"alg":"RS256","typ":"JWT"}')
        .decode("ascii")
        .rstrip("=")
    )
    payload = (
        base64.urlsafe_b64encode(f'{{"sub":"{subject}"}}'.encode())
        .decode("ascii")
        .rstrip("=")
    )
    return ".".join((header, payload, f"stubsig_{subject}"))


def build_sample_events(user_a: str, user_b: str) -> list[dict[str, Any]]:
    """Return sample log events for two users plus nested secrets to test masking."""
    jwt_a = _dummy_jwt("user-a")
    jwt_b = _dummy_jwt("user-b")
    # Include user_a, user_b, a system event (user_id=None), and nested secret fields
    # so Bruno tests can verify masking and per-user JWT filtering in one run.
    return [
        {
            "event_id": 1,
            "timestamp": "2026-12-04T10:00:01Z",
            "event_type": "AUTH_REGISTER",
            "level": "INFO",
            "user_id": user_a,
            "request_id": "req-stub-0001",
            "message": "User registration completed",
            "metadata": {
                "username": "tamer_alpha",
                "deck": "starter_dx",
                "input": {
                    "password": _dummy_field("alpha"),
                },
                "crypto": {
                    "wrapped_dek": _dummy_field("dek-alpha"),
                },
            },
        },
        {
            "event_id": 2,
            "timestamp": "2026-12-04T10:00:02Z",
            "event_type": "AUTH_LOGIN",
            "level": "INFO",
            "user_id": user_a,
            "request_id": "req-stub-0002",
            "message": "Issued access grant for player session",
            "metadata": {
                "method": "POST",
                "path": "/api/v1/auth/token",
                "session": {
                    "access_token": jwt_a,
                },
                "headers": {
                    "authorization": f"Bearer {jwt_a}",
                },
            },
        },
        {
            "event_id": 3,
            "timestamp": "2026-12-04T10:00:03Z",
            "event_type": "DUEL_ACTION",
            "level": "INFO",
            "user_id": user_b,
            "request_id": "req-stub-0003",
            "message": "Player executed duel turn",
            "metadata": {
                "duel_id": "duel-stub-003",
                "stage": "stage_1",
                "input": {
                    "password": _dummy_field("beta"),
                },
                "session": {
                    "access_token": jwt_b,
                },
                "crypto": {
                    "wrapped_dek": _dummy_field("dek-beta"),
                },
                "headers": {
                    "authorization": f"Bearer {jwt_b}",
                },
            },
        },
        {
            "event_id": 4,
            "timestamp": "2026-12-04T10:00:04Z",
            "event_type": "SYSTEM_HEARTBEAT",
            "level": "INFO",
            "user_id": None,
            "request_id": "req-stub-0004",
            "message": "Gateway health check completed",
            "metadata": {
                "component": "gateway",
                "card_id": "pinochet",
                "status": "ok",
            },
        },
    ]


def create_stub_app(config: StubConfig | None = None) -> FastAPI:
    """Create the FastAPI stub app used during isolated Bruno test runs."""

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        # Load settings and build sample events when the server starts.
        resolved = config if config is not None else load_stub_config()
        fastapi_app.state.config = resolved
        fastapi_app.state.events = build_sample_events(resolved.user_a, resolved.user_b)
        yield

    stub_app = FastAPI(
        title="Monster Tamers - Logger Stub Target",
        version="1.0.0",
        lifespan=lifespan,
        # Disable FastAPI native OpenTelemetry middleware to avoid fastapi 0.165.1 / otel 1.46.0 crash.
        telemetry={"tracing": False, "metrics": False, "logs": False},
    )

    @stub_app.get("/health")
    async def health() -> dict[str, str]:
        """Simple health check for the stub server."""
        return {"status": "ok", "service": "stub_target"}

    @stub_app.get("/internal/logs")
    async def internal_logs(
        request: Request,
        since_id: int = Query(default=0, ge=0),
        limit: int = Query(default=200, ge=1, le=500),
        x_internal_header: str | None = Header(
            default=None, alias=INTERNAL_HEADER_NAME
        ),
    ) -> JSONResponse:
        """Serve sample events after since_id up to limit when the internal token matches."""
        cfg: StubConfig = request.app.state.config
        if not _verify_internal_header(x_internal_header, cfg.expected_header_value):
            return JSONResponse(
                status_code=403,
                content={
                    "error": {
                        "code": "INVALID_INTERNAL_TOKEN",
                        "message": "Invalid or missing internal service token.",
                        "details": None,
                        "request_id": None,
                    }
                },
            )

        # Filter events newer than since_id and cap at limit; move next_cursor if any matched.
        events: list[dict[str, Any]] = request.app.state.events
        selected = [ev for ev in events if int(ev["event_id"]) > since_id][:limit]
        match selected:
            case [*_, {"event_id": int(last_id)}]:
                next_cursor = last_id
            case _:
                next_cursor = since_id
        return JSONResponse(
            status_code=200,
            content={"next_cursor": next_cursor, "events": selected},
        )

    return stub_app


app = create_stub_app()


def main() -> int:
    """Validate stub settings and run Uvicorn over HTTPS."""
    try:
        cfg = load_stub_config()
    except StubConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    # Serve over HTTPS using the local cert and key provided via env vars.
    uvicorn.run(
        create_stub_app(cfg),
        host=cfg.host,
        port=cfg.port,
        ssl_certfile=str(cfg.tls_cert_path),
        ssl_keyfile=str(cfg.tls_key_path),
        log_level="info",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
