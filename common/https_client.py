"""Resilient HTTPS client for backend-to-backend calls with TLS verification and Circuit Breaker."""

from __future__ import annotations

import asyncio
import os
import ssl
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from fastapi import HTTPException, status

DEFAULT_TIMEOUT = 3.0
DEFAULT_FAILURE_THRESHOLD = 3
DEFAULT_RECOVERY_TIMEOUT = 15.0

_DOCKER_CA_PATHS = (
    Path("/run/secrets/ca"),
    Path("/run/secrets/ca-bundle.pem"),
)
_LOCAL_CA_PATH = Path(__file__).resolve().parent.parent / "secrets" / "ca-bundle.pem"


def resolve_ca_bundle(ca_path: str | Path | None = None) -> str:
    """Resolve the shared CA bundle path for verifying internal HTTPS certificates."""
    if ca_path is not None:
        return str(Path(ca_path))
    env_path = os.environ.get("CA_BUNDLE_PATH")
    if env_path:
        return str(Path(env_path))
    for candidate in _DOCKER_CA_PATHS:
        if candidate.is_file():
            return str(candidate)
    return str(_LOCAL_CA_PATH)


def create_ssl_context(ca_path: str | Path | None = None) -> ssl.SSLContext:
    """Create an SSLContext pinned to the resolved CA bundle, raising HTTP 500 on error."""
    resolved = resolve_ca_bundle(ca_path)
    try:
        return ssl.create_default_context(cafile=resolved)
    except (FileNotFoundError, OSError, ssl.SSLError) as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "error": "tls_configuration_error",
                "message": f"Unable to load CA bundle at '{resolved}': {exc}",
            },
        ) from exc


class CircuitBreaker:
    """In-memory three-state (CLOSED / OPEN / HALF_OPEN) circuit breaker."""

    def __init__(
        self,
        *,
        failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
        recovery_timeout: float = DEFAULT_RECOVERY_TIMEOUT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be at least 1")
        if recovery_timeout < 0:
            raise ValueError("recovery_timeout must be non-negative")
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self._clock = clock
        self._state = "CLOSED"
        self._failure_count = 0
        self._opened_at: float | None = None
        self._probe_in_flight = False

    @property
    def state(self) -> str:
        """Return current circuit breaker state."""
        return self._state

    @property
    def failure_count(self) -> int:
        """Return current consecutive failure count."""
        return self._failure_count

    def before_call(self) -> None:
        """Verify whether an upstream request is allowed, gating HALF_OPEN to a single probe."""
        if self._state == "CLOSED":
            return
        if self._state == "HALF_OPEN":
            if self._probe_in_flight:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail={
                        "error": "service_unavailable",
                        "message": "Upstream service temporarily unavailable (circuit half-open probe in progress)",
                    },
                )
            self._probe_in_flight = True
            return

        elapsed = self._clock() - (self._opened_at or 0.0)
        if elapsed < self.recovery_timeout:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={
                    "error": "service_unavailable",
                    "message": "Upstream service temporarily unavailable (circuit open)",
                },
            )
        self._state = "HALF_OPEN"
        self._probe_in_flight = True

    def release_probe(self) -> None:
        """Release an active HALF_OPEN probe lock without counting an upstream failure."""
        if self._state == "HALF_OPEN":
            self._probe_in_flight = False

    def record_success(self) -> None:
        """Reset failure counters and close the circuit after a successful response."""
        self._failure_count = 0
        self._state = "CLOSED"
        self._opened_at = None
        self._probe_in_flight = False

    def record_failure(self) -> None:
        """Increment failure count and open the circuit when threshold is reached or in HALF_OPEN."""
        self._probe_in_flight = False
        self._failure_count += 1
        if self._state == "HALF_OPEN" or self._failure_count >= self.failure_threshold:
            self._state = "OPEN"
            self._opened_at = self._clock()

    def reset(self) -> None:
        """Reset circuit breaker state back to CLOSED."""
        self.record_success()


