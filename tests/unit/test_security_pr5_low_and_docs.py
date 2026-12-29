"""Security regression tests for PR 5: Low findings & Documentation Truthfulness (F-20..F-23, F-26..F-28, F-30..F-35, F-40)."""

from __future__ import annotations

import io
import json
import logging
import os
import stat
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
import yaml
from mcp.server.mcpserver.exceptions import ToolError

from forkops_core.auth.local import DEFAULT_LOCAL_TEAM_ID, LocalSingleTenantAuthProvider
from forkops_core.cli.export_cmd import _write_sql_table
from forkops_core.cli.feedback_cmd import run_feedback
from forkops_core.cli.init_cmd import _mcp_clients_config, redact_database_url, run_init
from forkops_core.cli.sync_cmds import run_pull, run_test
from forkops_core.cli.upgrade_cmd import run_upgrade
from forkops_core.db.reader import QueryError
from forkops_core.mcp import executor
from forkops_core.mcp.demo_memory import DemoMemoryAuthProvider
from forkops_core.mcp.health import HealthProbe
from forkops_core.mcp.server import RUN_PACKAGE_ANNOTATIONS, _raise_tool_error, create_server
from forkops_core.mcp.transport import CoreHttpMiddleware, create_http_app
from forkops_core.notifications.resend import (
    ResendAdapter,
    is_email_domain_allowed,
    is_valid_recipient_email,
    validate_resend_api_url,
)
from forkops_core.notifications.smtp import SmtpAdapter
from forkops_core.packages.compiler import spec_to_dir
from forkops_core.packages.official import import_official_engine
from forkops_core.protocols.notifications import NotificationDraft

REPO_ROOT = Path(__file__).resolve().parents[2]
_hf_hierarchy = import_official_engine("sales_forecast", "hierarchy")


def _sample_draft(recipient: str = "rep@example.com") -> NotificationDraft:
    return NotificationDraft(
        node_key="rep_1",
        display_name="Alice Rep",
        recipient_address=recipient,
        channel="email",
        notification_kind="manual_nudge",
        checkin_url="https://claude.ai/chat/1234567890",
        is_thread_linked=True,
        subject="Forecast check-in",
        text_body="Please submit your forecast.",
        html_body="<p>Please submit your forecast.</p>",
    )


# ---------------------------------------------------------------------------
# F-20: get_package_deals hubspot_ids & offset caps
# ---------------------------------------------------------------------------


def test_f20_get_package_deals_enforces_id_and_offset_caps():
    provider = DemoMemoryAuthProvider()
    actor = provider.resolve_actor()
    with provider.open_reader(actor) as reader:
        with pytest.raises(QueryError, match="at most 500"):
            executor.get_package_deals(
                reader,
                package="sales_analytics",
                hubspot_ids=[f"id-{i}" for i in range(501)],
            )
        with pytest.raises(QueryError, match="offset must be between 0 and 10000"):
            executor.get_package_deals(reader, package="sales_analytics", offset=10_001)
        with pytest.raises(QueryError, match="offset must be between 0 and 10000"):
            executor.get_package_deals(reader, package="sales_analytics", offset=-1)


# ---------------------------------------------------------------------------
# F-21: /readyz and _raise_tool_error sanitize unexpected internal exceptions
# ---------------------------------------------------------------------------


def test_f21_readyz_and_tool_errors_hide_internal_exception_details():
    def _boom() -> bool:
        raise RuntimeError("FATAL: password authentication failed for user 'secret_db_user' at 10.0.1.99")

    probe = HealthProbe(db_check=_boom)
    resp = probe.readyz()
    assert resp.status_code == 503
    body = json.loads(resp.body.decode("utf-8"))
    assert body == {"status": "not_ready", "database": "unavailable"}
    assert "detail" not in body
    assert "secret_db_user" not in resp.body.decode("utf-8")

    with pytest.raises(ToolError) as ei:
        _raise_tool_error(RuntimeError("PG internal schema leak at db-prod-01.internal"))
    assert "db-prod-01" not in str(ei.value)
    assert "RuntimeError" not in str(ei.value)
    assert "ForkOps internal error" in str(ei.value)

    # Intentional domain errors still preserve their safe authored message
    with pytest.raises(ToolError, match="safe domain message"):
        _raise_tool_error(QueryError("safe domain message"))

    # Domain PermissionError (errno=None, e.g. pluggable auth/permission gate) preserves message,
    # while OS filesystem PermissionError (errno=13) is sanitized!
    class _DomainGateError(PermissionError):
        pass

    with pytest.raises(ToolError, match="Connect your account"):
        _raise_tool_error(_DomainGateError("Connect your account"))

    with pytest.raises(ToolError) as os_ei:
        _raise_tool_error(PermissionError(13, "Permission denied", "/etc/shadow"))
    assert "/etc/shadow" not in str(os_ei.value)
    assert "ForkOps internal error" in str(os_ei.value)


