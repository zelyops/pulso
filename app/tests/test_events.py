"""Tests for the Redis Streams plumbing: serialization, acknowledgement and retries."""
import asyncio
from datetime import datetime, timezone

import redis.asyncio as redis

from worker import events
from worker.events import CheckEvent

EVENT = CheckEvent(monitor_id=7, checked_at=datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc),
                   ok=False, status_code=None, latency_ms=None, error="DNS lookup failed")


def test_event_round_trip():
    assert CheckEvent.from_fields(EVENT.to_fields()) == EVENT
    ok = CheckEvent(1, EVENT.checked_at, True, 200, 180, None)
    assert CheckEvent.from_fields(ok.to_fields()) == ok


def run(redis_url, scenario):
    async def go():
        r = redis.from_url(redis_url, decode_responses=True)
        try:
            return await scenario(r)
        finally:
            await r.aclose()
    return asyncio.run(go())


def test_each_group_gets_every_event_and_acks_it(redis_url):
    async def scenario(r):
        await events.ensure_group(r, "a")
        await events.ensure_group(r, "a")  # creating it twice is fine
        await events.ensure_group(r, "b")
        await events.publish(r, EVENT)
        seen = {"a": [], "b": []}

        async def handler_for(group):
            async def handle(event_id, event):
                seen[group].append(event)
            return handle

        for group in ("a", "b"):
            assert await events.consume_once(r, group, "c1", await handler_for(group), block_ms=100) == 1
        pending = await r.xpending(events.STREAM, "a")
        return seen, pending["pending"]

    seen, pending = run(redis_url, scenario)
    assert seen == {"a": [EVENT], "b": [EVENT]}  # both groups see the event
    assert pending == 0  # and it was acknowledged


def test_failed_event_is_retried_by_another_consumer(redis_url, monkeypatch):
    monkeypatch.setattr(events, "CLAIM_IDLE_MS", 0)  # retry immediately instead of after 1 minute

    async def scenario(r):
        await events.ensure_group(r, "g")
        await events.publish(r, EVENT)

        async def crash(event_id, event):
            raise RuntimeError("database down")

        assert await events.consume_once(r, "g", "consumer-1", crash, block_ms=100) == 0
        still_pending = (await r.xpending(events.STREAM, "g"))["pending"]

        received = []

        async def ok(event_id, event):
            received.append(event)

        assert await events.consume_once(r, "g", "consumer-2", ok, block_ms=100) == 1
        return still_pending, received, (await r.xpending(events.STREAM, "g"))["pending"]

    still_pending, received, pending_after = run(redis_url, scenario)
    assert still_pending == 1  # not acknowledged after the crash
    assert received == [EVENT]  # claimed and processed by the other consumer
    assert pending_after == 0
