"""Background HTTPS log collector that pulls events from other microservices."""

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
        self._settings = settings
        self._repo = repo
        self._client = http_client
        # Only close the HTTP client on shutdown if LogPoller created it itself.
        self._owns_client = http_client is None
        # Keep manual poll-now requests and background ticks from running at the same time.
        self._lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def _get_client(self) -> httpx.AsyncClient:
        """Create the shared HTTPS client on first use, verifying certs against CA_CERT_PATH."""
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
        """Format an error string and scrub any token or DB URI before saving it."""
        raw_message = f"{type(exc).__name__}: {exc}"
        redacted = sanitize_string_value(raw_message)
        # Replace exact secret strings in case an exception message includes headers or URIs.
        for secret_val in (
            self._settings.internal_service_token,
            self._settings.mongo_uri,
        ):
            if secret_val:
                redacted = redacted.replace(secret_val, MASKED_VALUE)
        # Keep the stored error message short so health responses stay compact.
        return redacted[:500]

    async def _poll_target(
        self, service: ServiceName, base_url: str
    ) -> ServicePollOutcome:
        """Pull new logs from one service and save them without affecting other targets on failure."""
        attempted_at = datetime.now(UTC)
        try:
            # 1. Read where we left off for this service (defaults to 0 on first run).
            last_cursor = await self._repo.get_cursor(service)
            client = self._get_client()

            # 2. Request only events newer than last_cursor over verified HTTPS.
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

            # 3. Check the response shape and reject booleans for next_cursor.
            match payload:
                case {"next_cursor": int(next_cursor), "events": list(raw_events)} if (
                    not isinstance(next_cursor, bool) and next_cursor >= 0
                ):
                    pass
                case _:
                    raise ValueError(f"Malformed poll payload from {service}.")

            # 4. Validate and clean each event; skip bad items instead of dropping the whole batch.
            ingested_at = datetime.now(UTC)
            normalized_events: list[LogEvent] = []
            for raw_event in raw_events:
                normalized = normalize_raw_event(
                    service, raw_event, ingested_at=ingested_at
                )
                if normalized is not None:
                    normalized_events.append(normalized)

            # 5. Save events to MongoDB first, and only move the cursor forward if saving succeeds.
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
            # Record the error on this service alone so healthy services keep working.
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
        # Hold the lock so overlapping manual and scheduled polls cannot duplicate cursor work.
        async with self._lock:
            targets = list(self._settings.poll_targets.items())
            if not targets:
                return PollCycleResult(polled_services=0, ingested=0, outcomes={})

            # Poll all target services at the same time so one slow host does not delay the rest.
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
                # Wait up to poll_interval_seconds, or exit early if stop() sets _stop_event.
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
        """Stop the background loop cleanly and close the HTTP client if we created it."""
        self._stop_event.set()
        if self._task is not None:
            with suppress(asyncio.CancelledError):
                try:
                    # Wait briefly for any in-flight poll cycle to finish before cancelling.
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
