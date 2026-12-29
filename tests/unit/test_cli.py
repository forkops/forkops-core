"""Unit tests for the `forkops` CLI (`init`, `up`, `pull`, `test`, `push`, `upgrade`, `feedback`)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import yaml

from forkops_core.cli.feedback_cmd import build_scrubbed_feedback, run_feedback, scrub_text
from forkops_core.cli.main import main
from forkops_core.packages.compiler import spec_to_dir


def test_cli_init_demo_scaffolds_zero_docker_workspace(tmp_path: Path):
    rc = main(["init", "--demo", "--dir", str(tmp_path)])
    assert rc == 0

    cfg = yaml.safe_load((tmp_path / ".forkops" / "config.yaml").read_text(encoding="utf-8"))
    assert cfg["mode"] == "demo_memory"
    assert cfg["feedback"] == "off"
    assert cfg["database_configured"] is False

    mcp_cfg = json.loads((tmp_path / ".forkops" / "mcp-clients.json").read_text(encoding="utf-8"))
    entry = mcp_cfg["mcpServers"]["forkops"]
    assert entry["command"] == "forkops-mcp"
    assert entry["args"] == ["--demo"]
    assert entry["env"]["FORKOPS_FEEDBACK"] == "off"


def test_cli_up_write_only_scaffolds_docker_files(tmp_path: Path):
    rc = main(["up", "--write-only", "--dir", str(tmp_path)])
    assert rc == 0
    assert (tmp_path / "docker-compose.yml").is_file()
    assert (tmp_path / ".env.example").is_file()
    assert (tmp_path / "Dockerfile").is_file()
    assert "postgres:16-alpine" in (tmp_path / "docker-compose.yml").read_text(encoding="utf-8")
    assert "FORKOPS_FEEDBACK=off" in (tmp_path / ".env.example").read_text(encoding="utf-8")


def test_cli_pull_test_and_l3_push_blocked_locally(tmp_path: Path, capsys):
    # 1. Pull an official package (contains engine/*.py -> Tier L3)
    rc_pull = main(["pull", "sales_forecast", "--dir", str(tmp_path)])
    assert rc_pull == 0
    pulled_dir = tmp_path / "sales_forecast"
    assert (pulled_dir / "forkops.yaml").is_file()
    assert (pulled_dir / "engine" / "compute.py").is_file()

    # 2. `forkops test` runs 4-Gate Verify cleanly offline
    rc_test = main(["test", str(pulled_dir), "--no-pytest"])
    assert rc_test == 0

    # 3. `forkops push` on Tier L3 package MUST fail closed locally with exit code 2 BEFORE any network call!
    rc_push = main(["push", str(pulled_dir), "--api-url", "https://should-never-be-called.invalid"])
    assert rc_push == 2
    err = capsys.readouterr().err
    assert "L3" in err


def test_cli_upgrade_preview_on_l2_fork(tmp_path: Path):
    fork_dir = tmp_path / "my_forecast"
    spec_to_dir(
        {
            "schema_version": 2,
            "title": "My Forecast",
            "summary": "Custom L2 forecast fork",
            "extends": "sales_forecast@v1",
            "parent": "sales_forecast@v1",
            "queries": {
                "owner_deals": {
                    "sql": "SELECT owner_email, COUNT(*)::int AS cnt FROM v_deals GROUP BY 1",
                }
            },
            "views": [
                {
                    "id": "overview",
                    "title": "Overview",
                    "mode": "blocks",
                    "blocks": [
                        {"id": "b1", "kind": "bar", "dataset": "owner_deals", "x": "owner_email", "y": "cnt", "span": 12}
                    ],
                }
            ],
        },
        name="my_forecast",
        version="v1",
        out_dir=fork_dir,
    )

    assert main(["test", str(fork_dir), "--no-pytest"]) == 0
    assert main(["upgrade", str(fork_dir), "--preview"]) == 0


def test_cli_feedback_scrubber_and_show_before_send_gate():
    raw_text = (
        "Contact jane.doe@acme.com at https://app.hubspot.com/contacts/123 "
        "for $125,000 deal 550e8400-e29b-41d4-a716-446655440000 "
        "token pat-na1-supersecret123456 "
        "SELECT owner_email, amount FROM v_deals WHERE amount > 10000"
    )
    scrubbed = scrub_text(raw_text)
    assert "jane.doe@acme.com" not in scrubbed
    assert "https://app.hubspot.com" not in scrubbed
    assert "125,000" not in scrubbed
    assert "550e8400-e29b-41d4-a716-446655440000" not in scrubbed
    assert "pat-na1-supersecret123456" not in scrubbed
    assert "SELECT owner_email" not in scrubbed
    assert "[REDACTED_EMAIL]" in scrubbed
    assert "[REDACTED_URL]" in scrubbed
    assert "[REDACTED_AMOUNT]" in scrubbed
    assert "[REDACTED_UUID]" in scrubbed
    assert "[REDACTED_TOKEN]" in scrubbed
    assert "[REDACTED_SQL]" in scrubbed

    payload = build_scrubbed_feedback(kind="crm_quirk", title="Stage mismatch", body=raw_text, package="sales_analytics")
    assert payload["kind"] == "crm_quirk"
    assert "jane.doe@acme.com" not in json.dumps(payload)

    # 1. Dry-run (default send=False) transmits ZERO network traffic.
    posted: list[dict] = []
    buf = io.StringIO()
    rc_dry = run_feedback(
        kind="bug",
        title="Test dry run",
        body="See $50,000 bug for bob@corp.io",
        send=False,
        post_fn=lambda url, **kw: posted.append({"url": url, **kw}),
        stream=buf,
    )
    assert rc_dry == 0
    assert posted == []
    assert "[REDACTED_EMAIL]" in buf.getvalue()
    assert "[REDACTED_AMOUNT]" in buf.getvalue()

    # 2. --send with default FORKOPS_FEEDBACK=off fails closed (exit code 2, ZERO traffic).
    rc_off = run_feedback(
        kind="bug",
        title="Blocked when off",
        body="Body text",
        send=True,
        env={"FORKOPS_FEEDBACK": "off"},
        prompt_fn=lambda _: "SEND",
        post_fn=lambda url, **kw: posted.append({"url": url, **kw}),
        stream=io.StringIO(),
    )
    assert rc_off == 2
    assert posted == []

    # 3. --send with FORKOPS_FEEDBACK=interactive and declined human confirmation transmits ZERO traffic.
    rc_cancel = run_feedback(
        kind="bug",
        title="Declined send",
        body="Body text",
        send=True,
        env={"FORKOPS_FEEDBACK": "interactive"},
        prompt_fn=lambda _: "no",
        post_fn=lambda url, **kw: posted.append({"url": url, **kw}),
        stream=io.StringIO(),
    )
    assert rc_cancel == 0
    assert posted == []

    # 4. --send with FORKOPS_FEEDBACK=interactive and exact 'SEND' transmits the scrubbed payload ONLY.
    class _Resp:
        status_code = 201

    def _capture(url, **kw):
        posted.append({"url": url, **kw})
        return _Resp()

    rc_sent = run_feedback(
        kind="feature",
        title="Add CSV export",
        body="Request from alice@example.com for $99,000 pipeline",
        send=True,
        endpoint="https://feedback.example/v1/reports",
        env={"FORKOPS_FEEDBACK": "interactive"},
        prompt_fn=lambda _: "SEND",
        post_fn=_capture,
        stream=io.StringIO(),
    )
    assert rc_sent == 0
    assert len(posted) == 1
    assert "alice@example.com" not in json.dumps(posted[0]["json"])
    assert "99,000" not in json.dumps(posted[0]["json"])
