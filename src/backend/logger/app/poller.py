"""Background Hypertext Transfer Protocol Secure (HTTPS) log collector that pulls events from other microservices in a Directed Acyclic Graph (DAG) pull architecture."""

from __future__ import annotations

import asyncio
import logging
import ssl
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from .config import Settings
from .repository import LogRepositoryProtocol
from .sanitizer import MASKED_VALUE, normalize_raw_event, sanitize_string_value
from .schemas import LogEvent, ServiceName
from .security import INTERNAL_HEADER_NAME

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ServicePollOutcome:
    """Result of polling one target service in a single cycle."""

    service: ServiceName
    ok: bool
    ingested: int = 0
    next_cursor: int | None = None
    error: str | None = None


@dataclass(frozen=True)
class PollCycleResult:
    """Combined result across all target services in one poll cycle."""

    polled_services: int
    ingested: int
    outcomes: dict[ServiceName, ServicePollOutcome]


class LogPoller:
    """Runs periodic background polls and manual polls via POST /logs/poll-now."""

    def __init__(
        self,
        settings: Settings,
        repo: LogRepositoryProtocol,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Store configuration, repository, and synchronization state for polling."""
        self._settings = settings
        self._repo = repo
        self._client = http_client
        # Only close the Hypertext Transfer Protocol (HTTP) client on shutdown if created internally.
        self._owns_client = http_client is None
        # Serialize manual and scheduled poll cycles.
        self._lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def _get_client(self) -> httpx.AsyncClient:
        """Create the shared Hypertext Transfer Protocol Secure (HTTPS) client on first use, verifying Transport Layer Security (TLS) certificates against the Certificate Authority (CA) file at CA_CERT_PATH."""
        if self._client is None:
            ssl_ctx = ssl.create_default_context(
                cafile=str(self._settings.ca_cert_path)
            )
            self._client = httpx.AsyncClient(
                verify=ssl_ctx,
                timeout=self._settings.poll_timeout_seconds,
            )
            self._owns_client = True
        return self._client

    def _format_safe_error(self, exc: Exception) -> str:
        """Format an error string and scrub any token or database Uniform Resource Identifier (URI) before saving it."""
        raw_message = f"{type(exc).__name__}: {exc}"
        redacted = sanitize_string_value(raw_message)
        # Scrub exact secret values in case they appear in the error text.
        for secret_val in (
            self._settings.internal_service_token,
            self._settings.mongo_uri,
        ):
            if secret_val:
                redacted = redacted.replace(secret_val, MASKED_VALUE)
        return redacted[:500]

    async def _poll_target(
        self, service: ServiceName, base_url: str
    ) -> ServicePollOutcome:
        """Pull new logs from one service and save them without affecting other targets on failure."""
        attempted_at = datetime.now(UTC)
        try:
            last_cursor = await self._repo.get_cursor(service)
            client = self._get_client()

            response = await client.get(
                f"{base_url}/internal/logs",
                params={
                    "since_id": last_cursor,
                    "limit": self._settings.poll_batch_limit,
                },
                headers={INTERNAL_HEADER_NAME: self._settings.internal_service_token},
            )
            match response.status_code:
                case 200:
                    payload = response.json()
                case status_code:
                    raise RuntimeError(
                        f"Unexpected HTTP status {status_code} from {service}."
                    )

            match payload:
                case {"next_cursor": int(next_cursor), "events": list(raw_events)} if (
                    not isinstance(next_cursor, bool) and next_cursor >= 0
                ):
                    pass
                case _:
                    raise ValueError(f"Malformed poll payload from {service}.")

            # Skip malformed events rather than dropping the whole batch.
            ingested_at = datetime.now(UTC)
            normalized_events: list[LogEvent] = []
            for raw_event in raw_events:
                normalized = normalize_raw_event(
                    service, raw_event, ingested_at=ingested_at
                )
                if normalized is not None:
                    normalized_events.append(normalized)

            # Persist events before advancing the cursor.
            ingested_count = await self._repo.insert_events_idempotent(
                normalized_events
            )
            effective_cursor = max(last_cursor, next_cursor)
            await self._repo.update_cursor(service, effective_cursor, ingested_at)
            return ServicePollOutcome(
                service=service,
                ok=True,
                ingested=ingested_count,
                next_cursor=effective_cursor,
                error=None,
            )
        except (httpx.RequestError, ValueError, Exception) as exc:
            # Isolate failures per target so other services still get polled.
            safe_err = self._format_safe_error(exc)
            logger.warning("Log poll failed for %s: %s", service, safe_err)
            try:
                await self._repo.record_poll_error(service, safe_err, attempted_at)
            except Exception:
                logger.warning("Failed to record poll error state for %s.", service)
            return ServicePollOutcome(
                service=service,
                ok=False,
                ingested=0,
                next_cursor=None,
                error=safe_err,
            )

    async def poll_once(self) -> PollCycleResult:
        """Poll all configured target services in parallel and return totals."""
        async with self._lock:
            targets = list(self._settings.poll_targets.items())
            if not targets:
                return PollCycleResult(polled_services=0, ingested=0, outcomes={})

            # Poll targets concurrently so one slow host does not block the rest.
            results = await asyncio.gather(
                *(self._poll_target(service, base_url) for service, base_url in targets)
            )
            outcomes = {outcome.service: outcome for outcome in results}
            total_ingested = sum(outcome.ingested for outcome in results)
            return PollCycleResult(
                polled_services=len(results),
                ingested=total_ingested,
                outcomes=outcomes,
            )

    async def _run_loop(self) -> None:
        """Wait between poll cycles using _stop_event so shutdown wakes up immediately."""
        while not self._stop_event.is_set():
            await self.poll_once()
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self._settings.poll_interval_seconds,
                )
            except TimeoutError:
                continue

    def start(self) -> None:
        """Start the background poll loop if it is not already running."""
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(), name="logger-poller-loop")

    async def stop(self) -> None:
        """Stop the background loop cleanly and close the Hypertext Transfer Protocol (HTTP) client if created internally."""
        self._stop_event.set()
        if self._task is not None:
            with suppress(asyncio.CancelledError):
                try:
                    await asyncio.wait_for(
                        self._task,
                        timeout=self._settings.poll_timeout_seconds + 1.0,
                    )
                except TimeoutError:
                    self._task.cancel()
                    await self._task
            self._task = None
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
