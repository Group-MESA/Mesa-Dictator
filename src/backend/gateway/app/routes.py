"""Explicit API Gateway routes and HTTP reverse proxy forwarding logic.

Exposes:
- GET /health (local)
- GET /internal/logs (internal, protected by X-Internal-Service-Token, polled by logger)
- All 23 public /api/v1/* endpoints proxied to registration, login, cards_team, and duels.

Never exposes any route toward `logger:8005` so the architecture remains an acyclic DAG.
"""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response

from .config import GatewaySettings
from .log_buffer import AuditLogBuffer
from .schemas import HealthResponseSchema, InternalLogsResponseSchema
from .security import require_authenticated_user, require_internal_service_token
from .service import (
    GatewayError,
    UpstreamRouteTarget,
    VerifiedTokenClaims,
    normalize_upstream_error,
    resolve_gateway_route,
    resolve_request_id,
    sanitize_forward_headers,
    validate_card_id,
    validate_duel_id,
)

router = APIRouter()


async def _read_request_body(request: Request, *, max_body_bytes: int | None) -> bytes:
    """Read raw request body bytes while enforcing optional max_body_bytes anti-DoS limit."""
    if max_body_bytes is None:
        return await request.body()

    content_length_raw = request.headers.get("content-length")
    if content_length_raw is not None:
        try:
            declared_length = int(content_length_raw.strip())
        except ValueError as exc:
            raise GatewayError(
                400,
                "INVALID_CONTENT_LENGTH",
                "Invalid Content-Length header.",
            ) from exc
        if declared_length < 0:
            raise GatewayError(
                400,
                "INVALID_CONTENT_LENGTH",
                "Negative Content-Length header.",
            )
        if declared_length > max_body_bytes:
            raise GatewayError(
                413,
                "PAYLOAD_TOO_LARGE",
                f"Request payload exceeds the maximum limit of {max_body_bytes} bytes.",
                details={"max_bytes": max_body_bytes},
            )

    chunks: list[bytes] = []
    total_bytes = 0
    async for chunk in request.stream():
        total_bytes += len(chunk)
        if total_bytes > max_body_bytes:
            raise GatewayError(
                413,
                "PAYLOAD_TOO_LARGE",
                f"Request payload exceeds the maximum limit of {max_body_bytes} bytes.",
                details={"max_bytes": max_body_bytes},
            )
        chunks.append(chunk)
    return b"".join(chunks)


