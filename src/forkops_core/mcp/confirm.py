"""Server-issued, short-lived, single-use confirmation tokens for high-impact MCP writes (F-02).

Prevents indirect prompt-injection attacks or unintended LLM calls from firing
irreversible actions (sending nudge emails, granting/revoking package access,
locking/reconfiguring forecast hierarchies, or publishing workflow prompts /
custom view JS / package edits) without explicit human approval bound to the
exact actor, action, target, and canonical payload digest.

Supports vanilla PostgreSQL 16+ persistence (`forkops_internal.write_confirmations`,
`FORCE ROW LEVEL SECURITY` keyed on `forkops.team_id`, atomic `FOR UPDATE` single-use
consumption, automatic TTL cleanup) so confirmations work seamlessly across
multi-replica deployments, with an in-memory fallback strictly for zero-Docker
demo mode and isolated unit tests.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql

from forkops_core.db.pool import ConnectionPool
from forkops_core.protocols.auth import ActorContext

DEFAULT_CONFIRM_TTL_SECONDS = 300.0
DEFAULT_MAX_TOKENS = 1024
TOKEN_PREFIX = "fok_conf_"
_CONSUMED_RETENTION_SECONDS = 3600.0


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
    """Single-use write confirmation token store backed by PostgreSQL (or memory in demo/unit mode).

    Provide `pool`, `database_url`, `pool_getter`, or `open_writer` to persist confirmation
    tokens in PostgreSQL `forkops_internal.write_confirmations` across multiple replicas.
    When none of those are configured, falls back to a thread-safe bounded in-memory store.
    """

    def __init__(
        self,
        *,
        pool: ConnectionPool | None = None,
        database_url: str | None = None,
        pool_getter: Callable[[], ConnectionPool | None] | None = None,
        open_writer: Callable[[ActorContext], Any] | None = None,
        ttl_seconds: float = DEFAULT_CONFIRM_TTL_SECONDS,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        clock: Callable[[], float] = time.monotonic,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._pool = pool
        self._database_url = (database_url or "").strip() or None
        self._pool_getter = pool_getter
        self._open_writer = open_writer
        self._ttl_seconds = max(1.0, float(ttl_seconds))
        self._max_tokens = max(16, int(max_tokens))
        self._clock = clock
        self._now_fn = now_fn or (lambda: datetime.now(UTC))
        self._lock = threading.Lock()
        self._pending: dict[str, _PendingConfirmation] = {}

    @property
    def is_postgres_backed(self) -> bool:
        return bool(
            self._pool is not None
            or self._database_url is not None
            or self._pool_getter is not None
            or self._open_writer is not None
        )

    def _resolve_pool(self) -> ConnectionPool | None:
        if self._pool is not None:
            return self._pool
        if self._database_url is not None:
            with self._lock:
                if self._pool is None:
                    self._pool = ConnectionPool(self._database_url)
            return self._pool
        if self._pool_getter is not None:
            return self._pool_getter()
        return None

    @contextmanager
    def _pg_transaction(self, actor: ActorContext):
        """Yield a real PostgreSQL connection inside an RLS-scoped write transaction, or None for in-memory."""
        pool = self._resolve_pool()
        if pool is not None:
            with pool.transaction(read_only=False, team_id=actor.team_id) as conn:
                yield conn
            return
        if self._open_writer is not None:
            with self._open_writer(actor) as writer:
                conn = getattr(writer, "conn", None)
                if conn is not None and isinstance(conn, psycopg.Connection):
                    conn.execute(
                        sql.SQL("SET LOCAL forkops.team_id = {}").format(
                            sql.Literal(str(UUID(str(actor.team_id))))
                        )
                    )
                    yield conn
                else:
                    yield None
            return
        yield None

    def _evict_expired_locked(self, now: float) -> None:
        expired = [k for k, v in self._pending.items() if v.expires_at <= now]
        for k in expired:
            self._pending.pop(k, None)
        while len(self._pending) >= self._max_tokens:
            oldest_key = min(self._pending, key=lambda k: self._pending[k].expires_at)
            self._pending.pop(oldest_key, None)

    def _cleanup_expired_pg(self, conn: Any, *, team_id: UUID, now: datetime) -> int:
        consumed_cutoff = now - timedelta(seconds=_CONSUMED_RETENTION_SECONDS)
        cur = conn.execute(
            """
            DELETE FROM forkops_internal.write_confirmations
            WHERE team_id = %s
              AND (
                expires_at <= %s
                OR (consumed_at IS NOT NULL AND consumed_at <= %s)
              )
            """,
            (team_id, now, consumed_cutoff),
        )
        return int(cur.rowcount or 0)

    def cleanup_expired(self, *, team_id: UUID) -> int:
        """Delete expired confirmation rows for `team_id` in PostgreSQL (or all expired in memory)."""
        pool = self._resolve_pool()
        if pool is not None:
            now = self._now_fn()
            with pool.transaction(read_only=False, team_id=team_id) as conn:
                return self._cleanup_expired_pg(conn, team_id=team_id, now=now)
        now_f = float(self._clock())
        with self._lock:
            before = len(self._pending)
            self._evict_expired_locked(now_f)
            return max(0, before - len(self._pending))

    def _issue_pg(
        self,
        conn: Any,
        actor: ActorContext,
        *,
        raw_token: str,
        action: str,
        target: str,
        payload_hash: str,
    ) -> None:
        now = self._now_fn()
        expires_at = now + timedelta(seconds=self._ttl_seconds)
        team_id = UUID(str(actor.team_id))
        _, actor_role, actor_email, actor_user_id = _actor_binding_key(actor)

        self._cleanup_expired_pg(conn, team_id=team_id, now=now)

        # Enforce bounded per-team pending capacity by evicting oldest rows if full.
        cnt_row = conn.execute(
            """
            SELECT COUNT(*)::int AS cnt
            FROM forkops_internal.write_confirmations
            WHERE team_id = %s AND consumed_at IS NULL
            """,
            (team_id,),
        ).fetchone()
        active_cnt = int((cnt_row or {}).get("cnt", 0))
        if active_cnt >= self._max_tokens:
            overflow = active_cnt - self._max_tokens + 1
            conn.execute(
                """
                DELETE FROM forkops_internal.write_confirmations
                WHERE token_hash IN (
                  SELECT token_hash
                  FROM forkops_internal.write_confirmations
                  WHERE team_id = %s AND consumed_at IS NULL
                  ORDER BY expires_at ASC, created_at ASC
                  LIMIT %s
                )
                """,
                (team_id, overflow),
            )

        conn.execute(
            """
            INSERT INTO forkops_internal.write_confirmations (
              token_hash, team_id, actor_role, actor_email, actor_user_id,
              action, target, payload_hash, expires_at, created_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                _token_hash(raw_token),
                team_id,
                actor_role,
                actor_email,
                actor_user_id,
                action,
                target[:256],
                payload_hash,
                expires_at,
                now,
            ),
        )

    def _consume_pg(
        self,
        conn: Any,
        actor: ActorContext,
        *,
        digest: str,
        action: str,
        target: str,
        expected_hash: str,
    ) -> str | None:
        """Verify and consume a single-use row; returns error message string on failure so TTL cleanup commits."""
        now = self._now_fn()
        team_id = UUID(str(actor.team_id))
        expected_actor = _actor_binding_key(actor)

        self._cleanup_expired_pg(conn, team_id=team_id, now=now)

        row = conn.execute(
            """
            SELECT token_hash, team_id, actor_role, actor_email, actor_user_id,
                   action, target, payload_hash, expires_at, consumed_at
            FROM forkops_internal.write_confirmations
            WHERE token_hash = %s AND team_id = %s
            FOR UPDATE
            """,
            (digest, team_id),
        ).fetchone()
        if row is None or row["consumed_at"] is not None or row["expires_at"] <= now:
            return (
                f"Confirmation token for '{action}' is unknown, expired, or already used. "
                "Request a fresh confirmation."
            )

        stored_actor = (
            str(row["team_id"]),
            str(row["actor_role"]),
            str(row["actor_email"] or "").strip().lower(),
            str(row["actor_user_id"] or ""),
        )
        if stored_actor != expected_actor:
            return f"Confirmation token for '{action}' does not match the current authenticated actor."
        if str(row["action"]) != action or str(row["target"]) != target[:256]:
            return (
                f"Confirmation token was issued for '{row['action']}' on '{row['target']}', "
                f"not '{action}' on '{target}'."
            )
        if str(row["payload_hash"]) != expected_hash:
            return (
                f"Confirmation token payload mismatch for '{action}': "
                "arguments changed since confirmation was requested."
            )

        updated = conn.execute(
            """
            UPDATE forkops_internal.write_confirmations
            SET consumed_at = %s
            WHERE token_hash = %s AND team_id = %s AND consumed_at IS NULL
            """,
            (now, digest, team_id),
        )
        if (updated.rowcount or 0) != 1:
            return (
                f"Confirmation token for '{action}' is unknown, expired, or already used. "
                "Request a fresh confirmation."
            )
        return None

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
        raw_token = f"{TOKEN_PREFIX}{secrets.token_urlsafe(24)}"
        payload_hash = canonical_payload_digest(payload)

        if self.is_postgres_backed:
            with self._pg_transaction(actor) as conn:
                if conn is not None:
                    self._issue_pg(
                        conn,
                        actor,
                        raw_token=raw_token,
                        action=action,
                        target=target,
                        payload_hash=payload_hash,
                    )
                else:
                    self._issue_memory(
                        actor,
                        raw_token=raw_token,
                        action=action,
                        target=target,
                        payload_hash=payload_hash,
                    )
        else:
            self._issue_memory(
                actor,
                raw_token=raw_token,
                action=action,
                target=target,
                payload_hash=payload_hash,
            )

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

    def _issue_memory(
        self,
        actor: ActorContext,
        *,
        raw_token: str,
        action: str,
        target: str,
        payload_hash: str,
    ) -> None:
        now = float(self._clock())
        entry = _PendingConfirmation(
            actor_key=_actor_binding_key(actor),
            action=action,
            target=target,
            payload_hash=payload_hash,
            expires_at=now + self._ttl_seconds,
        )
        with self._lock:
            self._evict_expired_locked(now)
            self._pending[_token_hash(raw_token)] = entry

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
        digest = _token_hash(raw)
        expected_hash = canonical_payload_digest(payload)

        if self.is_postgres_backed:
            pg_checked = False
            pg_error: str | None = None
            with self._pg_transaction(actor) as conn:
                if conn is not None:
                    pg_checked = True
                    pg_error = self._consume_pg(
                        conn,
                        actor,
                        digest=digest,
                        action=action,
                        target=target,
                        expected_hash=expected_hash,
                    )
            if pg_checked:
                if pg_error is not None:
                    raise ConfirmationError(pg_error)
                return

        now = float(self._clock())
        expected_actor = _actor_binding_key(actor)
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


# Explicit alias for multi-replica / Cloud wiring readability.
PostgresWriteConfirmationStore = WriteConfirmationStore
