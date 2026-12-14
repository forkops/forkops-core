"""Resend transactional email adapter (BYO `RESEND_API_KEY` in Core; managed key in Cloud).

Strictly validates Claude-native check-in links and never logs API keys or raw provider bodies.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Any

import httpx

from forkops_core.protocols.notifications import DeliveryResult, NotificationChannel, NotificationDraft

DEFAULT_RESEND_URL = "https://api.resend.com/emails"
CHECKIN_URL_RE = re.compile(
    r"^https://claude\.ai/(?:chat/[A-Za-z0-9_-]{8,128}|project/[A-Za-z0-9_-]{8,128}|new\?q=[A-Za-z0-9%._~+-]{1,200})$"
)
EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")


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
    cleaned = email.strip().lower()
    return bool(cleaned and len(cleaned) <= 320 and EMAIL_RE.fullmatch(cleaned))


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

        api_key = (self._env.get("RESEND_API_KEY") or "").strip()
        sender = (self._env.get("FORKOPS_EMAIL_FROM") or "").strip()
        if not api_key or not sender:
            return DeliveryResult(status="skipped_unconfigured", reason="resend_not_configured")

        resend_url = (self._env.get("RESEND_API_URL") or DEFAULT_RESEND_URL).strip()
        client_kwargs: dict[str, Any] = {"timeout": self._timeout}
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