async def _forward_to_upstream(
    request: Request,
    target: UpstreamRouteTarget,
) -> Response:
    """Forward an HTTP request to its resolved internal upstream microservice."""
    settings: GatewaySettings = request.app.state.settings
    http_client: httpx.AsyncClient = request.app.state.http_client
    log_buffer: AuditLogBuffer = request.app.state.log_buffer

    request_id = getattr(request.state, "request_id", None) or resolve_request_id(
        request.headers.get("X-Request-ID")
    )
    user_claims: VerifiedTokenClaims | None = getattr(
        request.state, "user_claims", None
    )
    user_id = user_claims.user_id if user_claims is not None else None

    effective_max_body = (
        target.max_body_bytes
        if target.max_body_bytes is not None
        else settings.max_request_body_bytes
    )
    body = await _read_request_body(request, max_body_bytes=effective_max_body)

    base_url = settings.upstream_base_url(target.service)
    upstream_url = f"{base_url}{target.upstream_path}"
    if request.url.query:
        upstream_url = f"{upstream_url}?{request.url.query}"

    forward_headers = sanitize_forward_headers(request.headers, request_id=request_id)

    try:
        upstream_response = await http_client.request(
            method=request.method,
            url=upstream_url,
            headers=forward_headers,
            content=body if body else None,
        )
    except httpx.TimeoutException as exc:
        await log_buffer.record(
            "GATEWAY_UPSTREAM_ERROR",
            level="ERROR",
            user_id=user_id,
            request_id=request_id,
            message=f"Upstream timeout calling {target.service}",
            metadata={
                "upstream_service": target.service,
                "upstream_path": target.upstream_path,
                "reason": "timeout",
            },
        )
        raise GatewayError(
            504,
            "UPSTREAM_TIMEOUT",
            f"Upstream service '{target.service}' timed out.",
            details={"service": target.service},
        ) from exc
    except httpx.RequestError as exc:
        await log_buffer.record(
            "GATEWAY_UPSTREAM_ERROR",
            level="ERROR",
            user_id=user_id,
            request_id=request_id,
            message=f"Upstream connection failure calling {target.service}",
            metadata={
                "upstream_service": target.service,
                "upstream_path": target.upstream_path,
                "reason": "request_error",
            },
        )
        raise GatewayError(
            502,
            "UPSTREAM_UNAVAILABLE",
            f"Upstream service '{target.service}' is unreachable.",
            details={"service": target.service},
        ) from exc

    status_code = upstream_response.status_code
    raw_content_type = upstream_response.headers.get("content-type", "")
    media_type = raw_content_type.split(";", 1)[0].strip().lower()
    is_binary = target.is_binary_response or media_type.startswith("image/")

    if status_code >= 500:
        await log_buffer.record(
            "GATEWAY_UPSTREAM_ERROR",
            level="ERROR",
            user_id=user_id,
            request_id=request_id,
            message=f"Upstream {target.service} returned HTTP {status_code}",
            metadata={
                "upstream_service": target.service,
                "upstream_path": target.upstream_path,
                "upstream_status": status_code,
            },
        )

    match (status_code >= 400, is_binary):
        case (True, _):
            try:
                error_payload = upstream_response.json()
            except ValueError:
                error_payload = None
            normalized = normalize_upstream_error(
                status_code,
                error_payload,
                request_id=request_id,
            )
            error_headers: dict[str, str] = {}
            for header_name in ("Retry-After", "WWW-Authenticate", "Allow"):
                header_val = upstream_response.headers.get(header_name.lower())
                if header_val:
                    error_headers[header_name] = header_val
            return JSONResponse(
                status_code=status_code,
                content=normalized,
                headers=error_headers or None,
            )

        case (False, _) if status_code in (204, 304):
            no_body_headers: dict[str, str] = {}
            for header_name in ("Cache-Control", "ETag", "Last-Modified"):
                header_val = upstream_response.headers.get(header_name.lower())
                if header_val:
                    no_body_headers[header_name] = header_val
            return Response(status_code=status_code, headers=no_body_headers)

        case (False, True):
            passthrough_headers: dict[str, str] = {}
            for header_name in (
                "Cache-Control",
                "Content-Disposition",
                "ETag",
                "Last-Modified",
            ):
                header_val = upstream_response.headers.get(header_name.lower())
                if header_val:
                    passthrough_headers[header_name] = header_val
            return Response(
                content=upstream_response.content,
                status_code=status_code,
                media_type=media_type or "application/octet-stream",
                headers=passthrough_headers,
            )

        case (False, False):
            json_headers: dict[str, str] = {}
            cache_control = upstream_response.headers.get("cache-control")
            if cache_control:
                json_headers["Cache-Control"] = cache_control
            if not upstream_response.content:
                return Response(status_code=status_code, headers=json_headers)
            if "json" in media_type:
                try:
                    parsed_json = upstream_response.json()
                except ValueError:
                    return Response(
                        content=upstream_response.content,
                        status_code=status_code,
                        media_type=media_type or "application/json",
                        headers=json_headers,
                    )
                return JSONResponse(
                    status_code=status_code,
                    content=parsed_json,
                    headers=json_headers or None,
                )
            return Response(
                content=upstream_response.content,
                status_code=status_code,
                media_type=media_type or "application/octet-stream",
                headers=json_headers,
            )


def _resolve_for_request(
    request: Request, canonical_path: str | None = None
) -> UpstreamRouteTarget:
    settings: GatewaySettings = request.app.state.settings
    return resolve_gateway_route(
        request.method,
        canonical_path or request.url.path,
        max_avatar_bytes=settings.max_avatar_upload_bytes,
    )


# ---------------------------------------------------------------------------
# Local & Internal Endpoints
# ---------------------------------------------------------------------------


@router.get("/health", response_model=HealthResponseSchema, tags=["system"])
async def healthcheck(request: Request) -> HealthResponseSchema:
    """Public gateway healthcheck."""
    settings: GatewaySettings | None = getattr(request.app.state, "settings", None)
    service_name = settings.service_name if settings is not None else "gateway"
    return HealthResponseSchema(status="ok", service=service_name)


@router.get(
    "/internal/logs",
    response_model=InternalLogsResponseSchema,
    dependencies=[Depends(require_internal_service_token)],
    tags=["internal"],
)
async def get_internal_logs(
    request: Request,
    since_id: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
) -> InternalLogsResponseSchema:
    """Internal endpoint polled periodically by logger (every 5s)."""
    log_buffer: AuditLogBuffer = request.app.state.log_buffer
    snapshot = await log_buffer.get_since(since_id=since_id, limit=limit)
    return InternalLogsResponseSchema(**snapshot)


# ---------------------------------------------------------------------------
# Auth Routes (4) -> registration & login
# ---------------------------------------------------------------------------


@router.post("/api/v1/auth/register", tags=["auth"])
async def register_user(request: Request) -> Response:
    """Proxy POST /api/v1/auth/register -> registration POST /register (US-01)."""
    target = _resolve_for_request(request, "/api/v1/auth/register")
    return await _forward_to_upstream(request, target)


