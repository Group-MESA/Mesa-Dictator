"""Unit tests for common.https_client."""

from __future__ import annotations

import asyncio
import ssl
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException

import common.https_client as https_mod
from common.https_client import (
    DEFAULT_TIMEOUT,
    CircuitBreaker,
    ServiceClient,
    create_ssl_context,
    resolve_ca_bundle,
)
from common.tests.conftest import build_self_signed_cert


# ---------------------------------------------------------------------------
# Risoluzione CA bundle e verifica TLS reale tramite SSLContext
# ---------------------------------------------------------------------------


# Verifica l'ordine di priorità nella ricerca di ca-bundle.pem (esplicito > env > Docker secrets > locale).
def test_resolve_ca_bundle_fallback_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    explicit = tmp_path / "explicit-ca.pem"
    env_ca = tmp_path / "env-ca.pem"
    docker_ca_1 = tmp_path / "docker-ca"
    docker_ca_2 = tmp_path / "docker-ca-bundle.pem"
    local_ca = tmp_path / "local-ca-bundle.pem"

    monkeypatch.setattr(https_mod, "_DOCKER_CA_PATHS", (docker_ca_1, docker_ca_2))
    monkeypatch.setattr(https_mod, "_LOCAL_CA_PATH", local_ca)
    monkeypatch.delenv("CA_BUNDLE_PATH", raising=False)

    assert resolve_ca_bundle() == str(local_ca)

    docker_ca_2.write_text("ca2", encoding="utf-8")
    assert resolve_ca_bundle() == str(docker_ca_2)

    docker_ca_1.write_text("ca1", encoding="utf-8")
    assert resolve_ca_bundle() == str(docker_ca_1)

    monkeypatch.setenv("CA_BUNDLE_PATH", str(env_ca))
    assert resolve_ca_bundle() == str(env_ca)

    assert resolve_ca_bundle(explicit) == str(explicit)


# Verifica che un file CA mancante o corrotto generi HTTP 500 tls_configuration_error invece di FileNotFoundError.
def test_create_ssl_context_missing_or_corrupt_ca_raises_http_500(tmp_path: Path) -> None:
    missing = tmp_path / "missing-ca.pem"
    with pytest.raises(HTTPException) as exc_missing:
        create_ssl_context(missing)
    assert exc_missing.value.status_code == 500
    assert exc_missing.value.detail["error"] == "tls_configuration_error"

    corrupt = tmp_path / "corrupt-ca.pem"
    corrupt.write_text("not a valid certificate", encoding="utf-8")
    with pytest.raises(HTTPException) as exc_corrupt:
        create_ssl_context(corrupt)
    assert exc_corrupt.value.status_code == 500
    assert exc_corrupt.value.detail["error"] == "tls_configuration_error"


# Verifica un vero handshake TLS su socket locale senza MockTransport (successo con CA valida, 502 con CA errata).
def test_service_client_real_tls_handshake_without_mock_transport(tmp_path: Path) -> None:
    cert_pem, key_pem = build_self_signed_cert("localhost")
    cert_file = tmp_path / "server.crt"
    key_file = tmp_path / "server.key"
    wrong_ca_pem, _ = build_self_signed_cert("other-ca")
    wrong_ca_file = tmp_path / "wrong-ca.pem"
    cert_file.write_bytes(cert_pem)
    key_file.write_bytes(key_pem)
    wrong_ca_file.write_bytes(wrong_ca_pem)

    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))

    async def handle_conn(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.read(4096)
            body = b'{"tls":"ok"}'
            response = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n".encode("ascii")
                + b"Connection: close\r\n\r\n"
                + body
            )
            writer.write(response)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async def scenario() -> None:
        server = await asyncio.start_server(handle_conn, "127.0.0.1", 0, ssl=server_ctx)
        port = server.sockets[0].getsockname()[1]
        async with server:
            async with ServiceClient(
                f"https://127.0.0.1:{port}",
                service_name="tls-test",
                ca_path=cert_file,
            ) as trusted_client:
                resp = await trusted_client.get("/ping")
                assert resp.status_code == 200
                assert resp.json() == {"tls": "ok"}

            async with ServiceClient(
                f"https://127.0.0.1:{port}",
                service_name="tls-test",
                ca_path=wrong_ca_file,
            ) as untrusted_client:
                with pytest.raises(HTTPException) as exc_info:
                    await untrusted_client.get("/ping")
                assert exc_info.value.status_code == 502
                assert exc_info.value.detail["error"] == "bad_gateway"

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# CircuitBreaker e gestione errori/timeout di ServiceClient
# ---------------------------------------------------------------------------


