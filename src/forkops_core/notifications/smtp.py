"""Standard-library SMTP notification adapter for self-hosted ForkOps Core instances."""

from __future__ import annotations

import os
import smtplib
import ssl
from collections.abc import Callable, Mapping
from email.message import EmailMessage
from typing import Any

from forkops_core.notifications.resend import is_valid_recipient_email, validate_checkin_url
from forkops_core.protocols.notifications import DeliveryResult, NotificationChannel, NotificationDraft


class SmtpAdapter:
    """Self-hosted SMTP email delivery implementing `NotificationChannelAdapter` (zero third-party deps)."""

    channel: NotificationChannel = "email"

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        smtp_factory: Callable[..., Any] | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._env = os.environ if env is None else env
        self._smtp_factory = smtp_factory
        self._timeout = float(timeout)

    def is_configured(self) -> bool:
        return bool(
            (self._env.get("FORKOPS_SMTP_HOST") or "").strip()
            and (self._env.get("FORKOPS_EMAIL_FROM") or "").strip()
        )

    def send(self, draft: NotificationDraft) -> DeliveryResult:
        validate_checkin_url(draft.checkin_url)
        if not is_valid_recipient_email(draft.recipient_address):
            return DeliveryResult(status="failed", reason="invalid_recipient")

        host = (self._env.get("FORKOPS_SMTP_HOST") or "").strip()
        sender = (self._env.get("FORKOPS_EMAIL_FROM") or "").strip()
        if not host or not sender:
            return DeliveryResult(status="skipped_unconfigured", reason="smtp_not_configured")

        try:
            port = int((self._env.get("FORKOPS_SMTP_PORT") or "587").strip())
        except ValueError:
            return DeliveryResult(status="failed", reason="invalid_smtp_port")

        username = (self._env.get("FORKOPS_SMTP_USER") or "").strip()
        password = self._env.get("FORKOPS_SMTP_PASSWORD") or ""
        use_ssl = (self._env.get("FORKOPS_SMTP_USE_SSL") or "").strip().lower() in {"1", "true", "yes"}
        use_starttls = (self._env.get("FORKOPS_SMTP_STARTTLS") or "true").strip().lower() not in {"0", "false", "no"}

        msg = EmailMessage()
        msg["From"] = sender
        msg["To"] = draft.recipient_address.strip().lower()
        msg["Subject"] = draft.subject
        msg.set_content(draft.text_body)
        if draft.html_body:
            msg.add_alternative(draft.html_body, subtype="html")

        try:
            if self._smtp_factory is not None:
                client = self._smtp_factory(host, port, timeout=self._timeout)
            elif use_ssl:
                client = smtplib.SMTP_SSL(
                    host, port, timeout=self._timeout, context=ssl.create_default_context()
                )
            else:
                client = smtplib.SMTP(host, port, timeout=self._timeout)

            with client as server:
                if not use_ssl and use_starttls and hasattr(server, "starttls"):
                    server.starttls(context=ssl.create_default_context())
                if username:
                    server.login(username, password)
                server.send_message(msg)
            return DeliveryResult(status="sent", provider_message_id=msg.get("Message-ID"))
        except (OSError, smtplib.SMTPException):
            return DeliveryResult(status="failed", reason="smtp_error")
