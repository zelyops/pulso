"""Turns a check error into a plain explanation and a suggested next step. No AI: fixed rules."""
from worker import checker

HINTS: dict[str, str] = {
    checker.DNS_FAILED: "The domain name does not resolve. Check that the domain has not expired "
                        "and that its DNS records point to your server.",
    checker.CONNECTION_REFUSED: "The server is reachable but nothing is listening on that port. "
                                "The app or web server is probably stopped: restart it.",
    checker.TLS_EXPIRED: "The HTTPS certificate has expired. Renew it (for example with certbot) "
                         "or check your proxy or CDN settings.",
    checker.TLS_INVALID: "The HTTPS certificate is not valid for this domain. Check that the "
                         "certificate matches the domain and includes the full chain.",
    checker.CONNECT_TIMEOUT: "The server did not accept the connection in time. It may be down, "
                             "overloaded, or blocked by a firewall.",
    checker.READ_TIMEOUT: "The server accepted the connection but did not answer in time. "
                          "The app is probably overloaded or stuck on a slow query.",
    checker.CONNECTION_FAILED: "The connection could not be opened. Check that the server is "
                               "online and reachable from the internet.",
}

HTTP_HINTS: dict[int, str] = {
    500: "The app crashed while handling the request. Check the app logs for the error.",
    502: "The proxy or load balancer is up, but the app behind it is not responding. "
         "Restart the app and check its logs.",
    503: "The service is unavailable: overloaded, starting up, or in maintenance.",
    504: "The proxy timed out waiting for the app. The app is probably overloaded or stuck.",
    401: "The page requires a login. Monitor a public URL instead.",
    403: "The server refuses access. A firewall or bot protection may be blocking the checks.",
    404: "The page was not found. The URL may have changed or been removed.",
    429: "The server is rate limiting the checks. Increase the check interval.",
}


def hint_for(error: str | None) -> str | None:
    """Returns a suggested next step for an error label, or None if there is no specific advice."""
    if not error:
        return None
    if error in HINTS:
        return HINTS[error]
    if error.startswith("HTTP "):
        try:
            code = int(error.removeprefix("HTTP "))
        except ValueError:
            return None
        if code in HTTP_HINTS:
            return HTTP_HINTS[code]
        if code >= 500:
            return "The server returned an error. Check the app logs."
        if code >= 400:
            return "The server rejected the request. Check that the URL is correct and public."
    return None
