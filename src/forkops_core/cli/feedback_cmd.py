"""`forkops feedback` — Zero-Spyware, locally PII-scrubbed, human 'Show Before Send' reporting."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Mapping
from typing import Any

import httpx

from forkops_core import ABI_VERSION, __version__
from forkops_core.cli.sync_cmds import validate_api_url
from forkops_core.observability.telemetry import feedback_mode
from forkops_core.time import utcnow

VALID_FEEDBACK_KINDS: frozenset[str] = frozenset({"bug", "feature", "crm_quirk"})
DEFAULT_FEEDBACK_ENDPOINT = "https://feedback.forkops.ai/v1/reports"

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_URL_RE = re.compile(r"\bhttps?://[^\s\"'<>]+", re.I)
_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_SECRET_TOKEN_RE = re.compile(
    r"\b(?:pat-[a-z0-9_-]{8,}|sk-[a-zA-Z0-9_-]{12,}|re_[a-zA-Z0-9_-]{12,}|ghp_[a-zA-Z0-9]{16,}|Bearer\s+[A-Za-z0-9._~+/=-]{8,})\b",
    re.I,
)
_CURRENCY_RE = re.compile(r"(?:[$€£¥])\s*\d[\d,]*(?:\.\d+)?[kKmMbB]?\b")
_SQL_STMT_RE = re.compile(r"\b(?:SELECT|WITH|INSERT|UPDATE|DELETE)\b[\s\S]{15,}", re.I)


def scrub_text(text: str) -> str:
    """Deterministically redact emails, URLs, UUIDs, known secret token prefixes, currency amounts, and raw SQL.

    Note: Pattern-based scrubbing does not guarantee detection of arbitrary proper nouns,
    company names, or deal names — always inspect the printed payload before approving `--send`.
    """
    cleaned = str(text or "")
    cleaned = _SECRET_TOKEN_RE.sub("[REDACTED_TOKEN]", cleaned)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _URL_RE.sub("[REDACTED_URL]", cleaned)
    cleaned = _UUID_RE.sub("[REDACTED_UUID]", cleaned)
    cleaned = _CURRENCY_RE.sub("[REDACTED_AMOUNT]", cleaned)
    cleaned = _SQL_STMT_RE.sub("[REDACTED_SQL]", cleaned)
    return cleaned.strip()[:2_000]


def build_scrubbed_feedback(
    *,
    kind: str,
    title: str,
    body: str,
    package: str | None = None,
) -> dict[str, Any]:
    """Construct a typed, locally scrubbed feedback JSON payload with zero tenant PII or values."""
    clean_kind = kind.strip().lower()
    if clean_kind not in VALID_FEEDBACK_KINDS:
        raise ValueError(f"Feedback kind must be one of: {', '.join(sorted(VALID_FEEDBACK_KINDS))}")
    return {
        "schema_version": 1,
        "kind": clean_kind,
        "core_version": __version__,
        "core_abi": ABI_VERSION,
        "package": scrub_text(package) if package else None,
        "title": scrub_text(title)[:160],
        "body": scrub_text(body),
        "created_at": utcnow().isoformat(),
    }


def run_feedback(
    *,
    kind: str = "bug",
    title: str,
    body: str,
    package: str | None = None,
    send: bool = False,
    endpoint: str | None = None,
    env: Mapping[str, str] | None = None,
    prompt_fn: Callable[[str], str] | None = None,
    post_fn: Callable[..., Any] | None = None,
    stream: Any = None,
) -> int:
    """Build & print scrubbed feedback JSON; transmit ONLY on `--send` + explicit human `SEND` confirmation."""
    out = stream or sys.stdout
    try:
        payload = build_scrubbed_feedback(kind=kind, title=title, body=body, package=package)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    rendered = json.dumps(payload, indent=2, ensure_ascii=False)
    print("=== ForkOps Scrubbed Feedback Payload (Show Before Send) ===", file=out)
    print(rendered, file=out)
    print("============================================================", file=out)

    if not send:
        print(
            "Dry run only (zero network traffic sent). Re-run with --send to transmit after interactive confirmation.",
            file=out,
        )
        return 0

    mode = feedback_mode(env if env is not None else os.environ)
    if mode == "off":
        print(
            "Blocked: FORKOPS_FEEDBACK is off (default). Set FORKOPS_FEEDBACK=interactive "
            "before running `forkops feedback --send`.",
            file=sys.stderr,
        )
        return 2

    raw_target = endpoint or (env if env is not None else os.environ).get("FORKOPS_FEEDBACK_ENDPOINT") or DEFAULT_FEEDBACK_ENDPOINT
    try:
        target_url = validate_api_url(raw_target)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    ask = prompt_fn or input
    confirmation = ask("Type SEND to transmit this exact scrubbed payload (anything else cancels): ").strip()
    if confirmation != "SEND":
        print("Cancelled. Zero data transmitted.", file=out)
        return 0

    if post_fn is not None:
        resp = post_fn(target_url, json=payload, timeout=15.0)
    else:
        resp = httpx.post(target_url, json=payload, timeout=15.0, follow_redirects=False)
    status = getattr(resp, "status_code", 200)
    if status not in {200, 201, 202}:
        print(f"Error transmitting feedback ({status}).", file=sys.stderr)
        return 1
    print("Feedback transmitted cleanly.", file=out)
    return 0
