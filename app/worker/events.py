"""Check events on Redis Streams.

The checker publishes one event per HTTP check to the stream "pulso:checks". Each consumer
group reads the whole stream independently, and inside a group every event goes to one consumer:

    checker --XADD--> pulso:checks --+--> group "recorders"          (saves to PostgreSQL, alerts)
                                     +--> group "anomaly-detectors"  (latency anomalies)

An event is acknowledged (XACK) only after it was processed. If a consumer crashes first, the
event stays pending and another consumer claims it after CLAIM_IDLE_MS (XAUTOCLAIM): no event is lost.
"""
import logging
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

import redis.asyncio as redis

from core.config import settings

STREAM = "pulso:checks"
STREAM_MAX_LEN = 100_000  # Redis keeps about this many events, then trims the oldest
CLAIM_IDLE_MS = 60_000  # an event pending for 1 minute is assumed lost and retried
BATCH = 50
BLOCK_MS = 5_000

log = logging.getLogger("pulso.events")


@dataclass(frozen=True)
class CheckEvent:
    monitor_id: int
    checked_at: datetime
    ok: bool
    status_code: int | None
    latency_ms: int | None
    error: str | None

    def to_fields(self) -> dict[str, str]:
        """Redis stores strings only; empty string = None."""
        return {
            "monitor_id": str(self.monitor_id),
            "checked_at": self.checked_at.isoformat(),
            "ok": "1" if self.ok else "0",
            "status_code": "" if self.status_code is None else str(self.status_code),
            "latency_ms": "" if self.latency_ms is None else str(self.latency_ms),
            "error": self.error or "",
        }

    @classmethod
    def from_fields(cls, fields: dict[str, str]) -> "CheckEvent":
        def opt_int(key: str) -> int | None:
            return int(fields[key]) if fields.get(key) else None

        return cls(
            monitor_id=int(fields["monitor_id"]),
            checked_at=datetime.fromisoformat(fields["checked_at"]),
            ok=fields["ok"] == "1",
            status_code=opt_int("status_code"),
            latency_ms=opt_int("latency_ms"),
            error=fields.get("error") or None,
        )


def connect() -> redis.Redis:
    # The socket timeout must be longer than the XREADGROUP block time, or every idle wait errors out
    return redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=BLOCK_MS / 1000 + 10,
                          socket_connect_timeout=5, health_check_interval=30)


async def publish(r: redis.Redis, event: CheckEvent) -> str:
    """Appends the event to the stream and returns its id (e.g. "1765699200000-0")."""
    return await r.xadd(STREAM, event.to_fields(), maxlen=STREAM_MAX_LEN, approximate=True)


async def ensure_group(r: redis.Redis, group: str) -> None:
    try:
        # "0" = a new group starts with every event still in the stream
        await r.xgroup_create(STREAM, group, id="0", mkstream=True)
    except redis.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):  # the group already exists: fine
            raise


Handler = Callable[[str, CheckEvent], Awaitable[None]]


async def consume_once(r: redis.Redis, group: str, consumer: str, handler: Handler, block_ms: int = BLOCK_MS) -> int:
    """Processes one batch: first events abandoned by crashed consumers, then new ones.

    Returns how many events were acknowledged. If the handler raises, the event is NOT
    acknowledged, so it will be retried later.
    """
    _, claimed, _ = await r.xautoclaim(STREAM, group, consumer, min_idle_time=CLAIM_IDLE_MS, start_id="0-0", count=BATCH)
    messages = claimed
    if not messages:
        response = await r.xreadgroup(group, consumer, {STREAM: ">"}, count=BATCH, block=block_ms)
        messages = response[0][1] if response else []

    acked = 0
    for event_id, fields in messages:
        if fields is None:  # trimmed from the stream before it was processed
            await r.xack(STREAM, group, event_id)
            continue
        try:
            await handler(event_id, CheckEvent.from_fields(fields))
        except Exception:
            log.exception("Event processing failed, will retry",
                          extra={"event": "event_failed", "group": group, "event_id": event_id})
            continue
        await r.xack(STREAM, group, event_id)
        acked += 1
    return acked


def consumer_name() -> str:
    """Unique per container, so several replicas can share a group."""
    return socket.gethostname()
