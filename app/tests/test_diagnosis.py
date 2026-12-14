"""Tests for the rule-based diagnosis shown in emails, the API and the AI prompt."""
from worker import checker
from worker.alerts import Alert
from worker.diagnosis import hint_for


def test_every_checker_error_has_a_hint():
    labels = [checker.DNS_FAILED, checker.CONNECTION_REFUSED, checker.TLS_EXPIRED, checker.TLS_INVALID,
              checker.CONNECT_TIMEOUT, checker.READ_TIMEOUT, checker.CONNECTION_FAILED]
    assert all(hint_for(label) for label in labels)


def test_http_errors_get_specific_or_generic_hints():
    assert "behind it" in hint_for("HTTP 502")
    assert "logs" in hint_for("HTTP 599")  # unknown 5xx: generic server advice
    assert "URL" in hint_for("HTTP 410")  # unknown 4xx: generic client advice


def test_no_hint_for_unknown_or_empty_errors():
    assert hint_for(None) is None
    assert hint_for("SomethingNew") is None
    assert hint_for("HTTP abc") is None


def test_down_email_includes_the_hint():
    alert = Alert("a@b.com", "Shop", "https://shop.example", went_down=True, reason=checker.DNS_FAILED)
    assert "What to check:" in alert.body and "domain" in alert.body


def test_recovery_email_has_no_hint():
    alert = Alert("a@b.com", "Shop", "https://shop.example", went_down=False)
    assert "What to check" not in alert.body