class ServiceClient:
    """Async HTTPS client wrapping httpx.AsyncClient with TLS CA pinning, timeouts, and Circuit Breaker."""

    def __init__(
        self,
        base_url: str,
        *,
        service_name: str = "upstream",
        timeout: float = DEFAULT_TIMEOUT,
        ca_path: str | Path | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
        recovery_timeout: float = DEFAULT_RECOVERY_TIMEOUT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.service_name = service_name
        self.timeout_seconds = timeout
        self._timeout = httpx.Timeout(timeout)
        self.ca_bundle = resolve_ca_bundle(ca_path)
        self._transport = transport
        self.circuit_breaker = circuit_breaker or CircuitBreaker(
            failure_threshold=failure_threshold,
            recovery_timeout=recovery_timeout,
        )
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None

    def _get_client(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if (
            self._client is None
            or self._client.is_closed
            or self._client_loop is not loop
        ):
            ssl_context = create_ssl_context(self.ca_bundle)
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                verify=ssl_context,
                timeout=self._timeout,
                transport=self._transport,
            )
            self._client_loop = loop
        return self._client

    async def aclose(self) -> None:
        """Close the underlying httpx.AsyncClient if open."""
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None
        self._client_loop = None

    async def __aenter__(self) -> ServiceClient:
        self._get_client()
        return self

    async def __aexit__(self, *_args: object) -> None:
        await self.aclose()

    async def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Execute an HTTP request protected by Circuit Breaker, translating failures to 502/503/504."""
        self.circuit_breaker.before_call()
        try:
            client = self._get_client()
            req_timeout = kwargs.pop("timeout", self._timeout)
            if isinstance(req_timeout, (int, float)):
                req_timeout = httpx.Timeout(float(req_timeout))

            response = await client.request(method, path, timeout=req_timeout, **kwargs)
        except httpx.TimeoutException as exc:
            self.circuit_breaker.record_failure()
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail={
                    "error": "upstream_timeout",
                    "message": f"Upstream service '{self.service_name}' timed out",
                },
            ) from exc
        except httpx.HTTPError as exc:
            self.circuit_breaker.record_failure()
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail={
                    "error": "bad_gateway",
                    "message": f"Upstream service '{self.service_name}' communication error",
                },
            ) from exc
        except BaseException:
            self.circuit_breaker.release_probe()
            raise

        if response.status_code >= 500:
            self.circuit_breaker.record_failure()
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail={
                    "error": "bad_gateway",
                    "message": (
                        f"Upstream service '{self.service_name}' returned {response.status_code}"
                    ),
                },
            )

        self.circuit_breaker.record_success()
        return response

    async def get(self, path: str, **kwargs: Any) -> httpx.Response:
        """Send an async GET request through the protected ServiceClient."""
        return await self.request("GET", path, **kwargs)

    async def post(self, path: str, **kwargs: Any) -> httpx.Response:
        """Send an async POST request through the protected ServiceClient."""
        return await self.request("POST", path, **kwargs)

    async def put(self, path: str, **kwargs: Any) -> httpx.Response:
        """Send an async PUT request through the protected ServiceClient."""
        return await self.request("PUT", path, **kwargs)

    async def patch(self, path: str, **kwargs: Any) -> httpx.Response:
        """Send an async PATCH request through the protected ServiceClient."""
        return await self.request("PATCH", path, **kwargs)

    async def delete(self, path: str, **kwargs: Any) -> httpx.Response:
        """Send an async DELETE request through the protected ServiceClient."""
        return await self.request("DELETE", path, **kwargs)


__all__ = [
    "CircuitBreaker",
    "DEFAULT_FAILURE_THRESHOLD",
    "DEFAULT_RECOVERY_TIMEOUT",
    "DEFAULT_TIMEOUT",
    "ServiceClient",
    "create_ssl_context",
    "resolve_ca_bundle",
]
