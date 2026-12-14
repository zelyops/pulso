"""Performs one HTTP check and diagnoses why it failed. Knows nothing about the database."""
import socket
import ssl
import time
from dataclasses import dataclass

import httpx

TIMEOUT_SECONDS = 10

# Error labels saved in checks.error and incidents.cause. diagnosis.py explains each one.
DNS_FAILED = "DNS lookup failed"
CONNECTION_REFUSED = "Connection refused"
TLS_EXPIRED = "TLS certificate expired"
TLS_INVALID = "TLS certificate invalid"
CONNECT_TIMEOUT = f"Connection timeout after {TIMEOUT_SECONDS} s"
READ_TIMEOUT = f"Timeout after {TIMEOUT_SECONDS} s"
CONNECTION_FAILED = "Connection failed"


@dataclass
class CheckResult:
    ok: bool
    status_code: int | None
    latency_ms: int | None
    error: str | None


def exception_chain(exc: BaseException):
    """httpx wraps the real error (DNS, TLS, refused) several levels deep."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def classify_error(exc: httpx.HTTPError) -> str:
    if isinstance(exc, httpx.ConnectTimeout):
        return CONNECT_TIMEOUT
    if isinstance(exc, httpx.TimeoutException):
        return READ_TIMEOUT
    for err in exception_chain(exc):
        if isinstance(err, socket.gaierror):
            return DNS_FAILED
        if isinstance(err, ssl.SSLCertVerificationError):
            return TLS_EXPIRED if "expired" in str(err).lower() else TLS_INVALID
        if isinstance(err, ssl.SSLError):
            return TLS_INVALID
        if isinstance(err, ConnectionRefusedError):
            return CONNECTION_REFUSED
    if isinstance(exc, httpx.ConnectError):
        return CONNECTION_FAILED
    return type(exc).__name__  # anything unexpected keeps its exception name


async def check_url(client: httpx.AsyncClient, url: str) -> CheckResult:
    start = time.perf_counter()
    try:
        response = await client.get(url, timeout=TIMEOUT_SECONDS, follow_redirects=True)
    except httpx.HTTPError as exc:
        return CheckResult(ok=False, status_code=None, latency_ms=None, error=classify_error(exc))

    latency_ms = int((time.perf_counter() - start) * 1000)
    ok = response.status_code < 400  # 2xx and 3xx = up; 4xx and 5xx = down
    error = None if ok else f"HTTP {response.status_code}"
    return CheckResult(ok=ok, status_code=response.status_code, latency_ms=latency_ms, error=error)