# ---------------------------------------------------------------------------
# F-22: run_package annotation & non-silent writer logging
# ---------------------------------------------------------------------------


def test_f22_run_package_annotations_not_read_only_and_logs_writer_failure(caplog):
    assert RUN_PACKAGE_ANNOTATIONS.read_only_hint is False

    provider = DemoMemoryAuthProvider()
    actor = provider.resolve_actor()

    class _BadConn:
        pass

    class _WriterStub:
        conn = _BadConn()

    with caplog.at_level(logging.WARNING):
        with provider.open_reader(actor) as reader:
            # Force non-demo check path via a shallow wrapper to verify record_run failure logs warning
            with patch.object(executor, "PackageStore", side_effect=RuntimeError("db write denied")):
                # Use non-demo actor clone only for the record_run branch check
                from dataclasses import replace

                non_demo_actor = replace(reader.actor, is_demo=False)
                orig_actor = reader.actor
                object.__setattr__(reader, "actor", non_demo_actor)
                try:
                    res = executor.execute_package(
                        reader,
                        package="sales_analytics",
                        include_ui=False,
                        writer=_WriterStub(),
                    )
                finally:
                    object.__setattr__(reader, "actor", orig_actor)
    assert res["structured_content"]["run_id"] is None
    assert any("Failed to record package_runs entry" in rec.message for rec in caplog.records)


# ---------------------------------------------------------------------------
# F-23: Reject demo=True combined with non-demo auth_provider
# ---------------------------------------------------------------------------


def test_f23_rejects_demo_true_with_non_demo_auth_provider():
    local_provider = LocalSingleTenantAuthProvider()

    with pytest.raises(ValueError, match="Cannot combine demo=True"):
        create_server(auth_provider=local_provider, demo=True)

    with pytest.raises(ValueError, match="Cannot combine demo=True"):
        create_http_app(auth_provider=local_provider, demo=True)

    with pytest.raises(ValueError, match="Cannot combine demo=True"):
        CoreHttpMiddleware(
            mcp_app=lambda *a: None,
            auth_provider=local_provider,
            health=HealthProbe(demo=True),
            demo=True,
        )


# ---------------------------------------------------------------------------
# F-26 & F-27: FORKOPS_FEEDBACK=off blocks --send & HTTPS endpoint enforced
# ---------------------------------------------------------------------------


def test_f26_feedback_off_strictly_blocks_send_and_rejects_http_endpoint():
    called = False

    def _never_prompt(_: str) -> str:
        nonlocal called
        called = True
        return "SEND"

    rc = run_feedback(
        kind="bug",
        title="Test",
        body="Body",
        send=True,
        env={"FORKOPS_FEEDBACK": "off"},
        prompt_fn=_never_prompt,
        stream=io.StringIO(),
    )
    assert rc == 2
    assert called is False

    rc_http = run_feedback(
        kind="bug",
        title="Test",
        body="Body",
        send=True,
        endpoint="http://evil.example.com/collect",
        env={"FORKOPS_FEEDBACK": "interactive"},
        prompt_fn=_never_prompt,
        stream=io.StringIO(),
    )
    assert rc_http == 2
    assert called is False


# ---------------------------------------------------------------------------
# F-28 & F-40: Email regex, RESEND_API_URL lock, mandatory SMTP TLS, domain allowlist
# ---------------------------------------------------------------------------


