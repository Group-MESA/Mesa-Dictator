"""OpenAPI 3.1 export and contract-parity tests for the Login service."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import yaml
from fastapi.testclient import TestClient

from src.backend.login.app.config import Settings
from src.backend.login.app.log_buffer import AuditLogBuffer
from src.backend.login.app.main import create_app
from src.backend.login.tests.unit.conftest import FakeAsyncRedis
from src.backend.registration.app.bloom import BloomFilter

_REPO_ROOT = Path(__file__).resolve().parents[5]
_OPENAPI_YAML_PATH = _REPO_ROOT / "docs" / "openapi" / "login.yaml"

_EXPECTED_PATHS: dict[str, dict[str, set[str]]] = {
    "/health": {"get": {"200"}},
    "/token": {"post": {"200", "401", "422", "503"}},
    "/logout": {"post": {"200", "401"}},
    "/session": {"get": {"200", "401"}},
    "/.well-known/jwks.json": {"get": {"200"}},
    "/internal/sessions/{jti}": {"get": {"200", "403", "422"}},
    "/internal/logs": {"get": {"200", "403", "422"}},
}

_SECURITY_REQUIREMENTS: dict[tuple[str, str], list[dict[str, list[Any]]] | None] = {
    ("/health", "get"): None,
    ("/token", "post"): None,
    ("/logout", "post"): [{"BearerAuth": []}],
    ("/session", "get"): [{"BearerAuth": []}],
    ("/.well-known/jwks.json", "get"): None,
    ("/internal/sessions/{jti}", "get"): [{"InternalToken": []}],
    ("/internal/logs", "get"): [{"InternalToken": []}],
}

_EXPECTED_SCHEMAS: set[str] = {
    "AuditLogEvent",
    "ErrorDetail",
    "ErrorResponse",
    "HealthResponse",
    "InternalLogsResponse",
    "InternalSessionStatusResponse",
    "JWKItem",
    "JWKSResponse",
    "LogoutResponse",
    "SessionInfoResponse",
    "TokenResponse",
}


def _load_yaml_spec() -> dict[str, Any]:
    """Load and parse the canonical Login OpenAPI YAML specification."""
    raw = yaml.safe_load(_OPENAPI_YAML_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def _extract_security_schemes(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Extract components.securitySchemes via structural pattern matching."""
    match spec:
        case {"components": {"securitySchemes": dict(schemes)}}:
            return schemes
        case _:
            raise AssertionError("Missing components.securitySchemes")


