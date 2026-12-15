"""Pluggable Claude-native forecast notification builder and delivery adapters.

All reminders and nudges link strictly back to Claude (`https://claude.ai/chat/...`,
`https://claude.ai/project/...`, or Week-1 fallback `https://claude.ai/new?q=...`) —
never to an external web check-in form.

Never logs Resend API keys or raw provider error bodies.
"""

from __future__ import annotations

import html
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from forkops_core.notifications.resend import (
    CHECKIN_URL_RE,
    DEFAULT_RESEND_URL,
    EMAIL_RE,
    ResendAdapter,
    is_valid_recipient_email,
)
from forkops_core.notifications.resend import (
    validate_checkin_url as _core_validate_checkin_url,
)
from forkops_core.notifications.smtp import SmtpAdapter
from forkops_core.protocols.notifications import (
    DeliveryResult,
    NotificationChannel,
    NotificationChannelAdapter,
    NotificationDraft,
    NotificationKind,
)

from .cadence import resolve_zone
from .hierarchy import DEFAULT_CLAUDE_CHECKIN_URL, resolve_claude_checkin_url

LOG = logging.getLogger(__name__)

VALID_CHANNELS = frozenset({"email", "sms"})
VALID_NOTIFICATION_KINDS = frozenset({"due_soon", "overdue", "stale_rollup", "manual_nudge"})
VALID_TRIGGER_SOURCES = frozenset({"manual_mcp", "worker_cadence"})

MANUAL_NUDGE_COOLDOWN_HOURS = 4
MAX_NOTIFICATIONS_PER_NODE_PER_CYCLE = 4
DUE_SOON_WINDOW_HOURS = 24


class NotificationError(ValueError):
    """Raised when a notification request or Claude check-in URL is invalid."""


@dataclass(frozen=True)
class CheckinDraft(NotificationDraft):
    """Canonical Claude-bound check-in draft extending Core `NotificationDraft`.

    Provides `.recipient_email` as a read-only alias over canonical `.recipient_address`
    for backward compatibility with callers written prior to Core protocol unification.
    """

    @property
    def recipient_email(self) -> str:
        return self.recipient_address


def validate_checkin_url(url: str) -> str:
    try:
        return _core_validate_checkin_url(url)
    except ValueError as exc:
        raise NotificationError(str(exc)) from None


def _clean_line(value: Any, *, max_len: int = 140, fallback: str = "") -> str:
    cleaned = " ".join(part.strip() for part in str(value or "").splitlines() if part.strip()).strip()
    cleaned = "".join(ch for ch in cleaned if ord(ch) >= 32 and ord(ch) != 127)
    return (cleaned or fallback)[:max_len]


def _fmt_due_label(due_at: datetime | None, timezone_name: str) -> str:
    if due_at is None:
        return "your scheduled deadline"
    tz = resolve_zone(timezone_name)
    local = due_at.astimezone(tz)
    hour_12 = local.hour % 12 or 12
    ampm = "PM" if local.hour >= 12 else "AM"
    time_part = f"{hour_12}:{local.minute:02d} {ampm}" if local.minute else f"{hour_12} {ampm}"
    tz_abbr = local.tzname() or "CT"
    return f"{local.strftime('%a, %b')} {local.day} at {time_part} {tz_abbr}"


