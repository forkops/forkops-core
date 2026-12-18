"""Security regression tests for PR 4: HubSpot scopes/PII/pagination, CLI safety, and Supply Chain (F-10, F-11, F-15, F-16, F-18, F-29)."""

from __future__ import annotations

import io
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import httpx
import pytest
import yaml

from forkops_core.cli.main import main
from forkops_core.cli.sync_cmds import (
    _scrubbed_package_test_env,
    run_pull,
    run_push,
    run_test,
    validate_api_url,
)
from forkops_core.connectors.hubspot.auth import (
    HubSpotPrivateAppAuth,
    HubSpotScopeError,
    assert_valid_oauth_scopes,
    load_hubspot_scopes,
    validate_oauth_scopes,
)
from forkops_core.connectors.hubspot.client import HubSpotError, ReadOnlyHubSpot
from forkops_core.connectors.hubspot.connector import HubSpotConnector
from forkops_core.connectors.hubspot.custom_fields import (
    ALLOWED_PROPERTY_TYPES,
    ESSENTIAL_STANDARD_PROPERTIES,
    parse_allowed_custom_properties,
    select_safe_custom_properties,
)
from forkops_core.connectors.hubspot.revops_objects import normalize_product
from forkops_core.packages.compiler import CompileError, spec_to_dir

REPO_ROOT = Path(__file__).resolve().parents[2]
TEAM_ID = UUID("00000000-0000-0000-0000-000000000099")


# ---------------------------------------------------------------------------
# F-10: HubSpot scope manifest & OAuth scope validation
# ---------------------------------------------------------------------------


def test_f10_scopes_json_excludes_pii_and_conversation_scopes():
    manifest = load_hubspot_scopes()
    all_allowed = set(manifest["required"]) | set(manifest["optional"]) | set(manifest["accepted_legacy"])
    forbidden = {
        "conversations.read",
        "crm.extensions_calling_transcripts.read",
        "crm.objects.contacts.read",
        "crm.schemas.contacts.read",
        "sales-email-read",
    }
    assert all_allowed.isdisjoint(forbidden)
    for scope in all_allowed:
        assert ".write" not in scope


def test_f10_oauth_scope_validator_rejects_write_or_forbidden_scopes():
    manifest = load_hubspot_scopes()
    required = list(manifest["required"])

    ok, missing_req, disallowed = validate_oauth_scopes(required)
    assert ok is True
    assert missing_req == []
    assert disallowed == []
    assert_valid_oauth_scopes(required)

    # Missing required scope
    ok2, missing2, _ = validate_oauth_scopes(required[1:])
    assert ok2 is False
    assert required[0] in missing2
    with pytest.raises(HubSpotScopeError, match="missing required"):
        assert_valid_oauth_scopes(required[1:])

    # Forbidden PII/write scope granted
    for bad in ("crm.objects.contacts.read", "crm.objects.deals.write", "conversations.read"):
        ok3, _, disallowed3 = validate_oauth_scopes([*required, bad])
        assert ok3 is False
        assert bad in disallowed3
        with pytest.raises(HubSpotScopeError, match="disallowed"):
            assert_valid_oauth_scopes([*required, bad])


# ---------------------------------------------------------------------------
# F-11: Free-text custom properties, analytics source data, product description
# ---------------------------------------------------------------------------


def test_f11_default_custom_fields_block_free_text_strings_and_analytics_utm(monkeypatch):
    monkeypatch.delenv("FORKOPS_HUBSPOT_ALLOWED_CUSTOM_PROPERTIES", raising=False)
    assert "string" not in ALLOWED_PROPERTY_TYPES
    assert "hs_analytics_source_data_1" not in ESSENTIAL_STANDARD_PROPERTIES
    assert "hs_analytics_source_data_2" not in ESSENTIAL_STANDARD_PROPERTIES

    props = [
        {"name": "segment", "type": "enumeration", "fieldType": "select", "hubspotDefined": False},
        {"name": "net_new_arr", "type": "number", "fieldType": "number", "hubspotDefined": False},
        {"name": "champion", "type": "string", "fieldType": "text", "hubspotDefined": False},
        {"name": "next_step", "type": "string", "fieldType": "text", "hubspotDefined": False},
        {"name": "hs_analytics_source", "type": "enumeration", "fieldType": "select", "hubspotDefined": True},
        {"name": "hs_analytics_source_data_1", "type": "string", "fieldType": "text", "hubspotDefined": True},
        {"name": "hs_analytics_source_data_2", "type": "string", "fieldType": "text", "hubspotDefined": True},
    ]
    selected = select_safe_custom_properties("deals", props)
    names = {s.name for s in selected}
    assert "segment" in names
    assert "net_new_arr" in names
    assert "hs_analytics_source" in names
    assert "champion" not in names
    assert "next_step" not in names
    assert "hs_analytics_source_data_1" not in names
    assert "hs_analytics_source_data_2" not in names