@router.post("/api/v1/auth/token", tags=["auth"])
async def issue_token(request: Request) -> Response:
    """Proxy POST /api/v1/auth/token -> login POST /token (US-02)."""
    target = _resolve_for_request(request, "/api/v1/auth/token")
    return await _forward_to_upstream(request, target)


@router.post(
    "/api/v1/auth/logout",
    dependencies=[Depends(require_authenticated_user)],
    tags=["auth"],
)
async def logout_user(request: Request) -> Response:
    """Proxy POST /api/v1/auth/logout -> login POST /logout (US-05)."""
    target = _resolve_for_request(request, "/api/v1/auth/logout")
    return await _forward_to_upstream(request, target)


@router.get(
    "/api/v1/auth/session",
    dependencies=[Depends(require_authenticated_user)],
    tags=["auth"],
)
async def get_auth_session(request: Request) -> Response:
    """Proxy GET /api/v1/auth/session -> login GET /session (US-02, US-05)."""
    target = _resolve_for_request(request, "/api/v1/auth/session")
    return await _forward_to_upstream(request, target)


# ---------------------------------------------------------------------------
# Player & Avatar Routes (4) -> cards_team
# ---------------------------------------------------------------------------


@router.post(
    "/api/v1/player/initialize",
    dependencies=[Depends(require_authenticated_user)],
    tags=["player"],
)
async def initialize_player(request: Request) -> Response:
    """Proxy POST /api/v1/player/initialize -> cards_team (US-06, US-08)."""
    target = _resolve_for_request(request, "/api/v1/player/initialize")
    return await _forward_to_upstream(request, target)


@router.get(
    "/api/v1/player/profile",
    dependencies=[Depends(require_authenticated_user)],
    tags=["player"],
)
async def get_player_profile(request: Request) -> Response:
    """Proxy GET /api/v1/player/profile -> cards_team (US-03)."""
    target = _resolve_for_request(request, "/api/v1/player/profile")
    return await _forward_to_upstream(request, target)


@router.put(
    "/api/v1/player/avatar",
    dependencies=[Depends(require_authenticated_user)],
    tags=["player"],
)
async def upload_player_avatar(request: Request) -> Response:
    """Proxy PUT /api/v1/player/avatar -> cards_team multipart upload (US-04)."""
    target = _resolve_for_request(request, "/api/v1/player/avatar")
    return await _forward_to_upstream(request, target)


@router.get(
    "/api/v1/player/avatar",
    dependencies=[Depends(require_authenticated_user)],
    tags=["player"],
)
async def download_player_avatar(request: Request) -> Response:
    """Proxy GET /api/v1/player/avatar -> cards_team binary image (US-04)."""
    target = _resolve_for_request(request, "/api/v1/player/avatar")
    return await _forward_to_upstream(request, target)


# ---------------------------------------------------------------------------
# Public Card Catalog Routes (3) -> cards_team
# ---------------------------------------------------------------------------


@router.get("/api/v1/cards", tags=["cards"])
async def list_cards(request: Request) -> Response:
    """Proxy GET /api/v1/cards -> cards_team GET /cards (US-10)."""
    target = _resolve_for_request(request, "/api/v1/cards")
    return await _forward_to_upstream(request, target)


@router.get("/api/v1/cards/{card_id}", tags=["cards"])
async def get_card(card_id: str, request: Request) -> Response:
    """Proxy GET /api/v1/cards/{card_id} -> cards_team (US-11)."""
    safe_card_id = validate_card_id(card_id)
    target = _resolve_for_request(request, f"/api/v1/cards/{safe_card_id}")
    return await _forward_to_upstream(request, target)


@router.get("/api/v1/cards/{card_id}/image", tags=["cards"])
async def get_card_image(card_id: str, request: Request) -> Response:
    """Proxy GET /api/v1/cards/{card_id}/image -> cards_team JPEG binary (US-11)."""
    safe_card_id = validate_card_id(card_id)
    target = _resolve_for_request(request, f"/api/v1/cards/{safe_card_id}/image")
    return await _forward_to_upstream(request, target)


# ---------------------------------------------------------------------------
# Collection & Team Routes (5) -> cards_team
# ---------------------------------------------------------------------------


@router.get(
    "/api/v1/collection",
    dependencies=[Depends(require_authenticated_user)],
    tags=["collection"],
)
async def get_collection(request: Request) -> Response:
    """Proxy GET /api/v1/collection -> cards_team (US-09)."""
    target = _resolve_for_request(request, "/api/v1/collection")
    return await _forward_to_upstream(request, target)