def build_checkin_draft(
    *,
    node: Mapping[str, Any],
    program_title: str,
    cycle_label: str,
    fiscal_period: str,
    notification_kind: str,
    channel: str = "email",
    due_at: datetime | None = None,
    timezone_name: str = "America/Chicago",
    sender_label: str | None = None,
    custom_note: str | None = None,
) -> CheckinDraft:
    """Construct a calm, editorial, 100% Claude-native forecast reminder draft."""
    clean_channel = str(channel or "email").strip().lower()
    if clean_channel not in VALID_CHANNELS:
        raise NotificationError(f"channel must be one of: {', '.join(sorted(VALID_CHANNELS))}.")
    clean_kind = str(notification_kind or "manual_nudge").strip().lower()
    if clean_kind not in VALID_NOTIFICATION_KINDS:
        raise NotificationError(f"notification_kind must be one of: {', '.join(sorted(VALID_NOTIFICATION_KINDS))}.")

    raw_email = str(node.get("owner_email") or "").strip().lower()
    node_key = str(node.get("node_key") or "").strip()
    display_name = _clean_line(node.get("display_name") or node_key, max_len=80, fallback="Team member")
    first_name = display_name.split()[0] if display_name.split() else display_name
    is_rollup = str(node.get("node_type") or "rep").strip().lower() == "rollup"

    checkin_url, is_linked = resolve_claude_checkin_url(node.get("claude_thread_url"))
    checkin_url = validate_checkin_url(checkin_url or DEFAULT_CLAUDE_CHECKIN_URL)

    safe_prog = _clean_line(program_title, max_len=80, fallback="Weekly Forecast")
    safe_cycle = _clean_line(cycle_label or fiscal_period, max_len=40, fallback="this week")
    due_label = _fmt_due_label(due_at, timezone_name)

    if clean_kind == "stale_rollup":
        subject = f"{display_name} roll-up updated — review judgment ({safe_cycle})"
        lead = (
            f"A direct report updated their forecast after your last call on {safe_prog}. "
            f"Reopen Claude to review the updated team sum and confirm your judgment before {due_label}."
        )
    elif clean_kind == "due_soon":
        subject = f"{safe_prog} check-in due {due_label}"
        lead = (
            f"Your {display_name} roll-up is due {due_label}."
            if is_rollup
            else f"Your {safe_cycle} forecast call is due {due_label}."
        )
    elif clean_kind == "overdue":
        subject = f"Quick check-in: {display_name} forecast ({safe_cycle})"
        lead = (
            f"Your {display_name} roll-up was due {due_label} and is currently holding at team sum fallback."
            if is_rollup
            else f"Your {safe_cycle} call was due {due_label} and is currently holding at closed-won fallback."
        )
    else:
        by_who = _clean_line(sender_label, max_len=60) if sender_label else ""
        subject = f"Your {display_name} forecast ({safe_cycle})"
        prefix = f"{by_who} asked for a quick update on your " if by_who else "Quick check-in on your "
        lead = (
            f"{prefix}{display_name} roll-up before we lock ({due_label})."
            if is_rollup
            else f"{prefix}{safe_cycle} forecast call before we lock ({due_label})."
        )

    note_clean = _clean_line(custom_note, max_len=240) if custom_note else ""
    cta_label = "Reopen your Claude thread" if is_linked else "Open your forecast in Claude"
    tip_line = (
        "This link reopens your standing weekly Claude forecast thread."
        if is_linked
        else "Tip: once open, save your thread link under More -> Link Claude thread so next week opens straight back here."
    )

    if clean_channel == "sms":
        sms_note = f" {note_clean}" if note_clean else ""
        text_body = (
            f"Hi {first_name}, {lead}{sms_note} Open in Claude: {checkin_url} "
            "(Reply STOP to opt out)"
        )
        html_body = ""
    else:
        note_text = f"\n\nNote: {note_clean}" if note_clean else ""
        text_body = (
            f"Hi {first_name},\n\n"
            f"{lead}{note_text}\n\n"
            f"{cta_label}: {checkin_url}\n\n"
            f"{tip_line}\n"
        )
        esc_subject = html.escape(subject, quote=True)
        esc_first = html.escape(first_name, quote=True)
        esc_lead = html.escape(lead, quote=True)
        esc_note = html.escape(note_clean, quote=True)
        esc_url = html.escape(checkin_url, quote=True)
        esc_cta = html.escape(cta_label, quote=True)
        esc_tip = html.escape(tip_line, quote=True)
        note_html = (
            f"<p style=\"margin:0 0 18px;padding:10px 12px;border-left:2px solid #d6d3cd;"
            f"color:#3f3e3b;font-size:14px;line-height:1.5;\">{esc_note}</p>"
            if note_clean
            else ""
        )
        html_body = (
            "<div style=\"font-family:'Instrument Sans',Inter,-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;"
            "max-width:520px;margin:0 auto;padding:28px 24px;color:#191918;background:#ffffff;\">"
            f"<p style=\"margin:0 0 6px;font-size:12px;color:#787670;letter-spacing:0.02em;\">ForkOps · {html.escape(safe_prog, quote=True)}</p>"
            f"<h2 style=\"margin:0 0 14px;font-size:19px;font-weight:600;line-height:1.3;\">{esc_subject}</h2>"
            f"<p style=\"margin:0 0 14px;font-size:15px;line-height:1.55;color:#2e2d2a;\">Hi {esc_first},</p>"
            f"<p style=\"margin:0 0 20px;font-size:15px;line-height:1.55;color:#2e2d2a;\">{esc_lead}</p>"
            f"{note_html}"
            f"<p style=\"margin:0 0 22px;\">"
            f"<a href=\"{esc_url}\" style=\"display:inline-block;background:#191918;color:#ffffff;"
            "text-decoration:none;padding:10px 18px;border-radius:7px;font-size:14px;font-weight:500;\">"
            f"{esc_cta} &rarr;</a></p>"
            f"<p style=\"margin:0;font-size:12px;line-height:1.5;color:#787670;\">{esc_tip}</p>"
            "</div>"
        )

    return CheckinDraft(
        node_key=node_key,
        display_name=display_name,
        recipient_address=raw_email,
        channel=clean_channel,  # type: ignore[arg-type]
        notification_kind=clean_kind,  # type: ignore[arg-type]
        checkin_url=checkin_url,
        is_thread_linked=is_linked,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )


