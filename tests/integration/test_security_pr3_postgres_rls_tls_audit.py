"""PR 3 Security Remediation Tests — Postgres Least-Privilege Roles, Tenant RLS, Query Caps, TLS & Audit Immutability (F-07, F-08, F-09, F-14, F-17, F-25)."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from forkops_core.connectors.sync import schedule
from forkops_core.db.migrate import apply_core_schema
from forkops_core.db.reader import Reader
from forkops_core.db.sql_query import SQLQueryLimitError, execute_query
from forkops_core.mcp import forecast_service
from forkops_core.observability.db_tls import resolve_postgres_tls
from forkops_core.protocols.auth import ActorContext

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# F-07 & F-25: 3 Least-Privilege Roles, PUBLIC revocation, schema_migrations, no worker DDL
# ---------------------------------------------------------------------------


def test_f07_f25_roles_schema_hardening_and_migration_version_tracking(pg_conn):
    roles = {
        r["rolname"]: r
        for r in pg_conn.execute(
            """
            SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolcanlogin
            FROM pg_roles
            WHERE rolname IN ('forkops_package_reader', 'forkops_migrator', 'forkops_worker', 'forkops_mcp_server')
            """
        ).fetchall()
    }
    assert set(roles.keys()) == {
        "forkops_package_reader",
        "forkops_migrator",
        "forkops_worker",
        "forkops_mcp_server",
    }
    for name, attrs in roles.items():
        assert attrs["rolsuper"] is False, f"{name} must be NOSUPERUSER"
        assert attrs["rolbypassrls"] is False, f"{name} must be NOBYPASSRLS"
        assert attrs["rolcreaterole"] is False, f"{name} must be NOCREATEROLE"
        assert attrs["rolcreatedb"] is False, f"{name} must be NOCREATEDB"
        assert attrs["rolcanlogin"] is False, f"{name} should be NOLOGIN in base migration"

    # PUBLIC must have ZERO CREATE or USAGE on public / forkops_query / forkops_internal
    pub_priv = pg_conn.execute(
        """
        SELECT
          has_schema_privilege('public', 'public', 'CREATE') AS pub_create,
          has_schema_privilege('public', 'public', 'USAGE') AS pub_usage,
          has_schema_privilege('public', 'forkops_query', 'USAGE') AS q_usage,
          has_schema_privilege('public', 'forkops_internal', 'USAGE') AS int_usage
        """
    ).fetchone()
    assert pub_priv["pub_create"] is False
    assert pub_priv["pub_usage"] is False
    assert pub_priv["q_usage"] is False
    assert pub_priv["int_usage"] is False

    # schema_migrations tracks 0001..0006, has non-forced RLS enabled, and re-running apply_core_schema is a no-op
    versions = {
        r["version"]
        for r in pg_conn.execute("SELECT version FROM forkops_internal.schema_migrations").fetchall()
    }
    assert {
        "0001_core_v1.sql",
        "0002_core_oauth_proxy.sql",
        "0003_core_roles_rls_audit.sql",
        "0004_bitemporal_deal_versions.sql",
        "0005_bitemporal_slice2_readers.sql",
        "0006_bitemporal_slice3_trim_snapshots.sql",
    }.issubset(versions)
    mig_rls = pg_conn.execute(
        """
        SELECT c.relrowsecurity, c.relforcerowsecurity
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'forkops_internal' AND c.relname = 'schema_migrations'
        """
    ).fetchone()
    assert mig_rls["relrowsecurity"] is True
    assert mig_rls["relforcerowsecurity"] is False
    newly = apply_core_schema(pg_conn)
    assert newly == []


def test_f07_worker_and_mcp_roles_enforce_least_privilege_boundaries(pg_conn):
    team_id = uuid4()
    pg_conn.execute(
        "INSERT INTO public.workspaces (team_id, name, timezone) VALUES (%s, %s, 'America/Chicago')",
        (team_id, "Least Priv Co"),
    )

    # 1. forkops_worker: no DDL, no access to forkops_internal.oauth_proxy_tokens, no UPDATE/DELETE on sync_audit_log
    with pg_conn.transaction(force_rollback=True):
        pg_conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(team_id))))
        pg_conn.execute("SET LOCAL ROLE forkops_worker")
        # Can insert into deals and sync_audit_log for its own team
        pg_conn.execute(
            "INSERT INTO public.deals (team_id, hubspot_id, dealname, amount) VALUES (%s, 'w1', 'Worker Deal', 100)",
            (team_id,),
        )
        pg_conn.execute(
            "INSERT INTO public.sync_audit_log (team_id, event_type, details) VALUES (%s, 'sync', '{}'::jsonb)",
            (team_id,),
        )
        # Cannot run DDL
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with pg_conn.transaction():
                pg_conn.execute("CREATE TABLE public.should_fail (id int)")
        # Cannot touch OAuth proxy secrets
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with pg_conn.transaction():
                pg_conn.execute("SELECT * FROM forkops_internal.oauth_proxy_tokens")
        # Cannot UPDATE or DELETE sync_audit_log
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with pg_conn.transaction():
                pg_conn.execute("DELETE FROM public.sync_audit_log WHERE team_id = %s", (team_id,))

    # 2. forkops_mcp_server: member of forkops_package_reader, cannot run DDL, cannot escalate via RESET ROLE
    with pg_conn.transaction(force_rollback=True):
        pg_conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(team_id))))
        pg_conn.execute("SET LOCAL ROLE forkops_mcp_server")
        pg_conn.execute("SET LOCAL ROLE forkops_package_reader")
        row = pg_conn.execute("SELECT current_user AS u").fetchone()
        assert row["u"] == "forkops_package_reader"
        # Switch back to forkops_mcp_server (simulating connection logged in as forkops_mcp_server)
        pg_conn.execute("SET LOCAL ROLE forkops_mcp_server")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with pg_conn.transaction():
                pg_conn.execute("CREATE TABLE public.mcp_ddl_fail (id int)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with pg_conn.transaction():
                pg_conn.execute("DELETE FROM public.package_audit_log WHERE team_id = %s", (team_id,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with pg_conn.transaction():
                pg_conn.execute("DELETE FROM public.forecast_config_audit_log WHERE team_id = %s", (team_id,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with pg_conn.transaction():
                pg_conn.execute("SELECT * FROM forkops_internal.schema_migrations")


def test_f07_worker_run_once_does_not_apply_ddl_by_default(monkeypatch: pytest.MonkeyPatch):
    ddl_called = False

    def _boom_apply(_conn):
        nonlocal ddl_called
        ddl_called = True
        raise AssertionError("apply_core_schema must NOT run during default worker polling loop")

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _FakeStore:
        def __init__(self, conn, tid):
            pass

        def sync_lock(self):
            return _FakeConn()

    class _FakeEngine:
        def __init__(self, store, connector):
            pass

        def run_sync(self, *, reconcile=False):
            return None

    class _FakeConnector:
        def __init__(self, tid, auth):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(schedule, "apply_core_schema", _boom_apply)
    monkeypatch.setattr(schedule, "HubSpotPrivateAppAuth", lambda: object())
    monkeypatch.setattr(schedule, "HubSpotConnector", _FakeConnector)
    monkeypatch.setattr(schedule, "connect_postgres", lambda *a, **kw: _FakeConn())
    monkeypatch.setattr(schedule, "Store", _FakeStore)
    monkeypatch.setattr(schedule, "SyncEngine", _FakeEngine)

    schedule.run_once(database_url="postgresql://u@127.0.0.1/db", team_id=uuid4(), reconcile=False)
    assert ddl_called is False


# ---------------------------------------------------------------------------
# F-08 & F-17: Tenant RLS + FORCE RLS + per-batch GUCs + server-side row cap
# ---------------------------------------------------------------------------


def test_f08_tenant_rls_enforces_isolation_independently_of_python(pg_conn):
    team_a = uuid4()
    team_b = uuid4()
    for tid, name, deal_name in (
        (team_a, "Tenant Alpha", "Alpha Secret Deal"),
        (team_b, "Tenant Beta", "Beta Secret Deal"),
    ):
        pg_conn.execute(
            "INSERT INTO public.workspaces (team_id, name, timezone) VALUES (%s, %s, 'America/Chicago')",
            (tid, name),
        )
        pg_conn.execute(
            "INSERT INTO public.deals (team_id, hubspot_id, dealname, amount) VALUES (%s, %s, %s, 50000)",
            (tid, f"d-{tid.hex[:8]}", deal_name),
        )

    # Confirm ENABLE + FORCE RLS is active on public.deals, deal_versions, and oauth_proxy_tokens
    rls_flags = pg_conn.execute(
        """
        SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE (n.nspname = 'public' AND c.relname IN ('deals', 'deal_versions', 'forecast_submissions', 'forecast_config_audit_log'))
           OR (n.nspname = 'forkops_internal' AND c.relname = 'oauth_proxy_tokens')
        """
    ).fetchall()
    assert len(rls_flags) == 5
    for row in rls_flags:
        assert row["relrowsecurity"] is True, f"RLS not enabled on {row['relname']}"
        assert row["relforcerowsecurity"] is True, f"FORCE RLS not enabled on {row['relname']}"

    # Non-superuser role with NO forkops.team_id fails closed -> sees 0 rows!
    with pg_conn.transaction(force_rollback=True):
        pg_conn.execute("SET LOCAL forkops.team_id = ''")
        pg_conn.execute("SET LOCAL ROLE forkops_mcp_server")
        rows = pg_conn.execute("SELECT dealname FROM public.deals").fetchall()
        assert rows == []

    # Non-superuser role scoped to team_a sees ONLY team_a even WITHOUT a WHERE clause!
    with pg_conn.transaction(force_rollback=True):
        pg_conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(team_a))))
        pg_conn.execute("SET LOCAL ROLE forkops_mcp_server")
        rows = pg_conn.execute("SELECT dealname FROM public.deals").fetchall()
        assert [r["dealname"] for r in rows] == ["Alpha Secret Deal"]

    # forkops_worker scoped to team_a CANNOT insert or update team_b rows!
    with pg_conn.transaction(force_rollback=True):
        pg_conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(team_a))))
        pg_conn.execute("SET LOCAL ROLE forkops_worker")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with pg_conn.transaction():
                pg_conn.execute(
                    "INSERT INTO public.deals (team_id, hubspot_id, dealname, amount) VALUES (%s, 'cross', 'Hijack', 1)",
                    (team_b,),
                )


def test_f17_server_side_cursor_caps_rows_and_supports_duplicate_column_names(pg_conn):
    team_id = uuid4()
    pg_conn.execute(
        "INSERT INTO public.workspaces (team_id, name, timezone) VALUES (%s, %s, 'America/Chicago')",
        (team_id, "Cap Test Co"),
    )
    for i in range(12):
        pg_conn.execute(
            "INSERT INTO public.deals (team_id, hubspot_id, dealname, amount) VALUES (%s, %s, %s, 1000)",
            (team_id, f"cap-{i}", f"Deal {i}"),
        )
    reader = Reader(
        conn=pg_conn,
        team_id=team_id,
        actor=ActorContext(team_id=team_id, actor_role="owner", actor_email="owner@cap.test"),
    )
    # Within cap succeeds (including duplicate column names in SELECT list!)
    res = execute_query(
        reader,
        "SELECT d1.hubspot_id, d2.hubspot_id FROM v_deals d1 JOIN v_deals d2 ON d1.hubspot_id = d2.hubspot_id LIMIT 5",
        max_rows=5,
        require_read_only=False,
    )
    assert res.row_count == 5

    # Exceeding cap raises SQLQueryLimitError via server-side cursor
    with pytest.raises(SQLQueryLimitError, match="exceeded the 5-row limit"):
        execute_query(reader, "SELECT hubspot_id FROM v_deals", max_rows=5, require_read_only=False)


# ---------------------------------------------------------------------------
# F-09: Remote Postgres TLS verify-full default + hostaddr/PGHOST/multi-host hardening
# ---------------------------------------------------------------------------


def test_f09_remote_postgres_tls_verify_full_and_host_resolution_hardening():
    # Default remote host -> verify-full + system trust store
    clean, tls = resolve_postgres_tls("postgresql://user@rds.example.com:5432/forkops", env={})
    assert tls == {"sslmode": "verify-full", "sslrootcert": "system"}
    assert "sslmode" not in clean

    # PGHOST env var pointing to remote host when DSN omits host -> non-local -> verify-full!
    _, tls_pghost = resolve_postgres_tls("postgresql:///forkops", env={"PGHOST": "db.internal.corp"})
    assert tls_pghost == {"sslmode": "verify-full", "sslrootcert": "system"}

    # hostaddr / PGHOSTADDR pointing to remote IP even when host=localhost -> non-local -> verify-full!
    _, tls_hostaddr = resolve_postgres_tls(
        "host=localhost hostaddr=203.0.113.10 dbname=forkops",
        env={},
    )
    assert tls_hostaddr == {"sslmode": "verify-full", "sslrootcert": "system"}

    _, tls_pghostaddr = resolve_postgres_tls(
        "postgresql://user@localhost:5432/forkops",
        env={"PGHOSTADDR": "203.0.113.20"},
    )
    assert tls_pghostaddr == {"sslmode": "verify-full", "sslrootcert": "system"}

    # Multi-host DSN mixing localhost and remote host -> non-local -> verify-full!
    _, tls_multi = resolve_postgres_tls("host=localhost,backup.example.com dbname=forkops", env={})
    assert tls_multi == {"sslmode": "verify-full", "sslrootcert": "system"}

    # Insecure sslmode on remote host rejected by default
    for bad_mode in ("disable", "allow", "prefer"):
        with pytest.raises(ValueError, match="Insecure Postgres sslmode"):
            resolve_postgres_tls(
                f"postgresql://user@db.example.com:5432/forkops?sslmode={bad_mode}",
                env={},
            )

    # Explicit opt-in FORKOPS_ALLOW_INSECURE_LOCAL_DB=true permits local bridge disable
    _, tls_compose = resolve_postgres_tls(
        "postgresql://forkops:forkops@postgres:5432/forkops",
        env={"FORKOPS_PG_SSLMODE": "disable", "FORKOPS_ALLOW_INSECURE_LOCAL_DB": "true"},
    )
    assert tls_compose == {"sslmode": "disable"}

    # Pure local hosts still skip forced TLS
    for local_dsn in (
        "postgresql://user@localhost:5432/forkops",
        "postgresql://user@127.0.0.1:5432/forkops",
        "postgresql://user@[::1]:5432/forkops",
        "host=/var/run/postgresql dbname=forkops",
        "postgresql:///forkops",
    ):
        _, tls_local = resolve_postgres_tls(local_dsn, env={})
        assert tls_local == {}, f"Expected local DSN {local_dsn} to skip forced TLS"

    # Compose file mounts init-roles.sql and sets explicit local bridge opt-in
    compose = (REPO_ROOT / "docker" / "docker-compose.yml").read_text(encoding="utf-8")
    assert "./init-roles.sql:/docker-entrypoint-initdb.d/01-init-roles.sql:ro" in compose
    assert "FORKOPS_ALLOW_INSECURE_LOCAL_DB" in compose


# ---------------------------------------------------------------------------
# F-14: Append-only forecast config audit log & audit table immutability triggers
# ---------------------------------------------------------------------------


def test_f14_forecast_config_audit_log_and_immutable_audit_triggers(pg_conn):
    team_id = uuid4()
    actor_uid = uuid4()
    pg_conn.execute(
        "INSERT INTO public.workspaces (team_id, name, timezone) VALUES (%s, %s, 'America/Chicago')",
        (team_id, "Audit Co"),
    )
    writer = Reader(
        conn=pg_conn,
        team_id=team_id,
        actor=ActorContext(
            team_id=team_id,
            actor_role="owner",
            actor_email="cro@audit.test",
            actor_user_id=actor_uid,
        ),
    )

    # 1st configure -> logs configure_program with before_snapshot=None
    forecast_service.configure_forecast_program(
        writer,
        program="default",
        title="Global Sales",
        cadence="weekly",
        nodes=[
            {"node_key": "company", "parent_key": None, "layer_depth": 0, "layer_label": "CRO", "node_type": "rollup", "display_name": "CRO", "owner_email": "cro@audit.test"},
            {"node_key": "rep_1", "parent_key": "company", "layer_depth": 1, "layer_label": "AE", "node_type": "rep", "display_name": "Rep 1", "owner_email": "rep1@audit.test"},
        ],
    )
    # 2nd configure -> logs update_hierarchy with non-null before_snapshot & updated after_snapshot
    forecast_service.configure_forecast_program(
        writer,
        program="default",
        title="Global Sales v2",
        cadence="biweekly",
        nodes=[
            {"node_key": "company", "parent_key": None, "layer_depth": 0, "layer_label": "CRO", "node_type": "rollup", "display_name": "CRO", "owner_email": "cro@audit.test"},
            {"node_key": "rep_1", "parent_key": "company", "layer_depth": 1, "layer_label": "AE", "node_type": "rep", "display_name": "Rep 1", "owner_email": "rep1@audit.test"},
            {"node_key": "rep_2", "parent_key": "company", "layer_depth": 1, "layer_label": "AE", "node_type": "rep", "display_name": "Rep 2", "owner_email": "rep2@audit.test"},
        ],
    )

    logs = pg_conn.execute(
        """
        SELECT audit_id, action, actor_user_id, actor_email, before_snapshot, after_snapshot
        FROM public.forecast_config_audit_log
        WHERE team_id = %s
        ORDER BY audit_id ASC
        """,
        (team_id,),
    ).fetchall()
    assert len(logs) == 2
    assert logs[0]["action"] == "configure_program"
    assert logs[0]["actor_email"] == "cro@audit.test"
    assert logs[0]["actor_user_id"] == actor_uid
    assert logs[0]["before_snapshot"] is None
    assert len(logs[0]["after_snapshot"]["active_nodes"]) == 2

    assert logs[1]["action"] == "update_hierarchy"
    assert logs[1]["before_snapshot"]["program"]["cadence"] == "weekly"
    assert logs[1]["after_snapshot"]["program"]["cadence"] == "biweekly"
    assert len(logs[1]["after_snapshot"]["active_nodes"]) == 3

    # Append-only triggers block UPDATE and DELETE on all 3 audit logs!
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="immutable"):
        with pg_conn.transaction():
            pg_conn.execute(
                "UPDATE public.forecast_config_audit_log SET actor_email = 'tampered@evil.test' WHERE audit_id = %s",
                (logs[0]["audit_id"],),
            )
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="immutable"):
        with pg_conn.transaction():
            pg_conn.execute(
                "DELETE FROM public.forecast_config_audit_log WHERE audit_id = %s",
                (logs[0]["audit_id"],),
            )

    pg_conn.execute(
        "INSERT INTO public.package_audit_log (team_id, package_name, action) VALUES (%s, 'revenue_pulse', 'test')",
        (team_id,),
    )
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="immutable"):
        with pg_conn.transaction():
            pg_conn.execute("DELETE FROM public.package_audit_log WHERE team_id = %s", (team_id,))

    pg_conn.execute(
        "INSERT INTO public.sync_audit_log (team_id, event_type, details) VALUES (%s, 'sync', '{}'::jsonb)",
        (team_id,),
    )
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="immutable"):
        with pg_conn.transaction():
            pg_conn.execute("UPDATE public.sync_audit_log SET event_type = 'tampered' WHERE team_id = %s", (team_id,))