@router.get(
    "/api/v1/team",
    dependencies=[Depends(require_authenticated_user)],
    tags=["team"],
)
async def get_team(request: Request) -> Response:
    """Proxy GET /api/v1/team -> cards_team (US-14)."""
    target = _resolve_for_request(request, "/api/v1/team")
    return await _forward_to_upstream(request, target)


@router.put(
    "/api/v1/team",
    dependencies=[Depends(require_authenticated_user)],
    tags=["team"],
)
async def update_team(request: Request) -> Response:
    """Proxy PUT /api/v1/team -> cards_team (US-14, US-15, US-16)."""
    target = _resolve_for_request(request, "/api/v1/team")
    return await _forward_to_upstream(request, target)


@router.patch(
    "/api/v1/team/swap",
    dependencies=[Depends(require_authenticated_user)],
    tags=["team"],
)
async def swap_team_card(request: Request) -> Response:
    """Proxy PATCH /api/v1/team/swap -> cards_team (US-15)."""
    target = _resolve_for_request(request, "/api/v1/team/swap")
    return await _forward_to_upstream(request, target)


@router.post(
    "/api/v1/team/validate",
    dependencies=[Depends(require_authenticated_user)],
    tags=["team"],
)
async def validate_team(request: Request) -> Response:
    """Proxy POST /api/v1/team/validate -> cards_team (US-16)."""
    target = _resolve_for_request(request, "/api/v1/team/validate")
    return await _forward_to_upstream(request, target)


# ---------------------------------------------------------------------------
# Encounters & Duels Routes (7) -> duels
# Static routes (/active, /history) MUST be registered BEFORE /{duel_id}.
# ---------------------------------------------------------------------------


@router.get(
    "/api/v1/encounters",
    dependencies=[Depends(require_authenticated_user)],
    tags=["duels"],
)
async def list_encounters(request: Request) -> Response:
    """Proxy GET /api/v1/encounters -> duels (US-17)."""
    target = _resolve_for_request(request, "/api/v1/encounters")
    return await _forward_to_upstream(request, target)


@router.post(
    "/api/v1/duels",
    dependencies=[Depends(require_authenticated_user)],
    tags=["duels"],
)
async def start_duel(request: Request) -> Response:
    """Proxy POST /api/v1/duels -> duels (US-18)."""
    target = _resolve_for_request(request, "/api/v1/duels")
    return await _forward_to_upstream(request, target)


@router.get(
    "/api/v1/duels/active",
    dependencies=[Depends(require_authenticated_user)],
    tags=["duels"],
)
async def get_active_duel(request: Request) -> Response:
    """Proxy GET /api/v1/duels/active -> duels (US-25)."""
    target = _resolve_for_request(request, "/api/v1/duels/active")
    return await _forward_to_upstream(request, target)


@router.get(
    "/api/v1/duels/history",
    dependencies=[Depends(require_authenticated_user)],
    tags=["duels"],
)
async def get_duel_history(request: Request) -> Response:
    """Proxy GET /api/v1/duels/history -> duels (US-23)."""
    target = _resolve_for_request(request, "/api/v1/duels/history")
    return await _forward_to_upstream(request, target)


@router.get(
    "/api/v1/duels/history/{duel_id}",
    dependencies=[Depends(require_authenticated_user)],
    tags=["duels"],
)
async def get_duel_history_detail(duel_id: str, request: Request) -> Response:
    """Proxy GET /api/v1/duels/history/{duel_id} -> duels (US-24)."""
    safe_duel_id = validate_duel_id(duel_id)
    target = _resolve_for_request(request, f"/api/v1/duels/history/{safe_duel_id}")
    return await _forward_to_upstream(request, target)


@router.get(
    "/api/v1/duels/{duel_id}",
    dependencies=[Depends(require_authenticated_user)],
    tags=["duels"],
)
async def get_duel(duel_id: str, request: Request) -> Response:
    """Proxy GET /api/v1/duels/{duel_id} -> duels (US-20)."""
    safe_duel_id = validate_duel_id(duel_id)
    target = _resolve_for_request(request, f"/api/v1/duels/{safe_duel_id}")
    return await _forward_to_upstream(request, target)


@router.post(
    "/api/v1/duels/{duel_id}/action",
    dependencies=[Depends(require_authenticated_user)],
    tags=["duels"],
)
async def perform_duel_action(duel_id: str, request: Request) -> Response:
    """Proxy POST /api/v1/duels/{duel_id}/action -> duels (US-19, US-21, US-22)."""
    safe_duel_id = validate_duel_id(duel_id)
    target = _resolve_for_request(request, f"/api/v1/duels/{safe_duel_id}/action")
    return await _forward_to_upstream(request, target)
