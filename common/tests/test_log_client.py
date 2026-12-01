"""Unit tests for common.log_client."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi import BackgroundTasks, FastAPI
from fastapi.testclient import TestClient

from common.log_client import (
    DEFAULT_LOG_SERVICE_URL,
    build_log_event,
    emit_log,
    send_log_event,
)
from common.secure import harden


# Verifica che build_log_event rimuova control char (CWE-117), normalizzi NaN/Inf e mantenga int/bool/float/None.
def test_build_log_event_sanitizes_cwe117_and_preserves_scalar_types() -> None:
    event = build_log_event(
        service="auth\nfake",
        event_type="LOGIN\rFAIL",
        level="warn",
        user_id="u\x001",
        payload={
            "bad\nkey": "line1\nline2",
            "items": ["ok", "a\tb"],
            "turns": 7,
            "won": True,
            "ratio": 0.75,
            "note": None,
            "nan_num": float("nan"),
            "inf_num": float("inf"),
        },
    )
    assert event["timestamp"].endswith("Z")
    assert event["trace_id"]
    assert event["service"] == "auth fake"
    assert event["level"] == "WARN"
    assert event["event_type"] == "LOGIN FAIL"
    assert event["user_id"] == "u 1"
    assert event["payload"] == {
        "bad key": "line1 line2",
        "items": ["ok", "a b"],
        "turns": 7,
        "won": True,
        "ratio": 0.75,
        "note": None,
        "nan_num": "nan",
        "inf_num": "inf",
    }
    assert type(event["payload"]["turns"]) is int
    assert type(event["payload"]["won"]) is bool


# Verifica il troncamento ai limiti massimi (64, 16, 128 e 1000 caratteri) sui campi dell'evento log.
def test_build_log_event_truncates_fields_to_configured_limits() -> None:
    long_str = "A" * 1500
    event = build_log_event(
        service=long_str,
        level=long_str,
        event_type=long_str,
        user_id=long_str,
        trace_id=long_str,
        payload={long_str: long_str},
    )

    assert len(event["service"]) == 64
    assert len(event["level"]) == 16
    assert len(event["event_type"]) == 128
    assert len(event["user_id"]) == 128
    assert len(event["trace_id"]) == 128
    payload_keys = list(event["payload"].keys())
    assert len(payload_keys[0]) == 128
    assert len(event["payload"][payload_keys[0]]) == 1000


# Verifica che send_log_event invii POST JSON esattamente sull'URL di log-service con il body atteso.
def test_send_log_event_posts_expected_url_and_json_body(
    temp_ca_bundle: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LOG_SERVICE_URL", raising=False)
    captured: list[tuple[str, str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append((request.method, str(request.url), json.loads(request.content)))
        return httpx.Response(201, json={"stored": True})

    event = build_log_event(
        service="battle",
        event_type="START_ENCOUNTER",
        user_id="user-42",
        trace_id="trace-1",
        payload={"difficulty": "Hard", "cards": 5},
    )
    ok = asyncio.run(send_log_event(event, transport=httpx.MockTransport(handler)))

    assert ok is True
    assert len(captured) == 1
    method, url, body = captured[0]
    assert method == "POST"
    assert url == DEFAULT_LOG_SERVICE_URL
    assert body == event


# Verifica che HTTP 500, ConnectError o CA mancante restituiscano False senza mai sollevare eccezioni.
def test_send_log_event_returns_false_without_raising_on_failures(
    temp_ca_bundle: object, tmp_path: object
) -> None:
    def err_500(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "db_down"})

    def connect_err(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unreachable", request=request)

    event = build_log_event(service="battle", event_type="END_ENCOUNTER", trace_id="trace-2")
    assert asyncio.run(send_log_event(event, transport=httpx.MockTransport(err_500))) is False
    assert asyncio.run(send_log_event(event, transport=httpx.MockTransport(connect_err))) is False
    assert (
        asyncio.run(
            send_log_event(
                event,
                ca_path=f"{tmp_path}/missing-ca.pem",
                transport=httpx.MockTransport(err_500),
            )
        )
        is False
    )


# Verifica l'invio asincrono con BackgroundTasks e che un log-service irraggiungibile non blocchi la rotta HTTP.
def test_emit_log_with_background_tasks_delivers_payload_and_never_blocks(
    temp_ca_bundle: object,
) -> None:
    delivered: list[tuple[str, dict[str, object]]] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        delivered.append((str(request.url), json.loads(request.content)))
        return httpx.Response(201, json={"stored": True})

    def fail_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unreachable", request=request)

    app = harden(FastAPI())

    @app.post("/ok")
    def route_ok(bg: BackgroundTasks) -> dict[str, bool]:
        emit_log(
            bg,
            service="auth",
            event_type="OK",
            user_id="u1",
            payload={"ok": True},
            log_url="https://log-service:5005/internal/logs",
            transport=httpx.MockTransport(ok_handler),
        )
        return {"ok": True}

    @app.post("/down")
    def route_down(bg: BackgroundTasks) -> dict[str, bool]:
        emit_log(
            bg,
            service="auth",
            event_type="DOWN",
            transport=httpx.MockTransport(fail_handler),
        )
        return {"ok": True}

    client = TestClient(app)
    assert client.post("/ok").status_code == 200
    assert len(delivered) == 1
    assert delivered[0][0] == "https://log-service:5005/internal/logs"
    assert delivered[0][1]["event_type"] == "OK"
    assert delivered[0][1]["payload"] == {"ok": True}

    assert client.post("/down").status_code == 200
    assert emit_log(None, service="auth", event_type="NOOP")["service"] == "auth"
