"""Verified HTTPS client for internal Duels -> Cards & Team communication."""

from __future__ import annotations

import ssl
from typing import Any, Protocol

import httpx

from .config import Settings
from .security import INTERNAL_HEADER_NAME, AppError


class CardsTeamClientProtocol(Protocol):
    """Protocol implemented by the real HTTPS client and test doubles."""

    async def get_battle_context(self, user_id: str) -> dict[str, Any]: ...

    async def grant_reward(
        self,
        *,
        user_id: str,
        duel_id: str,
        outcome: str,
        reward_card_id: str | None,
    ) -> dict[str, Any]: ...

    async def close(self) -> None: ...


class CardsTeamClient:
    """Async HTTPS client targeting cards_team internal endpoints with CA verification."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._client = http_client
        self._owns_client = http_client is None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            ssl_ctx = ssl.create_default_context(
                cafile=str(self._settings.ca_cert_path)
            )
            self._client = httpx.AsyncClient(
                base_url=self._settings.cards_team_url,
                verify=ssl_ctx,
                timeout=self._settings.http_timeout_seconds,
                headers={INTERNAL_HEADER_NAME: self._settings.internal_service_token},
            )
            self._owns_client = True
        return self._client

    async def get_battle_context(self, user_id: str) -> dict[str, Any]:
        """Fetch validated 5-card team and faction for user_id from cards_team."""
        client = self._get_client()
        try:
            response = await client.get(f"/internal/players/{user_id}/battle-context")
        except httpx.RequestError as exc:
            raise AppError(
                status_code=503,
                code="CARDS_TEAM_UNAVAILABLE",
                message="Unable to contact cards_team service to validate player team.",
            ) from exc

        try:
            body = response.json()
        except ValueError as exc:
            raise AppError(
                status_code=502,
                code="CARDS_TEAM_INVALID_RESPONSE",
                message="Received malformed response from cards_team.",
            ) from exc

        match (response.status_code, body):
            case (200, {"faction": "DX" | "SX", "team": list(team)}) if len(team) == 5:
                return body
            case (422, {"error": {"code": str(err_code), "message": str(err_msg)}}):
                raise AppError(status_code=422, code=err_code, message=err_msg)
            case (422, _):
                raise AppError(
                    status_code=422,
                    code="TEAM_NOT_VALID",
                    message="Player profile or 5-card team is not valid for battle.",
                )
            case (status_code, _):
                raise AppError(
                    status_code=502,
                    code="CARDS_TEAM_ERROR",
                    message=f"cards_team returned unexpected HTTP status {status_code}.",
                )

    async def grant_reward(
        self,
        *,
        user_id: str,
        duel_id: str,
        outcome: str,
        reward_card_id: str | None,
    ) -> dict[str, Any]:
        """Notify cards_team of duel completion and optional reward card drop (US-12)."""
        client = self._get_client()
        try:
            response = await client.post(
                f"/internal/players/{user_id}/rewards",
                json={
                    "duel_id": duel_id,
                    "outcome": outcome,
                    "reward_card_id": reward_card_id,
                },
            )
        except httpx.RequestError as exc:
            raise AppError(
                status_code=503,
                code="CARDS_TEAM_UNAVAILABLE",
                message="Unable to contact cards_team service to persist duel reward.",
            ) from exc

        try:
            body = response.json()
        except ValueError as exc:
            raise AppError(
                status_code=502,
                code="CARDS_TEAM_INVALID_RESPONSE",
                message="Received malformed reward response from cards_team.",
            ) from exc

        match (response.status_code, body):
            case (200, {"duel_id": str(), "outcome": str()}):
                return body
            case (
                status_code,
                {"error": {"code": str(err_code), "message": str(err_msg)}},
            ):
                raise AppError(
                    status_code=502 if status_code >= 500 else status_code,
                    code=err_code,
                    message=err_msg,
                )
            case (status_code, _):
                raise AppError(
                    status_code=502,
                    code="CARDS_TEAM_REWARD_ERROR",
                    message=f"cards_team reward endpoint returned HTTP {status_code}.",
                )

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