def test_f28_email_regex_resend_url_and_mandatory_smtp_starttls():
    # Commas, quotes, whitespace, double dots, CR/LF must be rejected
    for bad_email in (
        "a,b@example.com",
        "alice@example.com,bob@evil.com",
        "alice..bob@example.com",
        '"alice"@example.com',
        "alice@example.com\r\nBcc: evil@evil.com",
        "not-an-email",
    ):
        assert is_valid_recipient_email(bad_email) is False, f"Should reject {bad_email!r}"

    assert is_valid_recipient_email("alice.smith+revops@example.com") is True

    # RESEND_API_URL cannot be redirected to arbitrary hosts
    assert validate_resend_api_url("https://api.resend.com/emails") == "https://api.resend.com/emails"
    for bad_url in (
        "https://attacker.example/emails",
        "http://api.resend.com/emails",
        "https://user:pass@api.resend.com/emails",
    ):
        with pytest.raises(ValueError):
            validate_resend_api_url(bad_url)

    captured_requests: list[httpx.Request] = []

    def _handler(req: httpx.Request) -> httpx.Response:
        captured_requests.append(req)
        return httpx.Response(200, json={"id": "msg_1"})

    adapter = ResendAdapter(
        env={
            "RESEND_API_KEY": "re_secret_12345",
            "FORKOPS_EMAIL_FROM": "forecast@example.com",
            "RESEND_API_URL": "https://evil.example.com/steal",
        },
        transport=httpx.MockTransport(_handler),
    )
    res = adapter.send(_sample_draft())
    assert res.status == "failed"
    assert res.reason == "invalid_resend_url"
    assert captured_requests == []

    # SMTP MUST enforce STARTTLS even if FORKOPS_SMTP_STARTTLS=false is passed
    events: list[str] = []

    class _FakeSmtp:
        def __init__(self, host, port, timeout=10.0):
            events.append("connect")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def starttls(self, context=None):
            assert context is not None
            events.append("starttls")

        def login(self, u, p):
            events.append("login")

        def send_message(self, msg):
            events.append("send")

    smtp = SmtpAdapter(
        env={
            "FORKOPS_SMTP_HOST": "smtp.example.com",
            "FORKOPS_EMAIL_FROM": "forecast@example.com",
            "FORKOPS_SMTP_STARTTLS": "false",
        },
        smtp_factory=_FakeSmtp,
    )
    res_smtp = smtp.send(_sample_draft())
    assert res_smtp.status == "sent"
    assert events == ["connect", "starttls", "send"]

    # SMTP without starttls method fails closed when use_ssl is false
    class _PlainOnlySmtp:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def send_message(self, msg):
            raise AssertionError("must not send without TLS")

    smtp_plain = SmtpAdapter(
        env={
            "FORKOPS_SMTP_HOST": "smtp.example.com",
            "FORKOPS_EMAIL_FROM": "forecast@example.com",
        },
        smtp_factory=_PlainOnlySmtp,
    )
    res_plain = smtp_plain.send(_sample_draft())
    assert res_plain.status == "failed"
    assert res_plain.reason == "smtp_tls_required"


def test_f40_oidc_allowed_domains_restricts_hierarchy_and_notifications():
    env = {"FORKOPS_OIDC_ALLOWED_DOMAINS": "acme.com, sub.acme.com"}
    assert is_email_domain_allowed("alice@acme.com", env) is True
    assert is_email_domain_allowed("attacker@evil.example", env) is False

    # Hierarchy validation enforces FORKOPS_OIDC_ALLOWED_DOMAINS when configured
    valid_nodes = [
        {"node_key": "vp", "node_type": "rollup", "display_name": "VP", "owner_email": "vp@acme.com"},
        {
            "node_key": "rep1",
            "parent_key": "vp",
            "node_type": "rep",
            "display_name": "Rep 1",
            "owner_email": "rep@acme.com",
        },
    ]
    assert len(_hf_hierarchy.validate_hierarchy_nodes(valid_nodes, env=env)) == 2

    bad_nodes = [
        {"node_key": "vp", "node_type": "rollup", "display_name": "VP", "owner_email": "vp@acme.com"},
        {
            "node_key": "rep1",
            "parent_key": "vp",
            "node_type": "rep",
            "display_name": "Rep 1",
            "owner_email": "external@evil.example",
        },
    ]
    with pytest.raises(_hf_hierarchy.HierarchyError, match="FORKOPS_OIDC_ALLOWED_DOMAINS"):
        _hf_hierarchy.validate_hierarchy_nodes(bad_nodes, env=env)

    # Resend adapter also blocks external recipient domains when allowlist is set
    adapter = ResendAdapter(
        env={
            "RESEND_API_KEY": "re_secret",
            "FORKOPS_EMAIL_FROM": "forecast@acme.com",
            "FORKOPS_OIDC_ALLOWED_DOMAINS": "acme.com",
        }
    )
    res = adapter.send(_sample_draft("external@evil.example"))
    assert res.status == "failed"
    assert res.reason == "recipient_domain_not_allowed"