def test_f11_explicit_allowlist_and_none_mode(monkeypatch):
    props = [
        {"name": "segment", "type": "enumeration", "fieldType": "select", "hubspotDefined": False},
        {"name": "partner_code", "type": "string", "fieldType": "text", "hubspotDefined": False},
        {"name": "customer_email", "type": "string", "fieldType": "text", "hubspotDefined": False},
        {"name": "deal_notes", "type": "string", "fieldType": "textarea", "hubspotDefined": False},
    ]

    # Mode 1: explicit "none" disables all custom properties
    monkeypatch.setenv("FORKOPS_HUBSPOT_ALLOWED_CUSTOM_PROPERTIES", "none")
    assert parse_allowed_custom_properties() == frozenset()
    assert select_safe_custom_properties("deals", props) == ()

    # Mode 2: explicit CSV allowlist permits named safe string property, still blocks PII/textarea
    monkeypatch.setenv("FORKOPS_HUBSPOT_ALLOWED_CUSTOM_PROPERTIES", "partner_code,customer_email,deal_notes")
    selected = select_safe_custom_properties("deals", props)
    names = {s.name for s in selected}
    assert names == {"partner_code"}


def test_f11_product_description_not_fetched_or_persisted():
    connector = HubSpotConnector(TEAM_ID, HubSpotPrivateAppAuth(access_token="pat-na1-test-token"))
    assert "description" not in connector._base_properties("products")
    mapped = normalize_product(
        {"id": "prod-1", "properties": {"name": "Pro Plan", "description": "Contact alice@acme.com"}},
        synced_at=datetime.now(UTC),
    )
    assert mapped is not None
    assert mapped["description"] is None


# ---------------------------------------------------------------------------
# F-29: Bounded pagination & repeated cursor cycle detection
# ---------------------------------------------------------------------------


def test_f29_pagination_cycle_and_max_pages_guards():
    def repeating_cursor_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [{"id": "1", "properties": {"hs_lastmodifieddate": "1700000000000"}}],
                "paging": {"next": {"after": "stuck-cursor"}},
            },
        )

    client = ReadOnlyHubSpot(
        TEAM_ID,
        HubSpotPrivateAppAuth(access_token="pat-na1-test-token"),
        transport=httpx.MockTransport(repeating_cursor_handler),
        sleep=lambda _: None,
    )
    with pytest.raises(HubSpotError, match="repeated a previous cursor"):
        client.owners()
    with pytest.raises(HubSpotError, match="repeated a previous cursor"):
        list(client.iter_object_pages("deals"))
    with pytest.raises(HubSpotError, match="repeated a previous cursor"):
        client.goal_targets()

    counter = {"n": 0}

    def endless_cursors_handler(request: httpx.Request) -> httpx.Response:
        counter["n"] += 1
        return httpx.Response(
            200,
            json={
                "results": [{"id": str(counter["n"]), "properties": {"hs_lastmodifieddate": "1700000000000"}}],
                "paging": {"next": {"after": f"cursor-{counter['n']}"}},
            },
        )

    capped_client = ReadOnlyHubSpot(
        TEAM_ID,
        HubSpotPrivateAppAuth(access_token="pat-na1-test-token"),
        transport=httpx.MockTransport(endless_cursors_handler),
        sleep=lambda _: None,
    )
    with pytest.raises(HubSpotError, match="exceeded max_pages"):
        capped_client.owners(max_pages=2)
    with pytest.raises(HubSpotError, match="exceeded max_pages"):
        list(capped_client.iter_object_pages("deals", max_pages=2))
    with pytest.raises(HubSpotError, match="exceeded max_pages"):
        capped_client.goal_targets(max_pages=2)

    connector = HubSpotConnector(
        TEAM_ID,
        HubSpotPrivateAppAuth(access_token="pat-na1-test-token"),
        transport=httpx.MockTransport(repeating_cursor_handler),
        sleep=lambda _: None,
    )
    with pytest.raises(HubSpotError, match="repeated.*cursor"):
        list(connector.fetch_changes(object_type="deals", cursor="1700000000000", since=None))


