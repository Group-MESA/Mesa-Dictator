"""OpenAPI 3.1 export and contract-parity tests for the Registration service."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from fastapi.testclient import TestClient

from src.backend.registration.app.config import Settings
from src.backend.registration.app.log_buffer import AuditLogBuffer
from src.backend.registration.app.main import create_app
from src.backend.registration.app.repository import RegistrationRepository
from src.backend.registration.tests.unit.conftest import FakeAsyncRedis

_REPO_ROOT = Path(__file__).resolve().parents[5]
_OPENAPI_YAML_PATH = _REPO_ROOT / "docs" / "openapi" / "registration.yaml"

_EXPECTED_PATHS: dict[str, dict[str, set[str]]] = {
    "/health": {"get": {"200"}},
    "/register": {"post": {"201", "409", "422"}},
    "/internal/bloom-filter": {"get": {"200", "403"}},
    "/internal/verify-credentials": {"post": {"200", "401", "403", "422"}},
    "/internal/logs": {"get": {"200", "403", "422"}},
}

_INTERNAL_OPERATIONS: set[tuple[str, str]] = {
    ("/internal/bloom-filter", "get"),
    ("/internal/verify-credentials", "post"),
    ("/internal/logs", "get"),
}

_EXPECTED_SCHEMAS: set[str] = {
    "AuditLogEvent",
    "BloomFilterResponse",
    "ErrorDetail",
    "ErrorResponse",
    "HealthResponse",
    "InternalLogsResponse",
    "RegisterRequest",
    "RegisterResponse",
    "VerifyCredentialsRequest",
    "VerifyCredentialsResponse",
}


def _load_yaml_spec() -> dict[str, Any]:
    """Load and parse the canonical Registration OpenAPI YAML specification."""
    raw = yaml.safe_load(_OPENAPI_YAML_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def _extract_security_scheme(spec: dict[str, Any]) -> dict[str, Any]:
    """Extract components.securitySchemes.InternalToken using structural matching."""
    match spec:
        case {
            "components": {
                "securitySchemes": {
                    "InternalToken": dict(scheme),
                }
            }
        }:
            return scheme
        case _:
            raise AssertionError("Missing components.securitySchemes.InternalToken")


def _extract_schemas(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Extract components.schemas mapping from an OpenAPI document."""
    match spec:
        case {"components": {"schemas": dict(schemas)}}:
            return schemas
        case _:
            raise AssertionError("Missing components.schemas")


def test_exported_openapi_matches_canonical_yaml_metadata_and_security() -> None:
    """FastAPI create_app().openapi() exports 3.1.0 matching YAML metadata & InternalToken."""
    yaml_spec = _load_yaml_spec()
    exported = create_app().openapi()

    assert exported["openapi"].startswith("3.1.")
    assert yaml_spec["openapi"] == "3.1.0"

    assert exported["info"]["title"] == yaml_spec["info"]["title"]
    assert exported["info"]["version"] == yaml_spec["info"]["version"]
    assert exported["info"]["description"] == yaml_spec["info"]["description"]
    assert exported["servers"] == yaml_spec["servers"]

    exported_scheme = _extract_security_scheme(exported)
    yaml_scheme = _extract_security_scheme(yaml_spec)
    assert exported_scheme == {
        "type": "apiKey",
        "in": "header",
        "name": "X-Internal-Service-Token",
    }
    assert yaml_scheme == exported_scheme


def test_exported_openapi_matches_yaml_paths_methods_and_statuses() -> None:
    """Every path, HTTP method, response status code, and security rule matches YAML."""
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

                if (path, method) in _INTERNAL_OPERATIONS:
                    assert operation.get("security") == [{"InternalToken": []}], (
                        spec_name,
                        path,
                        method,
                    )
                else:
                    assert not operation.get("security"), (spec_name, path, method)


def test_exported_openapi_schemas_match_canonical_yaml() -> None:
    """Exported schemas match canonical YAML names/properties with no HTTPValidationError."""
    yaml_schemas = _extract_schemas(_load_yaml_spec())
    exported_schemas = _extract_schemas(create_app().openapi())

    assert "HTTPValidationError" not in exported_schemas
    assert set(yaml_schemas.keys()) == _EXPECTED_SCHEMAS
    assert set(exported_schemas.keys()) == _EXPECTED_SCHEMAS

    for schema_name in _EXPECTED_SCHEMAS:
        yaml_props = set(yaml_schemas[schema_name].get("properties", {}).keys())
        exported_props = set(exported_schemas[schema_name].get("properties", {}).keys())
        assert exported_props == yaml_props, schema_name


def test_live_openapi_json_endpoint(
    test_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    """GET /openapi.json serves the exported schema over HTTP with security headers."""
    repo = RegistrationRepository(test_settings, fake_redis)  # type: ignore[arg-type]
    buf = AuditLogBuffer(max_events=test_settings.log_buffer_maxlen)
    app = create_app(settings=test_settings, repo=repo, log_buffer=buf)

    with TestClient(app) as client:
        resp = client.get("/openapi.json")
        assert resp.status_code == 200
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["Cache-Control"] == "no-store"

        payload = resp.json()
        assert payload["info"]["title"] == "Monster Tamers - Registration Service"
        assert set(payload["paths"].keys()) == set(_EXPECTED_PATHS.keys())
        assert set(_extract_schemas(payload).keys()) == _EXPECTED_SCHEMAS