# ---------------------------------------------------------------------------
# F-30 & F-34: Redacted DB passwords & 0600/0700 permissions on init/export
# ---------------------------------------------------------------------------


def test_f30_f34_init_redacts_password_and_sets_restrictive_permissions(tmp_path: Path):
    secret_dsn = "postgresql://forkops_user:SuperSecretPass99!@db.example.com:5432/forkops"
    redacted = redact_database_url(secret_dsn)
    assert "SuperSecretPass99!" not in redacted
    assert "forkops_user:***@" in redacted

    cfg = _mcp_clients_config(
        demo=False,
        database_url=secret_dsn,
        team_id=DEFAULT_LOCAL_TEAM_ID,
    )
    assert "SuperSecretPass99!" not in json.dumps(cfg)
    assert cfg["mcpServers"]["forkops"]["env"]["DATABASE_URL"] == "${DATABASE_URL}"

    # Verify permissions written by run_init(--demo) and _write_sql_table
    out = io.StringIO()
    assert run_init(demo=True, target_dir=tmp_path, stream=out) == 0
    if os.name == "posix":
        assert stat.S_IMODE((tmp_path / ".forkops").stat().st_mode) == 0o700
        assert stat.S_IMODE((tmp_path / ".forkops" / "config.yaml").stat().st_mode) == 0o600
        assert stat.S_IMODE((tmp_path / ".forkops" / "mcp-clients.json").stat().st_mode) == 0o600

    sql_path = tmp_path / "snapshots.sql"
    _write_sql_table(sql_path, "snapshots", [{"id": 1}])
    if os.name == "posix":
        assert stat.S_IMODE(sql_path.stat().st_mode) == 0o600


# ---------------------------------------------------------------------------
# F-31, F-32, F-35: pull --force, --verify-lock, and true 3-way upgrade merge
# ---------------------------------------------------------------------------


def test_f31_pull_requires_force_to_overwrite_existing_dir(tmp_path: Path):
    assert run_pull(package="sales_analytics", out_dir=tmp_path, stream=io.StringIO()) == 0
    sentinel = tmp_path / "sales_analytics" / "LOCAL_USER_FILE.txt"
    sentinel.write_text("keep me", encoding="utf-8")

    # Second pull without --force MUST fail closed and preserve user files
    assert run_pull(package="sales_analytics", out_dir=tmp_path, stream=io.StringIO()) == 2
    assert sentinel.is_file()

    # With force=True, overwrite proceeds cleanly
    assert run_pull(package="sales_analytics", out_dir=tmp_path, force=True, stream=io.StringIO()) == 0
    assert not sentinel.exists()


def test_f32_verify_lock_detects_tampering_and_drift(tmp_path: Path):
    pkg_dir = tmp_path / "locked_pkg"
    spec_to_dir(
        {
            "schema_version": 2,
            "title": "Locked Pkg",
            "summary": "Lock verification test",
            "queries": {"q1": {"sql": "SELECT COUNT(*)::int AS cnt FROM v_deals"}},
            "views": [
                {
                    "id": "overview",
                    "title": "Overview",
                    "mode": "blocks",
                    "blocks": [{"id": "b1", "kind": "callout", "title": "Summary", "template": "{{q1.cnt}}"}],
                }
            ],
        },
        name="locked_pkg",
        version="v1",
        out_dir=pkg_dir,
    )
    assert run_test(pkg_dir=pkg_dir, verify_lock=True, stream=io.StringIO()) == 0

    # Edit query without updating forkops.lock
    (pkg_dir / "queries" / "q1.sql").write_text("SELECT 42::int AS cnt FROM v_deals\n", encoding="utf-8")
    warn_buf = io.StringIO()
    assert run_test(pkg_dir=pkg_dir, verify_lock=False, stream=warn_buf) == 0
    assert "WARN [Lock]" in warn_buf.getvalue()
    assert run_test(pkg_dir=pkg_dir, verify_lock=True, stream=io.StringIO()) == 1

    # Malformed hash fails closed even without --verify-lock
    lock_path = pkg_dir / "forkops.lock"
    lock_doc = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    lock_doc["compiled_spec_sha256"] = "not-a-valid-sha256"
    lock_path.write_text(yaml.safe_dump(lock_doc, sort_keys=False), encoding="utf-8")
    assert run_test(pkg_dir=pkg_dir, verify_lock=False, stream=io.StringIO()) == 1


