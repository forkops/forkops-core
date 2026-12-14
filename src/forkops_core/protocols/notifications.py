"""Notification delivery driver protocol (`NotificationChannelAdapter`)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

NotificationChannel = Literal["email", "sms", "slack", "webhook"]
NotificationKind = Literal["due_soon", "overdue", "stale_rollup", "manual_nudge"]
DeliveryStatus = Literal["sent", "skipped_unconfigured", "failed"]


@dataclass(frozen=True)
class NotificationDraft:
    node_key: str
    display_name: str
    recipient_address: str
    channel: NotificationChannel
    notification_kind: NotificationKind
    checkin_url: str
    is_thread_linked: bool
    subject: str
    text_body: str
    html_body: str


@dataclass(frozen=True)
class DeliveryResult:
    status: DeliveryStatus
    provider_message_id: str | None = None
    reason: str | None = None


@runtime_checkable
class NotificationChannelAdapter(Protocol):
    """Pluggable outbound notification driver (SMTP / BYO Resend in Core; managed Resend/SMS/Slack in Cloud)."""

    channel: NotificationChannel

    def is_configured(self) -> bool: ...

    def send(self, draft: NotificationDraft) -> DeliveryResult: ...
