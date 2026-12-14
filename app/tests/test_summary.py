"""Tests for AI incident summaries. No real API calls: fake provider and fake transport."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx

from core.plans import Plan, limits_for
from worker.summary import FakeProvider, GeminiProvider, IncidentFacts, build_prompt, summarize_incident

START = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
FACTS = IncidentFacts(
    monitor_name="Shop",
    started_at=START,
    resolved_at=START + timedelta(minutes=12),
    cause="HTTP 502",
    failed_errors=["HTTP 502", "HTTP 502", "Timeout after 10 s"],
    latency_before_ms=180,
    latency_after_ms=950,
)


def test_only_pro_gets_ai_summaries():
    assert not limits_for(Plan.FREE).ai_incident_summary
    assert limits_for(Plan.PRO).ai_incident_summary


def test_prompt_contains_incident_data():
    prompt = build_prompt(FACTS)
    assert "Shop" in prompt and "720 seconds" in prompt
    assert "HTTP 502: 2 check(s)" in prompt and "180 ms" in prompt


def test_prompt_has_no_private_fields():
    # IncidentFacts has no URL or email field, so they cannot leak into the prompt
    assert {"url", "email"}.isdisjoint(IncidentFacts.__dataclass_fields__)
    assert "http" not in build_prompt(FACTS).lower().replace("http 502", "")


def test_fake_provider_summary_is_cleaned():
    provider = FakeProvider(reply="  Line one.\n\nLine two.  ")
    summary = asyncio.run(summarize_incident(provider, FACTS))
    assert summary == "Line one. Line two."
    assert len(provider.prompts) == 1


def run_gemini(handler) -> str | None:
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await summarize_incident(GeminiProvider(client, "secret-key", "test-model"), FACTS)
    return asyncio.run(go())


def test_gemini_sends_key_in_header_and_parses_reply():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["key"] = str(request.url), request.headers["x-goog-api-key"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "Down 12 min."}]}}]})

    assert run_gemini(handler) == "Down 12 min."
    assert seen["key"] == "secret-key" and "secret-key" not in seen["url"]
    assert "test-model" in seen["url"]
    assert "Shop" in seen["body"]["contents"][0]["parts"][0]["text"]


def test_gemini_error_returns_none_instead_of_crashing():
    assert run_gemini(lambda request: httpx.Response(429)) is None
    assert run_gemini(lambda request: httpx.Response(200, json={"candidates": []})) is None
