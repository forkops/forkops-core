"""Pluggable NotificationChannelAdapter implementations (SMTP + BYO Resend)."""

from .resend import ResendAdapter, is_valid_recipient_email, validate_checkin_url
from .smtp import SmtpAdapter

__all__ = [
    "ResendAdapter",
    "SmtpAdapter",
    "is_valid_recipient_email",
    "validate_checkin_url",
]
