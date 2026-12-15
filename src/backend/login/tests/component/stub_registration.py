"""Isolated HTTPS stub of the Registration service for Login Bruno component tests."""

from __future__ import annotations

import hmac
import os
import sys
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, Request, status
from fastapi.responses import JSONResponse

REPO_ROOT = Path(__file__).resolve().parents[5]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.backend.registration.app.bloom import BloomFilter  # noqa: E402


def _verify_token(provided: str | None, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def create_stub_app() -> FastAPI:
    """Build a deterministic HTTPS Registration stub for isolated Login component tests."""
    expected_token = os.environ.get("STUB_INTERNAL_TOKEN", "stub-internal-token")
    valid_username = os.environ.get("STUB_USERNAME", "bruno_login_user")
    valid_password = os.environ.get("STUB_PASSWORD", "BrunoPass!123")
    valid_user_id = os.environ.get(
        "STUB_USER_ID", "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    )

    bloom = BloomFilter(version=1)
    bloom.add(valid_username)
    snapshot_payload = bloom.to_snapshot().to_dict()

    stub_app = FastAPI(
        title="Monster Tamers - Registration Stub",
        version="1.0.0",
        telemetry={"tracing": False, "metrics": False, "logs": False},
    )

    async def require_internal_token(
        x_internal_service_token: Annotated[
            str | None, Header(alias="X-Internal-Service-Token")
        ] = None,
    ) -> None:
        if not _verify_token(x_internal_service_token, expected_token):
            raise PermissionError("Invalid internal service token.")

    @stub_app.exception_handler(PermissionError)
    async def handle_forbidden(_request: Request, exc: PermissionError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={
                "error": {
                    "code": "INVALID_INTERNAL_TOKEN",
                    "message": str(exc),
                }
            },
        )

    @stub_app.get("/health", status_code=status.HTTP_200_OK)
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "registration-stub"}

    @stub_app.get(
        "/internal/bloom-filter",
        dependencies=[Depends(require_internal_token)],
        status_code=status.HTTP_200_OK,
    )
    async def get_bloom_filter() -> dict[str, int | str]:
        return snapshot_payload

    @stub_app.post(
        "/internal/verify-credentials",
        dependencies=[Depends(require_internal_token)],
    )
    async def verify_credentials(payload: dict[str, Any]) -> JSONResponse:
        match payload:
            case {"username": str(uname), "password": str(pw)} if (
                uname == valid_username and pw == valid_password
            ):
                return JSONResponse(
                    status_code=status.HTTP_200_OK,
                    content={
                        "valid": True,
                        "user_id": valid_user_id,
                        "username": valid_username,
                    },
                )
            case _:
                return JSONResponse(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    content={
                        "error": {
                            "code": "INVALID_CREDENTIALS",
                            "message": "Invalid username or password.",
                        }
                    },
                )

    return stub_app


app = create_stub_app()
