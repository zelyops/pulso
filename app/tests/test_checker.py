"""Tests for the HTTP checker, using a fake transport (no real network)."""
import asyncio
import socket
import ssl

import httpx

from worker import checker
from worker.checker import check_url


def run_check(handler) -> object:
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await check_url(client, "https://example.com")
    return asyncio.run(go())


def test_200_is_up():
    result = run_check(lambda request: httpx.Response(200))
    assert result.ok and result.status_code == 200 and result.error is None
    assert result.latency_ms is not None


def test_500_is_down():
    result = run_check(lambda request: httpx.Response(500))
    assert not result.ok and result.error == "HTTP 500"


def test_404_is_down():
    assert not run_check(lambda request: httpx.Response(404)).ok


def test_unknown_connection_error_is_down():
    def fail(request):
        raise httpx.ConnectError("something odd")
    result = run_check(fail)
    assert not result.ok and result.status_code is None and result.error == checker.CONNECTION_FAILED


def raise_wrapped(cause: Exception):
    """Raises a ConnectError caused by `cause`, the way httpx wraps real network errors."""
    def handler(request):
        raise httpx.ConnectError("All connection attempts failed") from cause
    return handler


def test_dns_failure_is_diagnosed():
    error = socket.gaierror(-2, "Name or service not known")
    assert run_check(raise_wrapped(error)).error == checker.DNS_FAILED


def test_connection_refused_is_diagnosed():
    error = ConnectionRefusedError(111, "Connect call failed")
    assert run_check(raise_wrapped(error)).error == checker.CONNECTION_REFUSED


def test_expired_certificate_is_diagnosed():
    error = ssl.SSLCertVerificationError(1, "certificate verify failed: certificate has expired")
    assert run_check(raise_wrapped(error)).error == checker.TLS_EXPIRED


def test_invalid_certificate_is_diagnosed():
    error = ssl.SSLCertVerificationError(1, "certificate verify failed: Hostname mismatch")
    assert run_check(raise_wrapped(error)).error == checker.TLS_INVALID


def test_connect_timeout_is_diagnosed():
    def slow(request):
        raise httpx.ConnectTimeout("no answer")
    assert run_check(slow).error == checker.CONNECT_TIMEOUT


def test_timeout_is_down():
    def slow(request):
        raise httpx.ReadTimeout("too slow")
    result = run_check(slow)
    assert not result.ok and result.error.startswith("Timeout")
