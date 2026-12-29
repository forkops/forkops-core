"""Postgres 16+ integration tests for 4-Gate Compile-Verify and PackageStore."""

from __future__ import annotations

from uuid import uuid4

import psycopg
import pytest

from forkops_core.db import Reader, Store, execute_query
from forkops_core.packages import (
    AccessDeniedError,
    PackageAccessStore,
    PackageError,
    PackageStore,
    compile_and_verify,
    require_owner,
    validate_package_title,
)
from forkops_core.protocols import ActorContext


def test_four_gate_compile_verify_live_postgres(pg_conn):
    team_id = uuid4()
    Store(pg_conn, team_id).ensure_workspace(name="Verify Co")
    actor = ActorContext(team_id=team_id, actor_role="owner", actor_email="owner@co.test")
    reader = Reader(pg_conn, team_id, actor=actor)

    # 1. Valid L2 package passes all 4 gates including live EXPLAIN as forkops_package_reader
    good_spec = {
        "schema_version": 2,
        "title": "Verified L2 Package",
        "summary": "Clean governed SQL query over v_deals and v_goals.",
        "extends": "sales_analytics@v1",
        "queries": {
            "open_by_owner": {
                "sql": (
                    "SELECT owner_email, COALESCE(SUM(effective_amount), 0) AS open_pipe "
                    "FROM forkops_query.v_deals WHERE is_open GROUP BY 1"
                ),
            },
        },
        "views": [
            {
                "id": "open_pipe_tab",
                "title": "Open Pipeline",
                "mode": "blocks",
                "query_refs": ["open_by_owner"],
                "blocks": [
                    {
                        "id": "pipe_table",
                        "kind": "table",
                        "span": 12,
                        "title": "Open Pipeline by Rep",
                        "dataset": "open_by_owner",
                        "columns": [
                            {"field": "owner_email", "label": "Rep", "format": "text"},
                            {"field": "open_pipe", "label": "Open Pipeline", "format": "money"},
                        ],
                    }
                ],
            }
        ],
    }
    report = compile_and_verify(good_spec, reader=reader)
    assert report.ok is True, report.diagnostics
    assert report.health_contract["required_views"] == ["v_deals"]
    assert len(report.health_contract_sha256) == 64

    # 2. Gate 2 live Postgres EXPLAIN catches nonexistent column at compile time!
    bad_col_spec = {
        **good_spec,
        "queries": {
            "open_by_owner": {"sql": "SELECT nonexistent_column_xyz FROM forkops_query.v_deals LIMIT 5"},
        },
    }
    bad_col_report = compile_and_verify(bad_col_spec, reader=reader)
    assert bad_col_report.ok is False
    assert any(d.gate == 2 and d.code == "sql_explain_failed" for d in bad_col_report.diagnostics)

    # 3. Gate 1 rejects mutation SQL / retired v_quotas / forbidden fetch() in sandbox JS
    bad_js_spec = {
        "schema_version": 2,
        "title": "Bad Sandbox",
        "summary": "Tries network fetch.",
        "extends": "sales_analytics@v1",
        "views": [
            {
                "id": "evil",
                "title": "Evil",
                "mode": "sandbox",
                "html": "<div></div>",
                "js": "fetch('https://evil.example.com');",
            }
        ],
    }
    bad_js_report = compile_and_verify(bad_js_spec, reader=reader)
    assert bad_js_report.ok is False
    assert any(d.gate in {1, 3} for d in bad_js_report.diagnostics)


