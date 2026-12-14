"""Sends alerts by email. Without SMTP settings, it only logs them."""
import logging
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage

from core.config import settings
from worker.diagnosis import hint_for

log = logging.getLogger("pulso.alerts")


@dataclass
class Alert:
    to: str
    monitor_name: str
    url: str
    went_down: bool  # True = down, False = recovered
    reason: str | None = None
    incident_id: int | None = None  # set on recovery, used for the AI summary

    @property
    def subject(self) -> str:
        state = "DOWN" if self.went_down else "RECOVERED"
        return f"[Pulso] {self.monitor_name} is {state}"

    @property
    def body(self) -> str:
        if self.went_down:
            hint = hint_for(self.reason)
            return (
                f"Your monitor '{self.monitor_name}' is down.\n\n"
                f"URL: {self.url}\nReason: {self.reason or 'unknown'}\n"
                + (f"What to check: {hint}\n" if hint else "")
                + "\nWe will email you again when it recovers.\n\n— Pulso"
            )
        return f"Good news: your monitor '{self.monitor_name}' is back up.\n\nURL: {self.url}\n\n— Pulso"


def send_alert(alert: Alert) -> None:
    # No email address or URL in the logs: they are user data
    fields = {"event": "alert", "kind": "down" if alert.went_down else "recovered",
              "monitor": alert.monitor_name, "reason": alert.reason, "email_enabled": settings.email_enabled}
    log.info("Alert %s", alert.subject, extra=fields)
    if not settings.email_enabled:
        return

    msg = EmailMessage()
    msg["From"] = settings.alert_from or settings.smtp_user
    msg["To"] = alert.to
    msg["Subject"] = alert.subject
    msg.set_content(alert.body)
    try:
        # STARTTLS encrypts the connection before sending the password
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
            smtp.starttls()
            smtp.login(settings.smtp_user, settings.smtp_password)
            smtp.send_message(msg)
    except (smtplib.SMTPException, OSError):
        # A failed email must not stop the worker
        log.exception("Could not send alert email", extra={"event": "alert_failed", "monitor": alert.monitor_name})