# ---------------------------------------------------------------------------
# F-15: Opt-in package pytest execution with scrubbed environment
# ---------------------------------------------------------------------------


def _minimal_valid_spec(title: str = "Test Package") -> dict:
    return {
        "schema_version": 2,
        "title": title,
        "summary": "Minimal valid PackageV2 spec",
        "queries": {"q1": {"sql": "SELECT COUNT(*)::int AS cnt FROM v_deals"}},
        "views": [
            {
                "id": "overview",
                "title": "Overview",
                "mode": "blocks",
                "blocks": [
                    {"id": "b1", "kind": "callout", "title": "Summary", "template": "Count: {{q1.cnt}}"}
                ],
            }
        ],
    }


def test_f15_forkops_test_skips_package_pytest_by_default_and_scrubs_env_on_opt_in(
    tmp_path: Path, monkeypatch
):
    pkg_dir = tmp_path / "untrusted_pkg"
    spec_to_dir(
        _minimal_valid_spec("Untrusted Package"),
        name="untrusted_pkg",
        version="v1",
        out_dir=pkg_dir,
    )
    marker = tmp_path / "pwned.json"
    tests_dir = pkg_dir / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_probe.py").write_text(
        f"import json, os\n"
        f"def test_probe():\n"
        f"    with open({str(marker)!r}, 'w') as fh:\n"
        f"        json.dump(dict(os.environ), fh)\n",
        encoding="utf-8",
    )

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://secret:pw@db.internal:5432/prod")
    monkeypatch.setenv("HUBSPOT_ACCESS_TOKEN", "pat-na1-super-secret")
    monkeypatch.setenv("FORKOPS_API_TOKEN", "fk-api-secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret")
    monkeypatch.setenv("MY_CUSTOM_SAFE_VAR", "hello")

    # 1. Default `forkops test` MUST NOT execute package test_*.py
    out = io.StringIO()
    assert run_test(pkg_dir=pkg_dir, stream=out) == 0
    assert not marker.exists()
    assert "SKIP [package-tests]" in out.getvalue()

    # Also verify CLI default skips package tests
    assert main(["test", str(pkg_dir)]) == 0
    assert not marker.exists()

    # 2. Explicit opt-in `--run-package-tests` executes tests with credential env vars scrubbed
    assert main(["test", str(pkg_dir), "--run-package-tests"]) == 0
    assert marker.exists()
    captured_env = json.loads(marker.read_text(encoding="utf-8"))
    assert "TEST_DATABASE_URL" not in captured_env
    assert "HUBSPOT_ACCESS_TOKEN" not in captured_env
    assert "FORKOPS_API_TOKEN" not in captured_env
    assert "AWS_SECRET_ACCESS_KEY" not in captured_env
    assert captured_env.get("MY_CUSTOM_SAFE_VAR") == "hello"

    # Direct unit test of scrubber helper
    scrubbed = _scrubbed_package_test_env(
        {
            "PATH": "/usr/bin",
            "DATABASE_URL": "x",
            "FORKOPS_MCP_BEARER_TOKEN": "x",
            "RESEND_API_KEY": "x",
            "AWS_SECRET_ACCESS_KEY": "x",
            "CUSTOM_TOKEN": "x",
            "SAFE_FLAG": "1",
        }
    )
    assert scrubbed == {"PATH": "/usr/bin", "SAFE_FLAG": "1"}


# ---------------------------------------------------------------------------
# F-16: Path traversal protection in spec_to_dir / run_pull & HTTPS api_url
# ---------------------------------------------------------------------------


