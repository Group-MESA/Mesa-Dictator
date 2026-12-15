"""MongoDB (Not Only Structured Query Language / NoSQL) repository for log events and poll cursors."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import ASCENDING, DESCENDING, UpdateOne

from .schemas import LogEvent, ServiceName, ServicePollStatus


class LogRepositoryProtocol(Protocol):
    """Methods shared by MongoLogRepository and the in-memory test repository."""

    async def ensure_indexes(self) -> None:
        """Create required database indexes for deduplication and log queries."""

    async def ping(self) -> bool:
        """Check whether the underlying database connection is reachable."""

    async def get_cursor(self, service: ServiceName) -> int:
        """Return the last persisted event cursor for a target service."""

    async def update_cursor(
        self,
        service: ServiceName,
        next_cursor: int,
        success_at: datetime,
    ) -> None:
        """Advance the persisted cursor for a target service after a successful poll."""

    async def record_poll_error(
        self,
        service: ServiceName,
        error_msg: str,
        attempted_at: datetime,
    ) -> None:
        """Persist the latest polling error for a target service without moving its cursor."""

    async def get_all_cursor_states(self) -> dict[str, ServicePollStatus]:
        """Return persisted cursor and poll status records for all tracked services."""

    async def insert_events_idempotent(self, events: list[LogEvent]) -> int:
        """Insert normalized log events while skipping duplicates already stored."""

    async def query_logs(
        self,
        *,
        user_id: str | None,
        service: ServiceName | None,
        event_type: str | None,
        limit: int,
    ) -> list[LogEvent]:
        """Query stored log events filtered by optional user identifier, service, and event type."""

    async def close(self) -> None:
        """Close underlying database connections and release resources."""


class MongoLogRepository:
    """Asynchronous MongoDB repository managing the 'events' and 'poll_cursors' collections."""

    def __init__(self, mongo_uri: str, mongo_db: str) -> None:
        """Create the asynchronous Motor client from the Uniform Resource Identifier (URI) and bind the events and poll_cursors collections."""
        # Short timeout so /health fails fast when MongoDB is unreachable.
        self._client: AsyncIOMotorClient = AsyncIOMotorClient(
            mongo_uri,
            serverSelectionTimeoutMS=2000,
            tz_aware=True,
        )
        self._db = self._client[mongo_db]
        self._events = self._db["events"]
        self._cursors = self._db["poll_cursors"]
        self._indexes_ensured = False

    async def ensure_indexes(self) -> None:
        """Create the unique (service, event_id) index and query indexes on events."""
        # Unique index prevents duplicate events across retries.
        await self._events.create_index(
            [("service", ASCENDING), ("event_id", ASCENDING)],
            unique=True,
            name="uq_service_event_id",
        )
        await self._events.create_index([("user_id", ASCENDING)], name="idx_user_id")
        await self._events.create_index(
            [("timestamp", DESCENDING)], name="idx_timestamp_desc"
        )
        await self._events.create_index(
            [("event_type", ASCENDING)], name="idx_event_type"
        )
        await self._events.create_index(
            [("user_id", ASCENDING), ("timestamp", DESCENDING)],
            name="idx_user_timestamp",
        )
        self._indexes_ensured = True

    async def ping(self) -> bool:
        """Return True if MongoDB responds to ping, False otherwise."""
        try:
            await self._client.admin.command("ping")
            return True
        except Exception:
            return False

    async def get_cursor(self, service: ServiceName) -> int:
        """Return the last saved cursor for a service, or 0 if never polled."""
        doc = await self._cursors.find_one({"_id": service}, {"last_cursor": 1})
        match doc:
            case {"last_cursor": int(cursor)} if (
                not isinstance(cursor, bool) and cursor >= 0
            ):
                return cursor
            case _:
                return 0

    async def update_cursor(
        self,
        service: ServiceName,
        next_cursor: int,
        success_at: datetime,
    ) -> None:
        """Move the service cursor forward (never backward) and clear any previous error."""
        # $max keeps the cursor monotonic.
        await self._cursors.update_one(
            {"_id": service},
            {
                "$max": {"last_cursor": next_cursor},
                "$set": {
                    "service": service,
                    "last_success_at": success_at,
                    "last_attempt_at": success_at,
                    "last_error": None,
                },
            },
            upsert=True,
        )

    async def record_poll_error(
        self,
        service: ServiceName,
        error_msg: str,
        attempted_at: datetime,
    ) -> None:
        """Save the latest poll error without moving the cursor so events can be retried."""
        # Keep the existing cursor untouched so failed batches can be retried.
        await self._cursors.update_one(
            {"_id": service},
            {
                "$set": {
                    "service": service,
                    "last_attempt_at": attempted_at,
                    "last_error": error_msg,
                },
                "$setOnInsert": {
                    "last_cursor": 0,
                    "last_success_at": None,
                },
            },
            upsert=True,
        )

    async def get_all_cursor_states(self) -> dict[str, ServicePollStatus]:
        """Load the saved cursor and last poll status for every service."""
        states: dict[str, ServicePollStatus] = {}
        cursor = self._cursors.find({})
        async for doc in cursor:
            match doc:
                case {"_id": str(svc), **rest}:
                    raw_cursor = rest.get("last_cursor", 0)
                    last_cursor = (
                        raw_cursor
                        if isinstance(raw_cursor, int)
                        and not isinstance(raw_cursor, bool)
                        and raw_cursor >= 0
                        else 0
                    )
                    states[svc] = ServicePollStatus(
                        last_cursor=last_cursor,
                        last_success_at=rest.get("last_success_at"),
                        last_attempt_at=rest.get("last_attempt_at"),
                        last_error=rest.get("last_error"),
                    )
                case _:
                    continue
        return states

    async def insert_events_idempotent(self, events: list[LogEvent]) -> int:
        """Insert new events and ignore duplicates keyed by (service, event_id)."""
        if not events:
            return 0
        # Ensure indexes exist if startup deferred them.
        if not self._indexes_ensured:
            await self.ensure_indexes()

        # Deduplicate within the batch before bulk_write.
        unique_events: dict[tuple[ServiceName, int], LogEvent] = {}
        for event in events:
            key = (event.service, event.event_id)
            if key not in unique_events:
                unique_events[key] = event

        # $setOnInsert skips existing events so upserted_count counts only new ones.
        operations = [
            UpdateOne(
                {"service": event.service, "event_id": event.event_id},
                {"$setOnInsert": event.model_dump(mode="python")},
                upsert=True,
            )
            for event in unique_events.values()
        ]
        result = await self._events.bulk_write(operations, ordered=False)
        return int(result.upserted_count)

    async def query_logs(
        self,
        *,
        user_id: str | None,
        service: ServiceName | None,
        event_type: str | None,
        limit: int,
    ) -> list[LogEvent]:
        """Fetch matching logs sorted newest-first using exact string filters."""
        # Cast to string to prevent Not Only Structured Query Language (NoSQL) operator injection.
        query_filter: dict[str, Any] = {}
        if user_id is not None:
            query_filter["user_id"] = str(user_id)
        if service is not None:
            query_filter["service"] = str(service)
        if event_type is not None:
            query_filter["event_type"] = str(event_type)

        cursor = (
            self._events.find(query_filter, {"_id": 0})
            .sort([("timestamp", DESCENDING), ("event_id", DESCENDING)])
            .limit(limit)
        )
        results: list[LogEvent] = []
        async for doc in cursor:
            results.append(LogEvent.model_validate(doc))
        return results

    async def close(self) -> None:
        """Close the MongoDB client when the application shuts down."""
        self._client.close()
