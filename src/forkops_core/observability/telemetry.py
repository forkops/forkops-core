"""Auditable, default-off feedback posture (`FORKOPS_FEEDBACK=off`).

Self-hosted ForkOps Core instances perform ZERO background telemetry or outbound
feedback transmissions by default. Feedback only activates when explicitly enabled
and approved by a human ("Show Before Send").
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Literal

FeedbackMode = Literal["off", "interactive"]
DEFAULT_FEEDBACK_MODE: FeedbackMode = "off"
FEEDBACK_ENV_VAR = "FORKOPS_FEEDBACK"


def feedback_mode(env: Mapping[str, str] | None = None) -> FeedbackMode:
    environ = os.environ if env is None else env
    raw = str(environ.get(FEEDBACK_ENV_VAR, DEFAULT_FEEDBACK_MODE) or DEFAULT_FEEDBACK_MODE).strip().lower()
    if raw in {"interactive", "opt_in", "on", "true", "1"}:
        return "interactive"
    return "off"


def feedback_enabled(env: Mapping[str, str] | None = None) -> bool:
    return feedback_mode(env) != "off"
