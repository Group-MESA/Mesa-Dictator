"""In-process FastAPI end-to-end unit tests for the Monster Tamers API Gateway.

Uses ``fastapi.testclient.TestClient`` together with
``httpx.AsyncClient(transport=httpx.MockTransport(...))`` so no network calls,
running upstream services, or files under ``./secrets/`` are needed.

Runs in full under ``uv run pytest tests/unit/gateway`` (and CI), and is
skipped cleanly when running ``python3 -m unittest`` on hosts without
``fastapi`` and ``httpx`` installed.
"""

from __future__ import annotations

import asyncio
import secrets
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Any, Callable

try:
    from .conftest import (
        ensure_gateway_on_syspath,
        generate_rsa_keypair_pem,
        make_test_settings,
        mint_test_jwt,
    )
except ImportError:
    from conftest import (  # type: ignore[no-redef]
        ensure_gateway_on_syspath,
        generate_rsa_keypair_pem,
        make_test_settings,
        mint_test_jwt,
    )

ensure_gateway_on_syspath()

try:
    import fastapi  # noqa: F401
    import httpx
    from fastapi.testclient import TestClient

    from app.main import create_app

    FASTAPI_AVAILABLE = True
except ImportError:
    httpx = None  # type: ignore[assignment]
    TestClient = None  # type: ignore[assignment]
    create_app = None  # type: ignore[assignment]
    FASTAPI_AVAILABLE = False

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from src.backend.cards_team.app.config import (
        DEFAULT_AVATAR_MAX_BYTES as CARDS_TEAM_AVATAR_MAX_BYTES,
        Settings as CardsTeamSettings,
    )
    from src.backend.cards_team.app.main import create_app as create_cards_team_app

    CARDS_TEAM_AVAILABLE = FASTAPI_AVAILABLE
except ImportError:
    CARDS_TEAM_AVATAR_MAX_BYTES = 2 * 1024 * 1024
    CardsTeamSettings = None  # type: ignore[assignment]
    create_cards_team_app = None  # type: ignore[assignment]
    CARDS_TEAM_AVAILABLE = False


FAKE_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
FAKE_PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00"


