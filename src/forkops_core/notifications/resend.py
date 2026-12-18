"""Resend transactional email adapter (BYO `RESEND_API_KEY` in Core; managed key in Cloud).

Strictly validates Claude-native check-in links and never logs API keys or raw provider bodies.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

import httpx

from forkops_core.protocols.notifications import DeliveryResult, NotificationChannel, NotificationDraft

DEFAULT_RESEND_URL = "https://api.resend.com/emails"
ALLOWED_RESEND_HOSTS = frozenset({"api.resend.com"})
CHECKIN_URL_RE = re.compile(
    r"^https://claude\.ai/(?:chat/[A-Za-z0-9_-]{8,128}|project/[A-Za-z0-9_-]{8,128}|new\?q=[A-Za-z0-9%._~+-]{1,200})$"
)
# Strictly RFC-safe single address: forbids commas, semicolons, quotes, angle brackets, whitespace, and control chars.
EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)


def validate_checkin_url(url: str) -> str:
    cleaned = str(url or "").strip()
    if not CHECKIN_URL_RE.fullmatch(cleaned):
        raise ValueError(
            "Forecast check-in links must point strictly to https://claude.ai/chat/..., /project/..., or /new?q=..."
        )
    return cleaned


def is_valid_recipient_email(email: Any) -> bool:
    if not isinstance(email, str):
        return False
    if "\r" in email or "\n" in email:
        return False
    cleaned = email.strip().lower()
    if not cleaned or len(cleaned) > 320 or not EMAIL_RE.fullmatch(cleaned):
        return False
    local = cleaned.split("@", 1)[0]
    return not (local.startswith(".") or local.endswith(".") or ".." in local)


def allowed_notification_domains(env: Mapping[str, str] | None = None) -> frozenset[str]:
    """Return optional lowercase email domain allowlist from `FORKOPS_OIDC_ALLOWED_DOMAINS` (F-40)."""
    environ = os.environ if env is None else env
    raw = str(environ.get("FORKOPS_OIDC_ALLOWED_DOMAINS") or "").strip()
    if not raw:
        return frozenset()
    return frozenset(d.strip().lower().lstrip("@") for d in raw.split(",") if d.strip())


def is_email_domain_allowed(email: Any, env: Mapping[str, str] | None = None) -> bool:
    """Return True when recipient domain is permitted under `FORKOPS_OIDC_ALLOWED_DOMAINS` (or unset)."""
    if not is_valid_recipient_email(email):
        return False
    allowed = allowed_notification_domains(env)
    if not allowed:
        return True
    domain = str(email).strip().lower().rsplit("@", 1)[1]
    return domain in allowed


def validate_resend_api_url(url: str) -> str:
    """Enforce that Resend API requests target strictly `https://api.resend.com/...` (F-28)."""
    raw = str(url or "").strip()
    parsed = urlparse(raw)
    if (
        parsed.scheme.lower() != "https"
        or (parsed.hostname or "").lower() not in ALLOWED_RESEND_HOSTS
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("RESEND_API_URL must point strictly to https://api.resend.com/...")
    return raw


class ResendAdapter:
    """BYO / Managed Resend email delivery implementing `NotificationChannelAdapter`."""

    channel: NotificationChannel = "email"

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 5.0,
    ) -> None:
        self._env = os.environ if env is None else env
        self._transport = transport
        self._timeout = float(timeout)

    def is_configured(self) -> bool:
        return bool(
            (self._env.get("RESEND_API_KEY") or "").strip()
            and (self._env.get("FORKOPS_EMAIL_FROM") or "").strip()
        )

    def send(self, draft: NotificationDraft) -> DeliveryResult:
        validate_checkin_url(draft.checkin_url)
        if not is_valid_recipient_email(draft.recipient_address):
            return DeliveryResult(status="failed", reason="invalid_recipient")
        if not is_email_domain_allowed(draft.recipient_address, self._env):
            return DeliveryResult(status="failed", reason="recipient_domain_not_allowed")

        api_key = (self._env.get("RESEND_API_KEY") or "").strip()
        sender = (self._env.get("FORKOPS_EMAIL_FROM") or "").strip()
        if not api_key or not sender:
            return DeliveryResult(status="skipped_unconfigured", reason="resend_not_configured")
        if "\r" in sender or "\n" in sender or "\r" in draft.subject or "\n" in draft.subject:
            return DeliveryResult(status="failed", reason="invalid_header")

        raw_resend_url = (self._env.get("RESEND_API_URL") or DEFAULT_RESEND_URL).strip()
        try:
            resend_url = validate_resend_api_url(raw_resend_url)
        except ValueError:
            return DeliveryResult(status="failed", reason="invalid_resend_url")

        client_kwargs: dict[str, Any] = {"timeout": self._timeout, "follow_redirects": False}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        try:
            with httpx.Client(**client_kwargs) as client:
                resp = client.post(
                    resend_url,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "from": sender,
                        "to": [draft.recipient_address.strip().lower()],
                        "subject": draft.subject,
                        "text": draft.text_body,
                        "html": draft.html_body,
                    },
                )
        except httpx.HTTPError:
            return DeliveryResult(status="failed", reason="network_error")

        if 200 <= resp.status_code < 300:
            msg_id: str | None = None
            try:
                body = resp.json()
                if isinstance(body, Mapping) and body.get("id"):
                    msg_id = str(body["id"])[:128]
            except Exception:
                msg_id = None
            return DeliveryResult(status="sent", provider_message_id=msg_id)
        return DeliveryResult(status="failed", reason=f"http_{resp.status_code}")
