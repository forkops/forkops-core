"""Unit tests for the 4 Driver Protocols and concrete v1 local/file/SMTP/Resend drivers."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from uuid import UUID

import httpx
import pytest

from forkops_core.auth import DemoReadOnlyAuthProvider, LocalSingleTenantAuthProvider
from forkops_core.goals import (
    FileGoalsProvider,
    GoalValidationError,
    HubSpotNativeGoalsProvider,
    RuntimeGoalsProvider,
    normalize_goal_amount,
    parse_goals_csv,
    parse_goals_yaml,
)
from forkops_core.notifications import ResendAdapter, SmtpAdapter, validate_checkin_url
from forkops_core.protocols import (
    AuthScopeProvider,
    GoalsProvider,
    NotificationChannelAdapter,
    NotificationDraft,
)


def _sample_draft(
    *,
    recipient: str = "maya@fairharbor.example",
    checkin_url: str = "https://claude.ai/chat/12345678-abcd-efgh",
) -> NotificationDraft:
    return NotificationDraft(
        node_key="ent_west",
        display_name="Maya Chen",
        recipient_address=recipient,
        channel="email",
        notification_kind="due_soon",
        checkin_url=checkin_url,
        is_thread_linked=True,
        subject="Weekly forecast check-in due Thu 5 PM CT",
        text_body="Hi Maya, please submit your FY27 Q4 call.",
        html_body="<p>Hi Maya, please submit your FY27 Q4 call.</p>",
    )


def test_runtime_checkable_protocols():
    assert isinstance(LocalSingleTenantAuthProvider(), AuthScopeProvider)
    assert isinstance(DemoReadOnlyAuthProvider(), AuthScopeProvider)
    assert isinstance(RuntimeGoalsProvider(None), GoalsProvider)  # type: ignore[arg-type]
    assert isinstance(HubSpotNativeGoalsProvider(None), GoalsProvider)  # type: ignore[arg-type]
    assert isinstance(FileGoalsProvider("goals.yaml"), GoalsProvider)
    assert isinstance(SmtpAdapter(), NotificationChannelAdapter)
    assert isinstance(ResendAdapter(), NotificationChannelAdapter)


def test_local_auth_role_simulation_and_demo_readonly():
    provider = LocalSingleTenantAuthProvider(
        env={
            "FORKOPS_TEAM_ID": "00000000-0000-0000-0000-000000000099",
            "FORKOPS_SIMULATE_ROLE": "member",
            "FORKOPS_SIMULATE_EMAIL": "Maya@Co.Test",
            "FORKOPS_SIMULATE_SCOPE_PIPELINE": "pipe_ent",
        }
    )
    actor = provider.resolve_actor(transport="stdio")
    assert actor.team_id == UUID("00000000-0000-0000-0000-000000000099")
    assert actor.actor_role == "member"
    assert actor.actor_email == "maya@co.test"
    assert actor.row_scope == {"pipeline_id": "pipe_ent"}
    assert provider.check_capability(actor, "run") == (True, None)
    assert provider.check_capability(actor, "publish")[0] is False
    assert provider.check_package_access(None, actor, "sales_analytics", require_owner=True).allowed is False

    demo = DemoReadOnlyAuthProvider()
    demo_actor = demo.resolve_actor()
    assert demo_actor.is_demo is True
    assert demo_actor.actor_role == "viewer"
    assert demo.check_capability(demo_actor, "run") == (True, None)
    assert demo.check_capability(demo_actor, "draft")[0] is False
    with pytest.raises(ValueError, match="read-only|write"):
        with demo.open_writer(demo_actor):
            pass


def test_goal_amount_normalization_and_file_provider(tmp_path: Path):
    assert str(normalize_goal_amount("250000.0000")) == "250000"
    assert str(normalize_goal_amount(Decimal("650000.2500"))) == "650000.25"
    assert str(normalize_goal_amount("0.0000", allow_zero=True)) == "0"
    with pytest.raises(GoalValidationError, match="positive value under 100 trillion"):
        normalize_goal_amount("0.0000")
    with pytest.raises(GoalValidationError, match="positive value under 100 trillion"):
        normalize_goal_amount("-50")
    with pytest.raises(GoalValidationError, match="four decimal places"):
        normalize_goal_amount("100.12345")
    with pytest.raises(GoalValidationError):
        normalize_goal_amount(True)

    yaml_text = """
goals:
  - period: FY27 Q4
    dimension_type: team
    amount: 650000.0000
  - period: FY27 Q4
    rep_email: maya@fairharbor.example
    amount: 250000
    pipeline_id: default
"""
    yaml_rows = parse_goals_yaml(yaml_text)
    assert len(yaml_rows) == 2
    assert yaml_rows[0].dimension_type == "team"
    assert str(yaml_rows[0].amount) == "650000"
    assert yaml_rows[1].pipeline_id == "default"

    csv_text = "period,dimension_type,dimension_value,metric,amount\nFY27 Q4,rep,sam@fairharbor.example,closed_won,220000.5000\n"
    csv_rows = parse_goals_csv(csv_text)
    assert len(csv_rows) == 1
    assert str(csv_rows[0].amount) == "220000.5"

    goals_file = tmp_path / "goals.yaml"
    goals_file.write_text(yaml_text, encoding="utf-8")
    fp = FileGoalsProvider(goals_file)
    batch = fp.load_goals(UUID(int=1), period="FY27 Q4")
    assert len(batch.rows) == 2
    assert batch.source == "file"


def test_resend_and_smtp_adapters_offline():
    # Reject non-Claude check-in URLs fail-closed
    with pytest.raises(ValueError, match="claude.ai"):
        validate_checkin_url("https://evil.example.com/phish")

    # Unconfigured adapters skip safely
    assert ResendAdapter(env={}).send(_sample_draft()).status == "skipped_unconfigured"
    assert SmtpAdapter(env={}).send(_sample_draft()).status == "skipped_unconfigured"

    # Configured Resend adapter with mock transport
    captured: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        captured.append(req)
        return httpx.Response(200, json={"id": "re_msg_123"})

    resend = ResendAdapter(
        env={"RESEND_API_KEY": "re_test_key", "FORKOPS_EMAIL_FROM": "alerts@forkops.example"},
        transport=httpx.MockTransport(handler),
    )
    assert resend.is_configured() is True
    res = resend.send(_sample_draft())
    assert res.status == "sent"
    assert res.provider_message_id == "re_msg_123"
    assert len(captured) == 1
    assert captured[0].headers["authorization"] == "Bearer re_test_key"

    # Configured SMTP adapter with injectable fake server
    sent_messages: list[object] = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=10.0):
            self.host = host
            self.port = port
            self.started_tls = False
            self.logged_in = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self, context=None):
            self.started_tls = True

        def login(self, user, pwd):
            self.logged_in = (user == "smtp_user" and pwd == "smtp_pass")

        def send_message(self, msg):
            sent_messages.append(msg)

    smtp = SmtpAdapter(
        env={
            "FORKOPS_SMTP_HOST": "smtp.example.com",
            "FORKOPS_SMTP_PORT": "587",
            "FORKOPS_SMTP_USER": "smtp_user",
            "FORKOPS_SMTP_PASSWORD": "smtp_pass",
            "FORKOPS_EMAIL_FROM": "alerts@forkops.example",
        },
        smtp_factory=FakeSMTP,
    )
    assert smtp.is_configured() is True
    smtp_res = smtp.send(_sample_draft())
    assert smtp_res.status == "sent"
    assert len(sent_messages) == 1
