"""AI incident summaries (Pro plan).

Privacy rule: the model only receives incident data (monitor name, times, error types,
status codes, latencies). Never URLs, emails, keys or any other secret.
"""
import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import httpx

from core.config import settings
from worker.diagnosis import hint_for

log = logging.getLogger("pulso.summary")

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
TIMEOUT_SECONDS = 20
MAX_SUMMARY_CHARS = 1000


@dataclass(frozen=True)
class IncidentFacts:
    """Everything the model is allowed to see about an incident."""
    monitor_name: str
    started_at: datetime
    resolved_at: datetime
    cause: str | None
    failed_errors: list[str]  # error of each failed check during the incident
    latency_before_ms: int | None  # last successful latency before the incident
    latency_after_ms: int | None  # first successful latency after recovery

    @property
    def duration_seconds(self) -> int:
        return int((self.resolved_at - self.started_at).total_seconds())


def build_prompt(facts: IncidentFacts) -> str:
    errors = Counter(facts.failed_errors)
    error_lines = "\n".join(f"- {err}: {n} check(s)" for err, n in errors.most_common()) or "- none recorded"
    return (
        "You write short incident reports for an uptime monitoring service.\n"
        "Using ONLY the data below, write 2-4 plain sentences: what happened, how long it lasted, "
        "and the most likely cause. Say 'probably' when unsure. Do not invent facts, do not give "
        "commands, do not use Markdown.\n\n"
        f"Monitor name: {facts.monitor_name}\n"
        f"Started (UTC): {facts.started_at:%Y-%m-%d %H:%M}\n"
        f"Resolved (UTC): {facts.resolved_at:%Y-%m-%d %H:%M}\n"
        f"Duration: {facts.duration_seconds} seconds\n"
        f"First error: {facts.cause or 'unknown'}\n"
        f"Rule-based diagnosis: {hint_for(facts.cause) or 'none'}\n"
        f"Failed checks by error:\n{error_lines}\n"
        f"Latency before the incident: {facts.latency_before_ms or 'unknown'} ms\n"
        f"Latency after recovery: {facts.latency_after_ms or 'unknown'} ms\n"
    )


class SummaryProvider(Protocol):
    async def summarize(self, prompt: str) -> str: ...


class GeminiProvider:
    def __init__(self, client: httpx.AsyncClient, api_key: str, model: str) -> None:
        self.client, self.api_key, self.model = client, api_key, model

    async def summarize(self, prompt: str) -> str:
        response = await self.client.post(
            GEMINI_URL.format(model=self.model),
            # Key in a header, not in the URL, so it never appears in logs
            headers={"x-goog-api-key": self.api_key},
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        parts = response.json()["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts)


class FakeProvider:
    """Used in tests: no network, no API key, records the prompts it received."""

    def __init__(self, reply: str = "The site was down for a few minutes, probably due to a server error.") -> None:
        self.reply = reply
        self.prompts: list[str] = []

    async def summarize(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.reply


def provider_from_settings(client: httpx.AsyncClient) -> SummaryProvider | None:
    if not settings.gemini_api_key:
        return None
    return GeminiProvider(client, settings.gemini_api_key, settings.gemini_model)


def clean_summary(text: str) -> str | None:
    text = " ".join(text.split())  # collapse newlines and extra spaces
    return text[:MAX_SUMMARY_CHARS] or None


async def summarize_incident(provider: SummaryProvider, facts: IncidentFacts) -> str | None:
    """Returns the summary, or None if the provider fails. Never raises: a summary is optional."""
    try:
        return clean_summary(await provider.summarize(build_prompt(facts)))
    except (httpx.HTTPError, KeyError, IndexError, ValueError):
        log.exception("AI summary failed", extra={"event": "ai_summary_failed", "monitor": facts.monitor_name})
        return None