class ResendEmailAdapter:
    """Resend transactional email adapter delegating to Core's canonical `ResendAdapter`."""

    channel: NotificationChannel = "email"

    def __init__(
        self,
        *,
        environ: Mapping[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 5.0,
    ) -> None:
        self._env = os.environ if environ is None else environ
        self._core = ResendAdapter(env=self._env, transport=transport, timeout=timeout)

    def is_configured(self) -> bool:
        return self._core.is_configured()

    def send(self, draft: NotificationDraft) -> DeliveryResult:
        validate_checkin_url(draft.checkin_url)
        try:
            res = self._core.send(draft)
        except ValueError as exc:
            raise NotificationError(str(exc)) from None
        except Exception:
            LOG.warning("Resend forecast nudge transport error")
            return DeliveryResult(status="failed", reason="transport_error")
        if res.status == "failed" and res.reason and res.reason.startswith("http_"):
            LOG.warning("Resend forecast nudge rejected status=%s", res.reason.removeprefix("http_"))
            return DeliveryResult(status="failed", reason=f"provider_{res.reason}")
        if res.status == "failed" and res.reason == "network_error":
            LOG.warning("Resend forecast nudge transport error")
            return DeliveryResult(status="failed", reason="transport_error")
        return res


class SmsCopyOnlyAdapter:
    """Twilio-ready SMS adapter seam (Reply STOP compliant copy; live SMS deferred)."""

    channel: NotificationChannel = "sms"

    def is_configured(self) -> bool:
        return False

    def send(self, draft: NotificationDraft) -> DeliveryResult:
        validate_checkin_url(draft.checkin_url)
        return DeliveryResult(status="skipped_unconfigured", reason="sms_copy_only")


def get_channel_adapter(
    channel: str,
    *,
    environ: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 5.0,
) -> NotificationChannelAdapter:
    clean = str(channel or "email").strip().lower()
    if clean == "email":
        resend = ResendEmailAdapter(environ=environ, transport=transport, timeout=timeout)
        if resend.is_configured():
            return resend
        smtp = SmtpAdapter(env=environ, timeout=timeout)
        if smtp.is_configured():
            return smtp
        return resend
    if clean == "sms":
        return SmsCopyOnlyAdapter()
    raise NotificationError(f"Unsupported notification channel {channel!r}.")


__all__ = [
    "CHECKIN_URL_RE",
    "DEFAULT_RESEND_URL",
    "DUE_SOON_WINDOW_HOURS",
    "EMAIL_RE",
    "MANUAL_NUDGE_COOLDOWN_HOURS",
    "MAX_NOTIFICATIONS_PER_NODE_PER_CYCLE",
    "VALID_CHANNELS",
    "VALID_NOTIFICATION_KINDS",
    "VALID_TRIGGER_SOURCES",
    "CheckinDraft",
    "DeliveryResult",
    "NotificationChannel",
    "NotificationChannelAdapter",
    "NotificationDraft",
    "NotificationError",
    "NotificationKind",
    "ResendEmailAdapter",
    "SmsCopyOnlyAdapter",
    "build_checkin_draft",
    "get_channel_adapter",
    "is_valid_recipient_email",
    "validate_checkin_url",
]