# Verifica che la sequenza fail-fail-ok-fail azzeri i fallimenti al 200 e mantenga il circuito CLOSED a 1.
def test_circuit_breaker_fail_fail_ok_fail_stays_closed_with_count_one(
    temp_ca_bundle: Path,
) -> None:
    mode = ["500"]

    def handler(_req: httpx.Request) -> httpx.Response:
        if mode[0] == "500":
            return httpx.Response(500, json={"error": "err"})
        return httpx.Response(200, json={"ok": True})

    async def scenario() -> None:
        cb = CircuitBreaker(failure_threshold=3, recovery_timeout=15.0)
        async with ServiceClient(
            "https://game-core:5005",
            circuit_breaker=cb,
            transport=httpx.MockTransport(handler),
        ) as client:
            for _ in range(2):
                with pytest.raises(HTTPException):
                    await client.get("/step")
            assert cb.failure_count == 2 and cb.state == "CLOSED"

            mode[0] = "ok"
            assert (await client.get("/step")).status_code == 200
            assert cb.failure_count == 0 and cb.state == "CLOSED"

            mode[0] = "500"
            with pytest.raises(HTTPException):
                await client.get("/step")
            assert cb.failure_count == 1 and cb.state == "CLOSED"

    asyncio.run(scenario())


# Verifica la traduzione degli errori upstream in 504 (timeout) e 502 (HTTP 500 o errore di rete).
@pytest.mark.parametrize(
    ("failure_mode", "expected_status", "expected_error"),
    [
        ("timeout", 504, "upstream_timeout"),
        ("500", 502, "bad_gateway"),
        ("connect", 502, "bad_gateway"),
    ],
    ids=["timeout-504", "http500-502", "connect-error-502"],
)
def test_service_client_translates_upstream_failures(
    temp_ca_bundle: Path,
    failure_mode: str,
    expected_status: int,
    expected_error: str,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if failure_mode == "timeout":
            raise httpx.ReadTimeout("slow", request=request)
        if failure_mode == "500":
            return httpx.Response(500)
        raise httpx.ConnectError("down", request=request)

    async def scenario() -> None:
        async with ServiceClient(
            "https://game-core:5005",
            service_name="game-core",
            transport=httpx.MockTransport(handler),
        ) as client:
            with pytest.raises(HTTPException) as exc_info:
                await client.get("/probe")
            assert exc_info.value.status_code == expected_status
            assert exc_info.value.detail["error"] == expected_error

    asyncio.run(scenario())


# Verifica che una risposta 2xx o 4xx durante la prova HALF_OPEN richiuda il circuito a CLOSED.
@pytest.mark.parametrize("probe_status", [200, 404], ids=["2xx-closes", "4xx-closes"])
def test_circuit_breaker_half_open_success_or_4xx_closes_circuit(
    temp_ca_bundle: Path, probe_status: int
) -> None:
    now = [100.0]
    mode = ["500"]

    def handler(_req: httpx.Request) -> httpx.Response:
        if mode[0] == "500":
            return httpx.Response(500)
        return httpx.Response(probe_status, json={"status": probe_status})

    async def scenario() -> None:
        cb = CircuitBreaker(failure_threshold=2, recovery_timeout=15.0, clock=lambda: now[0])
        async with ServiceClient(
            "https://game-core:5005",
            circuit_breaker=cb,
            transport=httpx.MockTransport(handler),
        ) as client:
            for _ in range(2):
                with pytest.raises(HTTPException):
                    await client.get("/x")
            assert cb.state == "OPEN"

            now[0] += 16.0
            mode[0] = "probe"
            res = await client.get("/x")
            assert res.status_code == probe_status
            assert cb.state == "CLOSED" and cb.failure_count == 0

    asyncio.run(scenario())


# Verifica che il fallimento della prova HALF_OPEN riapra subito il circuito bloccando le chiamate successive con 503.
def test_circuit_breaker_half_open_failure_reopens_circuit(temp_ca_bundle: Path) -> None:
    now = [100.0]

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    async def scenario() -> None:
        cb = CircuitBreaker(failure_threshold=1, recovery_timeout=15.0, clock=lambda: now[0])
        async with ServiceClient(
            "https://game-core:5005",
            circuit_breaker=cb,
            transport=httpx.MockTransport(handler),
        ) as client:
            with pytest.raises(HTTPException):
                await client.get("/x")
            assert cb.state == "OPEN"

            now[0] += 16.0
            with pytest.raises(HTTPException) as exc_probe:
                await client.get("/x")
            assert exc_probe.value.status_code == 502
            assert cb.state == "OPEN"

            with pytest.raises(HTTPException) as exc_open:
                await client.get("/x")
            assert exc_open.value.status_code == 503

    asyncio.run(scenario())


# Verifica che in HALF_OPEN passi una sola richiesta di prova concorrente mentre le altre 5 ricevono subito 503.
def test_circuit_breaker_half_open_allows_only_single_concurrent_probe(
    temp_ca_bundle: Path,
) -> None:
    now = [100.0]
    probe_started = asyncio.Event()
    release_probe = asyncio.Event()
    transport_calls = [0]

    async def async_handler(_req: httpx.Request) -> httpx.Response:
        transport_calls[0] += 1
        probe_started.set()
        await release_probe.wait()
        return httpx.Response(200, json={"probe": "ok"})

    async def scenario() -> None:
        cb = CircuitBreaker(failure_threshold=1, recovery_timeout=10.0, clock=lambda: now[0])
        cb.record_failure()
        now[0] += 11.0

        async with ServiceClient(
            "https://game-core:5005",
            circuit_breaker=cb,
            transport=httpx.MockTransport(async_handler),
        ) as client:
            first_task = asyncio.create_task(client.get("/probe"))
            await probe_started.wait()
            assert cb.state == "HALF_OPEN"

            async def attempt() -> int:
                try:
                    await client.get("/concurrent")
                    return 200
                except HTTPException as exc:
                    return exc.status_code

            concurrent_statuses = await asyncio.gather(*(attempt() for _ in range(5)))
            assert concurrent_statuses == [503] * 5
            assert transport_calls[0] == 1

            release_probe.set()
            probe_resp = await first_task
            assert probe_resp.status_code == 200
            assert cb.state == "CLOSED"

    asyncio.run(scenario())


# Verifica tutti i metodi HTTP (GET/POST/PUT/PATCH/DELETE), il timeout predefinito di 3s e l'override per richiesta.
def test_service_client_applies_default_and_per_request_timeouts_and_methods(
    temp_ca_bundle: Path,
) -> None:
    recorded: list[tuple[str, dict[str, float]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded.append((request.method, dict(request.extensions["timeout"])))
        return httpx.Response(200, json={"method": request.method})

    async def scenario() -> None:
        async with ServiceClient(
            "https://game-core:5005",
            transport=httpx.MockTransport(handler),
        ) as client:
            assert (await client.get("/r")).status_code == 200
            assert (await client.post("/r", timeout=1.25)).status_code == 200
            assert (await client.put("/r")).status_code == 200
            assert (await client.patch("/r")).status_code == 200
            assert (await client.delete("/r")).status_code == 200

    asyncio.run(scenario())

    assert [method for method, _ in recorded] == ["GET", "POST", "PUT", "PATCH", "DELETE"]
    assert recorded[0][1] == {
        "connect": DEFAULT_TIMEOUT,
        "read": DEFAULT_TIMEOUT,
        "write": DEFAULT_TIMEOUT,
        "pool": DEFAULT_TIMEOUT,
    }
    assert recorded[1][1] == {
        "connect": 1.25,
        "read": 1.25,
        "write": 1.25,
        "pool": 1.25,
    }