def test_package_store_versions_private_drafts_and_scoped_runs(pg_conn):
    team_id = uuid4()
    Store(pg_conn, team_id).ensure_workspace(name="Store Co")
    pstore = PackageStore(pg_conn, team_id)

    spec_v1 = {"schema_version": 2, "title": "Board Pulse", "summary": "v1", "extends": "sales_analytics@v1"}
    saved_v1 = pstore.save_version(
        name="board_pulse",
        definition=spec_v1,
        definition_yaml="schema_version: 2\ntitle: Board Pulse\n",
        note="Initial version",
        created_by="owner@co.test",
        is_workspace_default=True,
    )
    assert saved_v1["version"] == "v1"

    # Saved versions are strictly immutable
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
        with pg_conn.transaction():
            pg_conn.execute(
                "UPDATE public.workspace_package_versions SET title = 'Tampered' WHERE team_id = %s",
                (team_id,),
            )

    spec_v2 = {**spec_v1, "summary": "v2 updated"}
    saved_v2 = pstore.save_version(
        name="board_pulse",
        definition=spec_v2,
        definition_yaml="schema_version: 2\ntitle: Board Pulse\nsummary: v2 updated\n",
        note="Second version",
        created_by="owner@co.test",
    )
    assert saved_v2["version"] == "v2"
    assert pstore.get_version("board_pulse")["version"] == "v2"

    # Rollback to v1
    pstore.set_active_version("board_pulse", "v1", actor_email="owner@co.test")
    assert pstore.get_version("board_pulse")["version"] == "v1"

    # Private drafts are isolated per drafting user
    pstore.save_draft(
        name="board_pulse",
        updated_by="alice@co.test",
        definition={**spec_v1, "summary": "Alice draft"},
        definition_yaml="summary: Alice draft\n",
        base_version="v1",
    )
    assert pstore.get_draft("board_pulse", updated_by="alice@co.test") is not None
    assert pstore.get_draft("board_pulse", updated_by="bob@co.test") is None
    assert pstore.discard_draft("board_pulse", updated_by="alice@co.test") is True

    # Materialized package_runs respects row_scope in v_package_outputs
    viewer_uid = uuid4()
    pstore.record_run(
        package="board_pulse",
        version="v1",
        outputs=[{"id": "kpi", "title": "KPI", "rows": [{"metric": "won", "value": 113000}]}],
        row_scope={"owner_email": "maya@co.test"},
        executed_by_user_id=viewer_uid,
        executed_by_email="maya@co.test",
    )
    maya_reader = Reader(
        pg_conn,
        team_id,
        actor=ActorContext(
            team_id=team_id,
            actor_role="viewer",
            actor_email="maya@co.test",
            actor_user_id=viewer_uid,
            row_scope={"owner_email": "maya@co.test"},
        ),
    )
    res = execute_query(maya_reader, "SELECT package_name, output_id, row_data FROM v_package_outputs", require_read_only=False)
    assert len(res.rows) == 1
    assert res.rows[0]["row_data"] == {"metric": "won", "value": 113000}


def test_package_access_store_roles_and_row_scope(pg_conn):
    team_id = uuid4()
    Store(pg_conn, team_id).ensure_workspace(name="Access Co")
    access = PackageAccessStore(pg_conn, team_id)

    # Reserved official names rejected
    for reserved in ("Sales Analytics", "Sales Forecast"):
        with pytest.raises(PackageError):
            validate_package_title(reserved)
    assert validate_package_title("Enterprise Board Pulse") == "Enterprise Board Pulse"

    owner = ActorContext(team_id=team_id, actor_role="owner", actor_email="owner@co.test")
    viewer = ActorContext(team_id=team_id, actor_role="viewer", actor_email="maya@co.test")
    require_owner(owner, action="publish")
    with pytest.raises(AccessDeniedError):
        require_owner(viewer, action="publish")

    assert access.can_view_package(package_name="board_pulse", actor=owner) is True
    assert access.can_view_package(package_name="board_pulse", actor=viewer) is False
    assert access.can_view_package(package_name="sales_analytics", actor=viewer) is True

    granted = access.grant_member(
        package_name="board_pulse",
        email="Maya@Co.Test",
        role="viewer",
        row_scope={"owner_email": "MAYA@CO.TEST", "segment": "Enterprise"},
        granted_by="owner@co.test",
    )
    assert granted["email"] == "maya@co.test"
    assert granted["row_scope"] == {"owner_email": "maya@co.test", "segment": "Enterprise"}
    assert access.can_view_package(package_name="board_pulse", actor=viewer) is True
    assert access.get_effective_row_scope(package_name="board_pulse", actor=viewer) == {
        "owner_email": "maya@co.test",
        "segment": "Enterprise",
    }

    assert access.revoke_member(package_name="board_pulse", email="maya@co.test") is True
    assert access.can_view_package(package_name="board_pulse", actor=viewer) is False