def _extract_schemas(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Extract components.schemas mapping from an OpenAPI document."""
    match spec:
        case {"components": {"schemas": dict(schemas)}}:
            return schemas
        case _:
            raise AssertionError("Missing components.schemas")


def _resolve_form_schema(spec: dict[str, Any]) -> dict[str, Any]:
    """Resolve POST /token application/x-www-form-urlencoded schema across $ref."""
    match spec:
        case {
            "paths": {
                "/token": {
                    "post": {
                        "requestBody": {
                            "content": {
                                "application/x-www-form-urlencoded": {
                                    "schema": dict(schema)
                                }
                            }
                        }
                    }
                }
            }
        }:
            if "$ref" in schema:
                ref_name = str(schema["$ref"]).rsplit("/", 1)[-1]
                return _extract_schemas(spec)[ref_name]
            return schema
        case _:
            raise AssertionError("Missing /token form-urlencoded requestBody")


def test_exported_openapi_matches_canonical_yaml_metadata_and_security() -> None:
    """FastAPI create_app().openapi() exports 3.1.0 matching YAML metadata & schemes."""
    yaml_spec = _load_yaml_spec()
    exported = create_app().openapi()

    assert exported["openapi"].startswith("3.1.")
    assert yaml_spec["openapi"] == "3.1.0"

    assert exported["info"]["title"] == yaml_spec["info"]["title"]
    assert exported["info"]["version"] == yaml_spec["info"]["version"]
    assert exported["info"]["description"] == yaml_spec["info"]["description"]
    assert exported["servers"] == yaml_spec["servers"]

    exported_schemes = _extract_security_schemes(exported)
    yaml_schemes = _extract_security_schemes(yaml_spec)
    assert exported_schemes == {
        "BearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
        },
        "InternalToken": {
            "type": "apiKey",
            "in": "header",
            "name": "X-Internal-Service-Token",
        },
    }
    assert yaml_schemes == exported_schemes


def test_exported_openapi_matches_yaml_paths_methods_and_statuses() -> None:
    """Every path, method, response status code, /token form, and security matches YAML."""
    yaml_spec = _load_yaml_spec()
    exported = create_app().openapi()

    for spec_name, spec in (("yaml", yaml_spec), ("exported", exported)):
        paths = spec.get("paths", {})
        assert set(paths.keys()) == set(_EXPECTED_PATHS.keys()), spec_name

        for path, expected_methods in _EXPECTED_PATHS.items():
            methods_map = paths[path]
            assert set(methods_map.keys()) == set(expected_methods.keys()), (
                spec_name,
                path,
            )
            for method, expected_codes in expected_methods.items():
                operation = methods_map[method]
                match operation:
                    case {"responses": dict(responses)}:
                        assert set(responses.keys()) == expected_codes, (
                            spec_name,
                            path,
                            method,
                        )
                    case _:
                        raise AssertionError(
                            f"Missing responses for {spec_name} {method} {path}"
                        )

                expected_sec = _SECURITY_REQUIREMENTS[(path, method)]
                if expected_sec is None:
                    assert not operation.get("security"), (spec_name, path, method)
                else:
                    assert operation.get("security") == expected_sec, (
                        spec_name,
                        path,
                        method,
                    )

        form_schema = _resolve_form_schema(spec)
        assert set(form_schema.get("properties", {}).keys()) == {
            "grant_type",
            "username",
            "password",
        }
        assert set(form_schema.get("required", [])) == {"username", "password"}


def test_exported_openapi_schemas_match_canonical_yaml() -> None:
    """All 11 canonical schemas match YAML properties with no HTTPValidationError."""
    yaml_schemas = _extract_schemas(_load_yaml_spec())
    exported_schemas = _extract_schemas(create_app().openapi())

    assert "HTTPValidationError" not in exported_schemas
    assert set(yaml_schemas.keys()) == _EXPECTED_SCHEMAS
    assert _EXPECTED_SCHEMAS.issubset(set(exported_schemas.keys()))
    assert (set(exported_schemas.keys()) - _EXPECTED_SCHEMAS) <= {
        "Body_issue_token_token_post"
    }

    for schema_name in _EXPECTED_SCHEMAS:
        yaml_props = set(yaml_schemas[schema_name].get("properties", {}).keys())
        exported_props = set(exported_schemas[schema_name].get("properties", {}).keys())
        assert exported_props == yaml_props, schema_name


def test_live_openapi_json_endpoint(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    """GET /openapi.json serves the exported schema over HTTP with security headers."""
    bf = BloomFilter(version=1)
    bf.add("ash_ketchum")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=bf.to_snapshot().to_dict())

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    buf = AuditLogBuffer(max_events=login_settings.log_buffer_maxlen)
    app = create_app(
        settings=login_settings,
        redis_client=fake_redis,  # type: ignore[arg-type]
        http_client=http_client,
        log_buffer=buf,
    )

    with TestClient(app) as client:
        resp = client.get("/openapi.json")
        assert resp.status_code == 200
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["Cache-Control"] == "no-store"

        payload = resp.json()
        assert payload["info"]["title"] == "Monster Tamers - Login Service"
        assert set(payload["paths"].keys()) == set(_EXPECTED_PATHS.keys())
        assert _EXPECTED_SCHEMAS.issubset(set(_extract_schemas(payload).keys()))