@unittest.skipUnless(FASTAPI_AVAILABLE, "Requires fastapi and httpx (run via uv run pytest)")
class TestGatewayApp(unittest.TestCase):
    """End-to-end in-process tests for FastAPI routes, middleware, and proxy behavior."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.private_pem, cls.public_pem = generate_rsa_keypair_pem()

    def _build_app(
        self,
        handler: Callable[[Any], Any],
        *,
        rate_limit_requests: int = 20,
        rate_limit_window: int = 60,
        max_avatar_bytes: int = 2_621_440,
    ) -> tuple[Any, Any]:
        settings = make_test_settings(
            self.public_pem,
            rate_limit_requests=rate_limit_requests,
            rate_limit_window=rate_limit_window,
            max_avatar_bytes=max_avatar_bytes,
        )
        mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        app = create_app(settings=settings, http_client=mock_client)
        return app, settings

    def test_health_returns_ok_and_security_headers(self) -> None:
        def handler(request: Any) -> Any:
            raise AssertionError(f"Unexpected upstream call: {request.url}")

        app, _ = self._build_app(handler)
        with TestClient(app) as client:
            resp = client.get("/health", headers={"X-Request-ID": "req-health-123"})

        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["service"], "gateway")
        self.assertIn("strict-transport-security", resp.headers)
        self.assertEqual(resp.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(resp.headers.get("x-frame-options"), "DENY")
        self.assertEqual(resp.headers.get("x-request-id"), "req-health-123")

    def test_internal_logs_enforces_internal_service_token(self) -> None:
        def handler(request: Any) -> Any:
            raise AssertionError(f"Unexpected upstream call: {request.url}")

        app, settings = self._build_app(handler)
        with TestClient(app) as client:
            missing_resp = client.get("/internal/logs")
            wrong_resp = client.get(
                "/internal/logs",
                headers={"X-Internal-Service-Token": "invalid-token"},
            )
            ok_resp = client.get(
                "/internal/logs",
                params={"since_id": 0, "limit": 100},
                headers={"X-Internal-Service-Token": settings.internal_service_token},
            )

        self.assertEqual(missing_resp.status_code, 403)
        self.assertIn("error", missing_resp.json())
        self.assertEqual(wrong_resp.status_code, 403)
        self.assertIn("error", wrong_resp.json())

        self.assertEqual(ok_resp.status_code, 200)
        payload = ok_resp.json()
        self.assertEqual(payload["service"], "gateway")
        self.assertIsInstance(payload["next_cursor"], int)
        self.assertIsInstance(payload["events"], list)

    def test_register_proxy_and_rate_limiting_records_audit_event(self) -> None:
        captured: list[Any] = []

        def handler(request: Any) -> Any:
            captured.append(request)
            match (request.method, request.url.host, request.url.path):
                case ("POST", "registration", "/register"):
                    return httpx.Response(
                        201,
                        json={
                            "user_id": "u-100",
                            "username": "antonio",
                            "created_at": "2026-12-04T19:00:00Z",
                        },
                    )
                case _:
                    return httpx.Response(404, json={"detail": "Not found"})

        app, settings = self._build_app(handler, rate_limit_requests=2, rate_limit_window=60)
        register_body = {
            "username": "antonio",
            "password": "SuperSecretPassword!99",
            "email": "antonio@example.com",
        }

        with TestClient(app) as client:
            r1 = client.post("/api/v1/auth/register", json=register_body)
            r2 = client.post("/api/v1/auth/register", json=register_body)
            r3 = client.post("/api/v1/auth/register", json=register_body)
            logs_resp = client.get(
                "/internal/logs",
                headers={"X-Internal-Service-Token": settings.internal_service_token},
            )

        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r1.json()["username"], "antonio")
        self.assertEqual(r2.status_code, 201)
        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0].url.host, "registration")
        self.assertEqual(captured[0].url.path, "/register")
        self.assertIn("x-request-id", captured[0].headers)

        self.assertEqual(r3.status_code, 429)
        self.assertIn("retry-after", r3.headers)
        self.assertGreaterEqual(int(r3.headers["retry-after"]), 1)
        self.assertIn("error", r3.json())
        self.assertIn("request_id", r3.json()["error"])

        self.assertEqual(logs_resp.status_code, 200)
        event_types = [ev["event_type"] for ev in logs_resp.json()["events"]]
        self.assertIn("GATEWAY_RATE_LIMITED", event_types)
        self.assertNotIn("SuperSecretPassword!99", logs_resp.text)

    def test_token_proxy_preserves_form_urlencoded(self) -> None:
        captured: list[Any] = []

        def handler(request: Any) -> Any:
            captured.append(request)
            match (request.method, request.url.host, request.url.path):
                case ("POST", "login", "/token"):
                    return httpx.Response(
                        200,
                        json={
                            "access_token": "issued-jwt-token",
                            "token_type": "bearer",
                            "expires_in": 1800,
                        },
                    )
                case _:
                    return httpx.Response(404, json={"detail": "Not found"})

        app, _ = self._build_app(handler)
        with TestClient(app) as client:
            resp = client.post(
                "/api/v1/auth/token",
                data={
                    "grant_type": "password",
                    "username": "antonio",
                    "password": "Password123!",
                },
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["token_type"], "bearer")
        self.assertEqual(len(captured), 1)
        req = captured[0]
        self.assertEqual(req.url.host, "login")
        self.assertEqual(req.url.path, "/token")
        self.assertIn("application/x-www-form-urlencoded", req.headers.get("content-type", ""))
        raw_body = req.content.decode("utf-8")
        self.assertIn("username=antonio", raw_body)
        self.assertIn("grant_type=password", raw_body)

    def test_protected_collection_rejects_missing_bearer_token(self) -> None:
        captured: list[Any] = []

        def handler(request: Any) -> Any:
            captured.append(request)
            return httpx.Response(200, json={})

        app, _ = self._build_app(handler)
        with TestClient(app) as client:
            resp = client.get("/api/v1/collection")

        self.assertEqual(resp.status_code, 401)
        self.assertIn("error", resp.json())
        self.assertEqual(captured, [])

    def test_protected_collection_rejects_revoked_session(self) -> None:
        jti = str(uuid.uuid4())
        token = mint_test_jwt(self.private_pem, jti=jti)
        captured: list[Any] = []

        def handler(request: Any) -> Any:
            captured.append(request)
            match (request.method, request.url.host, request.url.path):
                case ("GET", "login", path) if path == f"/internal/sessions/{jti}":
                    return httpx.Response(
                        200,
                        json={"jti": jti, "active": False, "revoked": True},
                    )
                case _:
                    raise AssertionError(f"Unexpected upstream request after revocation: {request.url}")

        app, settings = self._build_app(handler)
        with TestClient(app) as client:
            resp = client.get(
                "/api/v1/collection",
                headers={"Authorization": f"Bearer {token}"},
            )

        self.assertEqual(resp.status_code, 401)
        self.assertIn("error", resp.json())
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0].url.host, "login")
        self.assertEqual(
            captured[0].headers.get("x-internal-service-token"),
            settings.internal_service_token,
        )

    def test_protected_collection_allows_active_session_and_strips_internal_headers(self) -> None:
        jti = str(uuid.uuid4())
        token = mint_test_jwt(self.private_pem, jti=jti)
        captured: list[Any] = []

        def handler(request: Any) -> Any:
            captured.append(request)
            match (request.method, request.url.host, request.url.path):
                case ("GET", "login", path) if path == f"/internal/sessions/{jti}":
                    return httpx.Response(
                        200,
                        json={"jti": jti, "active": True, "revoked": False},
                    )
                case ("GET", "cards_team", "/collection"):
                    return httpx.Response(
                        200,
                        json={"cards": [{"card_id": "pinochet", "level": 1}]},
                    )
                case _:
                    return httpx.Response(404, json={"detail": "Not found"})

        app, _ = self._build_app(handler)
        with TestClient(app) as client:
            resp = client.get(
                "/api/v1/collection",
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Internal-Service-Token": "spoofed-client-internal-token",
                    "X-Internal-Impersonate": "admin",
                },
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"cards": [{"card_id": "pinochet", "level": 1}]})
        self.assertEqual(len(captured), 2)

        cards_req = captured[1]
        self.assertEqual(cards_req.url.host, "cards_team")
        self.assertEqual(cards_req.url.path, "/collection")
        lowered_headers = {k.lower(): v for k, v in cards_req.headers.items()}
        self.assertNotIn("x-internal-service-token", lowered_headers)
        self.assertNotIn("x-internal-impersonate", lowered_headers)
        self.assertEqual(lowered_headers.get("authorization"), f"Bearer {token}")
        self.assertIn("x-request-id", lowered_headers)

    def test_cards_query_string_and_binary_image_proxy(self) -> None:
        captured: list[Any] = []

        def handler(request: Any) -> Any:
            captured.append(request)
            match (request.method, request.url.host, request.url.path):
                case ("GET", "cards_team", "/cards"):
                    return httpx.Response(
                        200,
                        json={"cards": [{"card_id": "pinochet", "level": 1, "faction": "DX"}]},
                    )
                case ("GET", "cards_team", "/cards/pinochet/image"):
                    return httpx.Response(
                        200,
                        content=FAKE_JPEG_BYTES,
                        headers={"content-type": "image/jpeg"},
                    )
                case _:
                    return httpx.Response(404, json={"detail": "Not found"})

        app, _ = self._build_app(handler)
        with TestClient(app) as client:
            list_resp = client.get("/api/v1/cards?level=1&faction=DX")
            img_resp = client.get("/api/v1/cards/pinochet/image")

        self.assertEqual(list_resp.status_code, 200)
        self.assertEqual(list_resp.json()["cards"][0]["card_id"], "pinochet")
        self.assertEqual(captured[0].url.path, "/cards")
        self.assertEqual(captured[0].url.params.get("level"), "1")
        self.assertEqual(captured[0].url.params.get("faction"), "DX")

        self.assertEqual(img_resp.status_code, 200)
        self.assertTrue(img_resp.headers.get("content-type", "").startswith("image/jpeg"))
        self.assertEqual(img_resp.content, FAKE_JPEG_BYTES)

    def test_avatar_upload_preserves_multipart_and_enforces_size_limit(self) -> None:
        jti = str(uuid.uuid4())
        token = mint_test_jwt(self.private_pem, jti=jti)
        captured: list[Any] = []

        def handler(request: Any) -> Any:
            captured.append(request)
            match (request.method, request.url.host, request.url.path):
                case ("GET", "login", path) if path == f"/internal/sessions/{jti}":
                    return httpx.Response(
                        200,
                        json={"jti": jti, "active": True, "revoked": False},
                    )
                case ("PUT", "cards_team", "/player/avatar"):
                    return httpx.Response(
                        200,
                        json={
                            "avatar_url": "/api/v1/player/avatar",
                            "content_type": "image/png",
                            "size_bytes": len(FAKE_PNG_BYTES),
                            "updated_at": "2026-12-05T18:00:00Z",
                        },
                    )
                case _:
                    return httpx.Response(404, json={"detail": "Not found"})

        app_ok, _ = self._build_app(handler, max_avatar_bytes=2_621_440)
        with TestClient(app_ok) as client:
            ok_resp = client.put(
                "/api/v1/player/avatar",
                headers={"Authorization": f"Bearer {token}"},
                files={"file": ("avatar.png", FAKE_PNG_BYTES, "image/png")},
            )

        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(ok_resp.json()["avatar_url"], "/api/v1/player/avatar")
        self.assertEqual(ok_resp.json()["content_type"], "image/png")
        avatar_req = captured[-1]
        self.assertEqual(avatar_req.url.host, "cards_team")
        self.assertEqual(avatar_req.url.path, "/player/avatar")
        content_type = avatar_req.headers.get("content-type", "")
        self.assertIn("multipart/form-data", content_type)
        self.assertIn("boundary=", content_type)
        self.assertIn(FAKE_PNG_BYTES, avatar_req.content)

        # Oversized payload must be rejected with 413 before forwarding to cards_team.
        captured_oversized: list[Any] = []

        def oversized_handler(request: Any) -> Any:
            captured_oversized.append(request)
            match (request.method, request.url.host, request.url.path):
                case ("GET", "login", path) if path == f"/internal/sessions/{jti}":
                    return httpx.Response(
                        200,
                        json={"jti": jti, "active": True, "revoked": False},
                    )
                case ("PUT", "cards_team", "/player/avatar"):
                    raise AssertionError("Oversized avatar must not be forwarded to cards_team")
                case _:
                    return httpx.Response(404, json={"detail": "Not found"})

        app_small, _ = self._build_app(oversized_handler, max_avatar_bytes=128)
        with TestClient(app_small) as client:
            too_large_resp = client.put(
                "/api/v1/player/avatar",
                headers={"Authorization": f"Bearer {token}"},
                files={"file": ("huge.png", FAKE_PNG_BYTES + (b"X" * 512), "image/png")},
            )

        self.assertEqual(too_large_resp.status_code, 413)
        self.assertIn("error", too_large_resp.json())
        self.assertFalse(
            any(req.url.host == "cards_team" for req in captured_oversized),
            "cards_team should not be called when avatar exceeds max_avatar_upload_bytes",
        )

    def test_duels_active_and_history_not_captured_by_duel_id(self) -> None:
        jti = str(uuid.uuid4())
        duel_id = str(uuid.uuid4())
        token = mint_test_jwt(self.private_pem, jti=jti)
        duel_paths_seen: list[tuple[str, str]] = []

        def handler(request: Any) -> Any:
            match (request.method, request.url.host, request.url.path):
                case ("GET", "login", path) if path == f"/internal/sessions/{jti}":
                    return httpx.Response(
                        200,
                        json={"jti": jti, "active": True, "revoked": False},
                    )
                case (method, "duels", path):
                    duel_paths_seen.append((method, path))
                    return httpx.Response(200, json={"path": path, "method": method})
                case _:
                    return httpx.Response(404, json={"detail": "Not found"})

        app, _ = self._build_app(handler)
        auth_headers = {"Authorization": f"Bearer {token}"}
        with TestClient(app) as client:
            r_active = client.get("/api/v1/duels/active", headers=auth_headers)
            r_history = client.get("/api/v1/duels/history", headers=auth_headers)
            r_history_item = client.get(f"/api/v1/duels/history/{duel_id}", headers=auth_headers)
            r_detail = client.get(f"/api/v1/duels/{duel_id}", headers=auth_headers)
            r_action = client.post(
                f"/api/v1/duels/{duel_id}/action",
                headers=auth_headers,
                json={"action": "ESCAPE"},
            )

        self.assertEqual(r_active.status_code, 200)
        self.assertEqual(r_history.status_code, 200)
        self.assertEqual(r_history_item.status_code, 200)
        self.assertEqual(r_detail.status_code, 200)
        self.assertEqual(r_action.status_code, 200)

        self.assertEqual(
            duel_paths_seen,
            [
                ("GET", "/duels/active"),
                ("GET", "/duels/history"),
                ("GET", f"/duels/history/{duel_id}"),
                ("GET", f"/duels/{duel_id}"),
                ("POST", f"/duels/{duel_id}/action"),
            ],
        )

    def test_upstream_connect_error_returns_502_and_logs_event(self) -> None:
        def handler(request: Any) -> Any:
            raise httpx.ConnectError("Connection refused", request=request)

        app, settings = self._build_app(handler)
        with TestClient(app) as client:
            resp = client.get("/api/v1/cards")
            logs_resp = client.get(
                "/internal/logs",
                headers={"X-Internal-Service-Token": settings.internal_service_token},
            )

        self.assertEqual(resp.status_code, 502)
        body = resp.json()
        self.assertIn("error", body)
        self.assertTrue(bool(body["error"].get("code")))
        self.assertTrue(bool(body["error"].get("message")))
        self.assertTrue(bool(body["error"].get("request_id")))

        self.assertEqual(logs_resp.status_code, 200)
        event_types = [ev["event_type"] for ev in logs_resp.json()["events"]]
        self.assertIn("GATEWAY_UPSTREAM_ERROR", event_types)

    def test_logger_not_exposed_and_path_traversal_blocked_end_to_end(self) -> None:
        captured: list[Any] = []

        def handler(request: Any) -> Any:
            captured.append(request)
            return httpx.Response(200, json={})

        app, _ = self._build_app(handler)
        with TestClient(app) as client:
            logs_resp = client.get("/api/v1/logs")
            traversal_resp = client.get("/api/v1/cards/..%2Finternal%2Flogs")

        self.assertEqual(logs_resp.status_code, 404)
        self.assertIn(traversal_resp.status_code, (400, 404, 422))
        self.assertEqual(captured, [])

    def test_cors_allows_standalone_frontend_origin_only(self) -> None:
        def handler(request: Any) -> Any:
            return httpx.Response(200, json={"cards": []})

        app, _ = self._build_app(handler)
        with TestClient(app) as client:
            allowed_resp = client.options(
                "/api/v1/cards",
                headers={
                    "Origin": "http://localhost:4173",
                    "Access-Control-Request-Method": "GET",
                },
            )
            blocked_resp = client.options(
                "/api/v1/cards",
                headers={
                    "Origin": "https://evil.example",
                    "Access-Control-Request-Method": "GET",
                },
            )

        self.assertEqual(
            allowed_resp.headers.get("access-control-allow-origin"),
            "http://localhost:4173",
        )
        self.assertNotEqual(
            blocked_resp.headers.get("access-control-allow-origin"),
            "https://evil.example",
        )

    def test_openapi_schema_exposes_all_25_routes_and_excludes_logger(self) -> None:
        def handler(request: Any) -> Any:
            raise AssertionError(f"Unexpected upstream call: {request.url}")

        app, _ = self._build_app(handler)
        with TestClient(app) as client:
            resp = client.get("/openapi.json")

        self.assertEqual(resp.status_code, 200)
        schema = resp.json()
        paths = schema.get("paths", {})
        expected_operations = {
            ("get", "/health"),
            ("get", "/internal/logs"),
            ("post", "/api/v1/auth/register"),
            ("post", "/api/v1/auth/token"),
            ("post", "/api/v1/auth/logout"),
            ("get", "/api/v1/auth/session"),
            ("post", "/api/v1/player/initialize"),
            ("get", "/api/v1/player/profile"),
            ("put", "/api/v1/player/avatar"),
            ("get", "/api/v1/player/avatar"),
            ("get", "/api/v1/cards"),
            ("get", "/api/v1/cards/{card_id}"),
            ("get", "/api/v1/cards/{card_id}/image"),
            ("get", "/api/v1/collection"),
            ("get", "/api/v1/team"),
            ("put", "/api/v1/team"),
            ("patch", "/api/v1/team/swap"),
            ("post", "/api/v1/team/validate"),
            ("get", "/api/v1/encounters"),
            ("post", "/api/v1/duels"),
            ("get", "/api/v1/duels/active"),
            ("get", "/api/v1/duels/history"),
            ("get", "/api/v1/duels/history/{duel_id}"),
            ("get", "/api/v1/duels/{duel_id}"),
            ("post", "/api/v1/duels/{duel_id}/action"),
        }
        actual_operations = {
            (method.lower(), path)
            for path, methods in paths.items()
            for method in methods
            if method.lower() in {"get", "post", "put", "patch", "delete"}
        }
        self.assertEqual(actual_operations, expected_operations)
        self.assertNotIn("/logs", paths)
        self.assertNotIn("/api/v1/logs", paths)

    def test_internal_logs_invalid_query_returns_uniform_422_error(self) -> None:
        def handler(request: Any) -> Any:
            raise AssertionError(f"Unexpected upstream call: {request.url}")

        app, settings = self._build_app(handler)
        with TestClient(app) as client:
            resp = client.get(
                "/internal/logs",
                params={"limit": 999},
                headers={
                    "X-Internal-Service-Token": settings.internal_service_token,
                    "X-Request-ID": "req-validation-422",
                },
            )

        self.assertEqual(resp.status_code, 422)
        body = resp.json()
        self.assertEqual(body["error"]["code"], "VALIDATION_ERROR")
        self.assertEqual(body["error"]["request_id"], "req-validation-422")
        self.assertIn("errors", body["error"]["details"])

    def test_upstream_read_timeout_returns_504_on_session_and_proxy(self) -> None:
        jti = str(uuid.uuid4())
        token = mint_test_jwt(self.private_pem, jti=jti)

        def login_timeout_handler(request: Any) -> Any:
            raise httpx.ReadTimeout("Login timed out", request=request)

        app_login_to, settings_login_to = self._build_app(login_timeout_handler)
        with TestClient(app_login_to) as client:
            resp_login = client.get(
                "/api/v1/duels/active",
                headers={"Authorization": f"Bearer {token}"},
            )
            logs_login = client.get(
                "/internal/logs",
                headers={"X-Internal-Service-Token": settings_login_to.internal_service_token},
            )

        self.assertEqual(resp_login.status_code, 504)
        self.assertEqual(resp_login.json()["error"]["code"], "UPSTREAM_TIMEOUT")
        self.assertIn(
            "GATEWAY_UPSTREAM_ERROR",
            [ev["event_type"] for ev in logs_login.json()["events"]],
        )

        def duels_timeout_handler(request: Any) -> Any:
            match (request.method, request.url.host, request.url.path):
                case ("GET", "login", path) if path == f"/internal/sessions/{jti}":
                    return httpx.Response(
                        200,
                        json={"jti": jti, "active": True, "revoked": False},
                    )
                case ("GET", "duels", "/duels/active"):
                    raise httpx.ReadTimeout("Duels timed out", request=request)
                case _:
                    return httpx.Response(404, json={"detail": "Not found"})

        app_duels_to, settings_duels_to = self._build_app(duels_timeout_handler)
        with TestClient(app_duels_to) as client:
            resp_duels = client.get(
                "/api/v1/duels/active",
                headers={"Authorization": f"Bearer {token}"},
            )
            logs_duels = client.get(
                "/internal/logs",
                headers={"X-Internal-Service-Token": settings_duels_to.internal_service_token},
            )

        self.assertEqual(resp_duels.status_code, 504)
        self.assertEqual(resp_duels.json()["error"]["code"], "UPSTREAM_TIMEOUT")
        self.assertIn(
            "GATEWAY_UPSTREAM_ERROR",
            [ev["event_type"] for ev in logs_duels.json()["events"]],
        )

    def test_auth_session_and_logout_proxy_flow(self) -> None:
        jti = str(uuid.uuid4())
        token = mint_test_jwt(self.private_pem, jti=jti, username="antonio")
        revoked_state = {"revoked": False}
        seen_paths: list[tuple[str, str, str]] = []

        def handler(request: Any) -> Any:
            seen_paths.append((request.method, request.url.host, request.url.path))
            match (request.method, request.url.host, request.url.path):
                case ("GET", "login", path) if path == f"/internal/sessions/{jti}":
                    return httpx.Response(
                        200,
                        json={
                            "jti": jti,
                            "active": not revoked_state["revoked"],
                            "revoked": revoked_state["revoked"],
                        },
                    )
                case ("GET", "login", "/session"):
                    return httpx.Response(
                        200,
                        json={
                            "user_id": "u-1",
                            "username": "antonio",
                            "jti": jti,
                            "expires_at": "2026-12-04T22:00:00Z",
                        },
                    )
                case ("POST", "login", "/logout"):
                    revoked_state["revoked"] = True
                    return httpx.Response(
                        200,
                        json={"message": "Session revoked successfully."},
                    )
                case _:
                    return httpx.Response(404, json={"detail": "Not found"})

        app, _ = self._build_app(handler)
        auth_headers = {"Authorization": f"Bearer {token}"}
        with TestClient(app) as client:
            session_before = client.get("/api/v1/auth/session", headers=auth_headers)
            logout_resp = client.post("/api/v1/auth/logout", headers=auth_headers)
            session_after = client.get("/api/v1/auth/session", headers=auth_headers)

        self.assertEqual(session_before.status_code, 200)
        self.assertEqual(session_before.json()["jti"], jti)
        self.assertEqual(session_before.headers.get("cache-control"), "no-store")

        self.assertEqual(logout_resp.status_code, 200)
        self.assertEqual(logout_resp.json()["message"], "Session revoked successfully.")

        self.assertEqual(session_after.status_code, 401)
        self.assertEqual(session_after.json()["error"]["code"], "SESSION_REVOKED")
        self.assertIn(("GET", "login", "/session"), seen_paths)
        self.assertIn(("POST", "login", "/logout"), seen_paths)


@unittest.skipUnless(
    CARDS_TEAM_AVAILABLE,
    "Requires fastapi, httpx, and src.backend.cards_team (run via uv run pytest)",
)
class TestGatewayCardsTeamContract(unittest.TestCase):
    """In-process ASGI contract tests verifying real Gateway <-> real cards_team interop."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.private_pem, cls.public_pem = generate_rsa_keypair_pem()

    def test_gateway_proxies_catalog_player_team_and_avatar_to_real_cards_team(self) -> None:
        user_id = str(uuid.uuid4())
        jti = str(uuid.uuid4())
        token = mint_test_jwt(self.private_pem, sub=user_id, jti=jti, username="antonio_tamer")

        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp_path = Path(tmp_dir)
                jwt_pub_path = tmp_path / "jwt_public.pem"
                jwt_pub_path.write_text(self.public_pem, encoding="utf-8")

                cards_settings = CardsTeamSettings(
                    sqlite_path=tmp_path / "db" / "cards_team.db",
                    catalog_path=REPO_ROOT / "cards" / "catalog.json",
                    cards_img_dir=REPO_ROOT / "cards" / "img",
                    avatars_dir=tmp_path / "avatars",
                    jwt_public_key_path=jwt_pub_path,
                    db_master_key=secrets.token_bytes(32),
                    internal_service_token="test-internal-token-cards-contract",
                )
                cards_app = create_cards_team_app(settings=cards_settings)
                cards_transport = httpx.ASGITransport(app=cards_app)

                class _RouterTransport(httpx.AsyncBaseTransport):
                    async def handle_async_request(
                        self,
                        request: httpx.Request,
                    ) -> httpx.Response:
                        match (request.method, request.url.host, request.url.path):
                            case ("GET", "login", path) if path == f"/internal/sessions/{jti}":
                                return httpx.Response(
                                    200,
                                    json={"jti": jti, "active": True, "revoked": False},
                                )
                            case (_, "cards_team", _):
                                return await cards_transport.handle_async_request(request)
                            case _:
                                return httpx.Response(404, json={"detail": "Not found"})

                gw_settings = make_test_settings(
                    self.public_pem,
                    internal_token="test-internal-token-cards-contract",
                )
                self.assertGreater(
                    gw_settings.max_avatar_upload_bytes,
                    CARDS_TEAM_AVATAR_MAX_BYTES,
                )

                async with (
                    cards_app.router.lifespan_context(cards_app),
                    httpx.AsyncClient(transport=_RouterTransport()) as upstream_client,
                ):
                    gw_app = create_app(settings=gw_settings, http_client=upstream_client)
                    async with (
                        gw_app.router.lifespan_context(gw_app),
                        httpx.AsyncClient(
                            transport=httpx.ASGITransport(app=gw_app),
                            base_url="https://gateway.test",
                        ) as client,
                    ):
                        # 1. Public catalog + query params + real JPEG artwork
                        cards_resp = await client.get("/api/v1/cards?level=1&faction=DX")
                        self.assertEqual(cards_resp.status_code, 200)
                        cards_body = cards_resp.json()
                        self.assertGreater(cards_body["count"], 0)
                        first_card = cards_body["cards"][0]
                        self.assertEqual(first_card["level"], 1)
                        self.assertEqual(first_card["faction"], "DX")
                        self.assertEqual(
                            first_card["image_url"],
                            f"/api/v1/cards/{first_card['card_id']}/image",
                        )

                        detail_resp = await client.get(f"/api/v1/cards/{first_card['card_id']}")
                        self.assertEqual(detail_resp.status_code, 200)
                        self.assertEqual(detail_resp.json()["card_id"], first_card["card_id"])

                        img_resp = await client.get(first_card["image_url"])
                        self.assertEqual(img_resp.status_code, 200)
                        self.assertTrue(
                            img_resp.headers.get("content-type", "").startswith("image/jpeg")
                        )
                        self.assertTrue(img_resp.content.startswith(b"\xff\xd8\xff"))

                        missing_resp = await client.get(
                            "/api/v1/cards/card_does_not_exist",
                            headers={"X-Request-ID": "req-card-404"},
                        )
                        self.assertEqual(missing_resp.status_code, 404)
                        self.assertEqual(
                            missing_resp.json()["error"]["request_id"],
                            "req-card-404",
                        )

                        # 2. Protected player initialize + profile + collection + team
                        auth = {
                            "Authorization": f"Bearer {token}",
                            "X-Request-ID": "req-cards-e2e",
                        }
                        init_resp = await client.post(
                            "/api/v1/player/initialize",
                            headers=auth,
                            json={"faction": "DX"},
                        )
                        self.assertEqual(init_resp.status_code, 201)
                        init_data = init_resp.json()
                        self.assertEqual(init_data["user_id"], user_id)
                        self.assertEqual(init_data["faction"], "DX")
                        self.assertEqual(len(init_data["starter_cards"]), 5)
                        starter_ids = [c["instance_id"] for c in init_data["starter_cards"]]

                        profile_resp = await client.get("/api/v1/player/profile", headers=auth)
                        self.assertEqual(profile_resp.status_code, 200)
                        self.assertTrue(profile_resp.json()["initialized"])

                        coll_resp = await client.get("/api/v1/collection", headers=auth)
                        self.assertEqual(coll_resp.status_code, 200)
                        self.assertEqual(coll_resp.json()["count"], 5)

                        val_resp = await client.post(
                            "/api/v1/team/validate",
                            headers=auth,
                            json={"card_instance_ids": starter_ids},
                        )
                        self.assertEqual(val_resp.status_code, 200)
                        self.assertTrue(val_resp.json()["valid"])

                        put_team_resp = await client.put(
                            "/api/v1/team",
                            headers=auth,
                            json={"card_instance_ids": starter_ids},
                        )
                        self.assertEqual(put_team_resp.status_code, 200)
                        self.assertTrue(put_team_resp.json()["valid"])
                        self.assertEqual(put_team_resp.json()["size"], 5)

                        get_team_resp = await client.get("/api/v1/team", headers=auth)
                        self.assertEqual(get_team_resp.status_code, 200)
                        self.assertEqual(get_team_resp.json()["card_instance_ids"], starter_ids)

                        # 3. Avatar upload/download & two-tier size limits (2 MiB cards_team vs 2.5 MiB gateway)
                        avatar_ok = await client.put(
                            "/api/v1/player/avatar",
                            headers=auth,
                            files={"file": ("avatar.png", FAKE_PNG_BYTES, "image/png")},
                        )
                        self.assertEqual(avatar_ok.status_code, 200)
                        self.assertEqual(avatar_ok.json()["avatar_url"], "/api/v1/player/avatar")
                        self.assertEqual(avatar_ok.json()["content_type"], "image/png")

                        avatar_get = await client.get("/api/v1/player/avatar", headers=auth)
                        self.assertEqual(avatar_get.status_code, 200)
                        self.assertTrue(
                            avatar_get.headers.get("content-type", "").startswith("image/png")
                        )
                        self.assertEqual(avatar_get.content, FAKE_PNG_BYTES)

                        avatar_bad_magic = await client.put(
                            "/api/v1/player/avatar",
                            headers=auth,
                            files={"file": ("bad.txt", b"not-an-image", "text/plain")},
                        )
                        self.assertEqual(avatar_bad_magic.status_code, 400)
                        self.assertEqual(
                            avatar_bad_magic.json()["error"]["code"],
                            "INVALID_AVATAR_IMAGE",
                        )

                        # > 2 MiB but < 2.5 MiB: passes gateway headroom, rejected by cards_team (413 AVATAR_TOO_LARGE)
                        over_cards_limit = FAKE_PNG_BYTES + (b"\x00" * (CARDS_TEAM_AVATAR_MAX_BYTES + 1024))
                        avatar_over_cards = await client.put(
                            "/api/v1/player/avatar",
                            headers=auth,
                            files={"file": ("big.png", over_cards_limit, "image/png")},
                        )
                        self.assertEqual(avatar_over_cards.status_code, 413)
                        self.assertEqual(
                            avatar_over_cards.json()["error"]["code"],
                            "AVATAR_TOO_LARGE",
                        )

                        # > 2.5 MiB: blocked early at gateway anti-DoS cap (413 PAYLOAD_TOO_LARGE)
                        over_gw_limit = FAKE_PNG_BYTES + (b"\x00" * gw_settings.max_avatar_upload_bytes)
                        avatar_over_gw = await client.put(
                            "/api/v1/player/avatar",
                            headers=auth,
                            files={"file": ("huge.png", over_gw_limit, "image/png")},
                        )
                        self.assertEqual(avatar_over_gw.status_code, 413)
                        self.assertEqual(
                            avatar_over_gw.json()["error"]["code"],
                            "PAYLOAD_TOO_LARGE",
                        )

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