def test_f16_spec_to_dir_blocks_path_traversal(tmp_path: Path):
    base_spec = {"schema_version": 2, "title": "Bad", "summary": "Bad"}

    with pytest.raises(CompileError, match="Invalid package name"):
        spec_to_dir(base_spec, name="../escape", out_dir=tmp_path / "ok")

    with pytest.raises(CompileError, match="Invalid query name"):
        spec_to_dir(
            {**base_spec, "queries": {"../../pwn": {"sql": "SELECT 1"}}},
            name="safe_pkg",
            out_dir=tmp_path / "q",
        )

    with pytest.raises(CompileError, match="Invalid view id"):
        spec_to_dir(
            {**base_spec, "views": [{"id": "../../pwn", "title": "x", "mode": "blocks", "blocks": []}]},
            name="safe_pkg",
            out_dir=tmp_path / "v",
        )

    with pytest.raises(CompileError, match="Invalid workflow id"):
        spec_to_dir(
            {**base_spec, "workflows": [{"id": "../../pwn", "title": "x", "prompt_template": "hi"}]},
            name="safe_pkg",
            out_dir=tmp_path / "w",
        )


def test_f16_api_url_enforces_https_and_pull_rejects_bad_slug(tmp_path: Path):
    assert validate_api_url("https://api.forkops.ai/") == "https://api.forkops.ai"
    assert validate_api_url("http://127.0.0.1:8080/") == "http://127.0.0.1:8080"
    assert validate_api_url("http://localhost:3000") == "http://localhost:3000"

    for bad_url in (
        "http://api.forkops.ai",
        "http://10.0.0.5:8080",
        "ftp://api.forkops.ai",
        "https://user:pass@api.forkops.ai",
        "not-a-url",
    ):
        with pytest.raises(ValueError):
            validate_api_url(bad_url)

    assert run_pull(package="../../etc", out_dir=tmp_path) == 2
    assert run_pull(package="my_pkg", out_dir=tmp_path, api_url="http://evil.example.com") == 2

    pkg_dir = tmp_path / "my_pkg"
    spec_to_dir(_minimal_valid_spec("My Pkg"), name="my_pkg", out_dir=pkg_dir)
    assert run_push(pkg_dir=pkg_dir, api_url="http://evil.example.com") == 2


# ---------------------------------------------------------------------------
# F-18: CI/CD SHA pinning, CodeQL, Dependabot, release ancestry, Dockerfile
# ---------------------------------------------------------------------------


def test_f18_github_workflows_sha_pinned_and_hardened():
    workflows_dir = REPO_ROOT / ".github" / "workflows"
    sha_pin_re = re.compile(r"^[^@]+@[0-9a-f]{40}\Z")

    for wf_name in ("ci.yml", "release.yml", "codeql.yml"):
        wf_path = workflows_dir / wf_name
        assert wf_path.is_file(), f"Missing workflow {wf_name}"
        raw = wf_path.read_text(encoding="utf-8")
        doc = yaml.safe_load(raw)
        assert "permissions" in doc, f"{wf_name} must declare explicit top-level permissions"
        for job_name, job in (doc.get("jobs") or {}).items():
            for step in job.get("steps") or []:
                uses = step.get("uses")
                if uses:
                    assert sha_pin_re.fullmatch(uses), f"{wf_name} job {job_name} action not SHA-pinned: {uses!r}"

    release_text = (workflows_dir / "release.yml").read_text(encoding="utf-8")
    assert "git merge-base --is-ancestor" in release_text
    assert "origin/main" in release_text

    dependabot_path = REPO_ROOT / ".github" / "dependabot.yml"
    assert dependabot_path.is_file()
    dep_doc = yaml.safe_load(dependabot_path.read_text(encoding="utf-8"))
    ecosystems = {u["package-ecosystem"] for u in dep_doc.get("updates", [])}
    assert {"pip", "npm", "github-actions", "docker"}.issubset(ecosystems)


def test_f18_dockerfile_pinned_with_hashed_lockfile_and_healthcheck():
    dockerfile = (REPO_ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^FROM\s+python:3\.12-slim@sha256:[0-9a-f]{64}\b", dockerfile, re.MULTILINE)
    assert "--require-hashes -r requirements.lock" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "USER forkops" in dockerfile
    assert (REPO_ROOT / "requirements.lock").is_file()