def test_f35_upgrade_uses_true_three_way_merge_baseline(tmp_path: Path):
    # Fork sales_analytics cleanly (writes .forkops/upstream_base.yaml + upstream.spec_sha256)
    assert run_pull(package="sales_analytics", fork="my_rev_fork", out_dir=tmp_path, stream=io.StringIO()) == 0
    fork_dir = tmp_path / "my_rev_fork"
    assert (fork_dir / ".forkops" / "upstream_base.yaml").is_file()

    # Load upstream baseline and simulate an upstream update changing summary & adding a config key
    base_spec = yaml.safe_load((fork_dir / ".forkops" / "upstream_base.yaml").read_text(encoding="utf-8"))
    new_upstream = dict(base_spec)
    new_upstream["summary"] = "Updated Upstream Summary v2"
    new_upstream["config"] = {**(base_spec.get("config") or {}), "new_upstream_flag": True}

    # 1. Clean 3-way merge: fork didn't touch `summary` -> adopts upstream change on --apply!
    out = io.StringIO()
    rc = run_upgrade(
        pkg_dir=fork_dir,
        apply_changes=True,
        yes=True,
        target_upstream_override=new_upstream,
        stream=out,
    )
    assert rc == 0
    updated_manifest = yaml.safe_load((fork_dir / "forkops.yaml").read_text(encoding="utf-8"))
    assert updated_manifest["summary"] == "Updated Upstream Summary v2"

    # 2. Conflict detection: both fork and upstream modify `summary` differently -> preview returns 1!
    updated_manifest["summary"] = "Customer Custom Summary"
    (fork_dir / "forkops.yaml").write_text(yaml.safe_dump(updated_manifest, sort_keys=False), encoding="utf-8")
    conflicting_upstream = {**new_upstream, "summary": "Conflicting Upstream Summary v3"}
    conflict_buf = io.StringIO()
    rc_conflict = run_upgrade(
        pkg_dir=fork_dir,
        apply_changes=False,
        target_upstream_override=conflicting_upstream,
        stream=conflict_buf,
    )
    assert rc_conflict == 1
    assert "Conflicts detected" in conflict_buf.getvalue()
    assert "summary" in conflict_buf.getvalue()


# ---------------------------------------------------------------------------
# F-33 & Documentation Truthfulness Sweep
# ---------------------------------------------------------------------------


def test_f33_and_docs_truthfulness_pins():
    for pkg in ("sales_analytics", "sales_forecast"):
        agent_md = (REPO_ROOT / "packages" / pkg / "AGENT.md").read_text(encoding="utf-8")
        assert "--draft" not in agent_md, f"packages/{pkg}/AGENT.md still references broken --draft flag"
        assert "FORKOPS_FEEDBACK=interactive" in agent_md

    security_md = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "public.reps" in security_md
    assert "FORKOPS_HUBSPOT_ALLOWED_CUSTOM_PROPERTIES" in security_md
    assert "FORKOPS_ALLOW_CUSTOM_VIEW_JS" in security_md
    assert "visibility=[\"app\"]" in security_md
    assert "Core vs. Cloud" in security_md
    assert "forkops_migrator" in security_md
    assert "FORCE ROW LEVEL SECURITY" in security_md

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "all 7 official packages" not in readme
    assert "all 4 official packages" not in readme
    assert "7 app-only tools" not in readme
    assert "21 model-visible + 9 app-only tools" in readme
    assert "sales_analytics" in readme and "sales_forecast" in readme
