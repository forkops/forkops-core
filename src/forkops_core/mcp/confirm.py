"""Server-issued, short-lived, single-use confirmation tokens for high-impact MCP writes (F-02).

Prevents indirect prompt-injection attacks or unintended LLM calls from firing
irreversible actions (sending nudge emails, granting/revoking package access,
locking/reconfiguring forecast hierarchies, or publishing workflow prompts /
custom view JS) without explicit human approval bound to the exact actor,
action, target, and canonical payload digest.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from forkops_core.protocols.auth import ActorContext

DEFAULT_CONFIRM_TTL_SECONDS = 300.0
DEFAULT_MAX_TOKENS = 1024
TOKEN_PREFIX = "fok_conf_"


class ConfirmationError(ValueError):
    """Raised when a required confirmation token is missing, invalid, expired, or mismatched."""


def canonical_payload_digest(payload: Mapping[str, Any]) -> str:
    """Compute a deterministic SHA-256 hex digest over a JSON-serializable action payload."""
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _actor_binding_key(actor: ActorContext) -> tuple[str, str, str, str]:
    return (
        str(actor.team_id),
        str(actor.actor_role),
        (actor.actor_email or "").strip().lower(),
        str(actor.actor_user_id or ""),
    )


def _token_hash(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class _PendingConfirmation:
    actor_key: tuple[str, str, str, str]
    action: str
    target: str
    payload_hash: str
    expires_at: float


class WriteConfirmationStore:
    """Thread-safe, in-memory store for short-lived, single-use write confirmation tokens."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_CONFIRM_TTL_SECONDS,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        clock: Any = time.monotonic,
    ) -> None:
        self._ttl_seconds = max(1.0, float(ttl_seconds))
        self._max_tokens = max(16, int(max_tokens))
        self._clock = clock
        self._lock = threading.Lock()
        self._pending: dict[str, _PendingConfirmation] = {}

    def _evict_expired_locked(self, now: float) -> None:
        expired = [k for k, v in self._pending.items() if v.expires_at <= now]
        for k in expired:
            self._pending.pop(k, None)
        while len(self._pending) >= self._max_tokens:
            oldest_key = min(self._pending, key=lambda k: self._pending[k].expires_at)
            self._pending.pop(oldest_key, None)

    def issue(
        self,
        actor: ActorContext,
        *,
        action: str,
        target: str,
        payload: Mapping[str, Any],
        summary: str,
        preview: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Mint a single-use token bound to `(actor, action, target, payload_hash)` and return a prompt payload."""
        now = float(self._clock())
        raw_token = f"{TOKEN_PREFIX}{secrets.token_urlsafe(24)}"
        entry = _PendingConfirmation(
            actor_key=_actor_binding_key(actor),
            action=action,
            target=target,
            payload_hash=canonical_payload_digest(payload),
            expires_at=now + self._ttl_seconds,
        )
        with self._lock:
            self._evict_expired_locked(now)
            self._pending[_token_hash(raw_token)] = entry

        out: dict[str, Any] = {
            "status": "confirmation_required",
            "requires_confirmation": True,
            "action": action,
            "target": target,
            "summary": summary,
            "confirmation_token": raw_token,
            "expires_in_seconds": int(self._ttl_seconds),
            "instructions": (
                "Show this exact summary to the user. Only after explicit user confirmation, "
                "re-invoke the exact same call with confirmation_token."
            ),
        }
        if preview is not None:
            out["preview"] = dict(preview)
        return out

    def consume(
        self,
        actor: ActorContext,
        *,
        token: str | None,
        action: str,
        target: str,
        payload: Mapping[str, Any],
    ) -> None:
        """Verify and consume a single-use token; raises `ConfirmationError` on any mismatch or replay."""
        raw = str(token or "").strip()
        if not raw or not raw.startswith(TOKEN_PREFIX):
            raise ConfirmationError(
                f"Invalid confirmation_token for '{action}'. Omit confirmation_token first to preview and request a fresh token."
            )
        now = float(self._clock())
        digest = _token_hash(raw)
        expected_actor = _actor_binding_key(actor)
        expected_hash = canonical_payload_digest(payload)

        with self._lock:
            self._evict_expired_locked(now)
            entry = self._pending.get(digest)
            if entry is None:
                raise ConfirmationError(
                    f"Confirmation token for '{action}' is unknown, expired, or already used. Request a fresh confirmation."
                )
            if entry.actor_key != expected_actor:
                raise ConfirmationError(
                    f"Confirmation token for '{action}' does not match the current authenticated actor."
                )
            if entry.action != action or entry.target != target:
                raise ConfirmationError(
                    f"Confirmation token was issued for '{entry.action}' on '{entry.target}', not '{action}' on '{target}'."
                )
            if entry.payload_hash != expected_hash:
                raise ConfirmationError(
                    f"Confirmation token payload mismatch for '{action}': arguments changed since confirmation was requested."
                )
            # Strict single-use consumption on exact match.
            self._pending.pop(digest, None)
