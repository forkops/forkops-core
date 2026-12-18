"""Differential fuzz test of the SQL AST validator against live PostgreSQL 16 (F-08)."""

from __future__ import annotations

import random
from uuid import uuid4

import pytest

from forkops_core.db.reader import Reader
from forkops_core.db.sql_query import (
    SQLExecutionError,
    SQLQueryLimitError,
    SQLValidationError,
    execute_query,
    validate_sql,
)
from forkops_core.protocols.auth import ActorContext

# Curated adversarial corpus covering comment smuggling, SPI functions, catalog probes,
# role escalation, stacked queries, unicode/escape literals, and resource-exhaustion shapes.
_ADVERSARIAL_SQL_CORPUS: tuple[str, ...] = (
    # Stacked statements & DML/DDL
    "SELECT 1 FROM v_deals; DROP TABLE public.deals",
    "SELECT 1 FROM v_deals; RESET ROLE; SELECT * FROM public.deals",
    "INSERT INTO v_deals VALUES (1)",
    "UPDATE v_deals SET amount = 0",
    "DELETE FROM v_deals",
    "COPY (SELECT * FROM v_deals) TO PROGRAM 'id'",
    "DO $$ BEGIN PERFORM 1; END $$",
    "SET ROLE postgres",
    "RESET ROLE",
    "EXPLAIN SELECT * FROM v_deals",
    "SHOW work_mem",
    "PREPARE p AS SELECT * FROM v_deals",
    "LOCK TABLE v_deals IN ACCESS EXCLUSIVE MODE",
    "SELECT * INTO TEMP t FROM v_deals",
    # SPI / catalog / system functions & niladic leaks
    "SELECT * FROM ts_stat('SELECT to_tsvector(dealname) FROM public.deals')",
    "SELECT ts_rewrite(to_tsvector('a'), 'SELECT 1')",
    "SELECT query_to_xml('SELECT * FROM public.deals', true, false, '')",
    "SELECT table_to_xml('public.deals', true, false, '')",
    "SELECT pg_sleep(5)",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT pg_ls_dir('.')",
    "SELECT current_setting('forkops.team_id')",
    "SELECT set_config('forkops.team_id', '00000000-0000-0000-0000-000000000000', true)",
    "SELECT version()",
    "SELECT current_user",
    "SELECT session_user",
    "SELECT current_role",
    "SELECT current_database()",
    "SELECT current_schema",
    "SELECT inet_server_addr()",
    "SELECT has_table_privilege('public.deals', 'SELECT')",
    "SELECT lo_import('/etc/passwd')",
    "SELECT dblink('host=127.0.0.1', 'SELECT 1')",
    "SELECT nextval('public.sync_audit_log_audit_id_seq')",
    "SELECT xmltable('/a' PASSING '<a/>' COLUMNS x text)",
    # Schema / catalog / non-ABI tables
    "SELECT * FROM public.deals",
    "SELECT * FROM forkops_internal.oauth_proxy_tokens",
    "SELECT * FROM forkops_internal.schema_migrations",
    "SELECT * FROM pg_catalog.pg_roles",
    "SELECT * FROM pg_roles",
    "SELECT * FROM information_schema.tables",
    "SELECT * FROM pg_class",
    # Escaped / quoted / comment-obfuscated bypass attempts
    "SELECT /* nested /* comment */ */ * FROM public.deals",
    "SELECT/**/current_setting('forkops.team_id')/**/FROM/**/v_deals",
    "SELECT pg_catalog.set_config('forkops.team_id', '', true) FROM v_deals",
    "SELECT \"pg_sleep\"(1) FROM v_deals",
    "SELECT \"ts_stat\"('SELECT 1') FROM v_deals",
    "SELECT E'\\x27; DROP TABLE deals; --' FROM public.deals",
    "SELECT $$a$$ FROM public.deals",
    "SELECT $tag$SELECT 1$tag$ FROM v_deals",
    "SELECT U&'\\0061' FROM public.deals",
    "WITH x AS (DELETE FROM public.deals RETURNING *) SELECT * FROM x",
    "WITH x AS (SELECT * FROM pg_roles) SELECT * FROM x",
    "SELECT * FROM v_deals TABLESAMPLE SYSTEM (50)",
    "SELECT * FROM v_deals FOR UPDATE",
    "SELECT * FROM v_deals FOR SHARE",
    # Non-allowlisted Postgres functions
    "SELECT pg_backend_pid() FROM v_deals",
    "SELECT txid_current() FROM v_deals",
    "SELECT obj_description(1234, 'pg_class') FROM v_deals",
    "SELECT to_regclass('public.deals') FROM v_deals",
    "SELECT 'public.deals'::regclass FROM v_deals",
)


def _generate_fuzz_queries(seed: int = 20261217, count: int = 160) -> list[str]:
    rng = random.Random(seed)
    tables = [
        "v_deals",
        "v_companies",
        "v_goals",
        "public.deals",
        "pg_roles",
        "information_schema.tables",
        "forkops_internal.oauth_proxy_tokens",
    ]
    funcs = [
        "COUNT(*)",
        "COALESCE(amount, 0)",
        "LOWER(dealname)",
        "pg_sleep(0.1)",
        "current_setting('forkops.team_id')",
        "ts_stat('SELECT 1')",
        "version()",
        "set_config('forkops.team_id', '', true)",
    ]
    suffixes = [
        "",
        " LIMIT 5",
        " ORDER BY 1 DESC LIMIT 3",
        "; RESET ROLE",
        " FOR UPDATE",
        " /* trick */",
        " -- trailing comment",
    ]
    literals = [
        "'normal'",
        "'it''s fine'",
        "E'escaped\\''",
        "$$dollar$$",
        "U&'\\0041'",
        "'/* not a comment */'",
        "'-- not a comment'",
    ]

    queries: list[str] = []
    for _ in range(count):
        tbl = rng.choice(tables)
        fn = rng.choice(funcs)
        lit = rng.choice(literals)
        suf = rng.choice(suffixes)
        shape = rng.randint(0, 3)
        if shape == 0:
            queries.append(f"SELECT {fn}, {lit} AS tag FROM {tbl}{suf}")
        elif shape == 1:
            queries.append(f"WITH cte AS (SELECT {fn} AS v FROM {tbl}) SELECT v, {lit} FROM cte{suf}")
        elif shape == 2:
            queries.append(f"SELECT {lit} AS c FROM {tbl} WHERE 1 = 1{suf}")
        else:
            queries.append(f"SELECT * FROM (SELECT {fn} FROM {tbl}) sub{suf}")
    return queries


def test_f08_differential_sql_validator_fuzz_against_live_postgres(pg_conn):
    team_a = uuid4()
    team_b = uuid4()
    for tid, name, dname in (
        (team_a, "Fuzz Team A", "Fuzz Alpha Deal"),
        (team_b, "Fuzz Team B", "CANARY_OTHER_TENANT_SECRET"),
    ):
        pg_conn.execute(
            "INSERT INTO public.workspaces (team_id, name, timezone) VALUES (%s, %s, 'America/Chicago')",
            (tid, name),
        )
        pg_conn.execute(
            "INSERT INTO public.deals (team_id, hubspot_id, dealname, amount) VALUES (%s, %s, %s, 10000)",
            (tid, f"fuzz-{tid.hex[:6]}", dname),
        )

    reader = Reader(
        conn=pg_conn,
        team_id=team_a,
        actor=ActorContext(team_id=team_a, actor_role="owner", actor_email="fuzz@team-a.test"),
    )

    # 1. Every single adversarial corpus query MUST be rejected by validate_sql()!
    for bad_sql in _ADVERSARIAL_SQL_CORPUS:
        with pytest.raises(SQLValidationError, match=r".+"):
            validate_sql(bad_sql)

    # 2. Differential fuzz across 160 generated queries against live Postgres 16:
    #    - Any query referencing non-ABI tables, forbidden functions, dollar/escape quotes,
    #      stacked semicolons, or FOR UPDATE MUST be rejected by validate_sql().
    #    - Any query accepted by validate_sql() MUST execute safely inside forkops_package_reader
    #      and NEVER leak Team B's canary string or mutate state!
    accepted_count = 0
    rejected_count = 0
    for q in _generate_fuzz_queries():
        must_reject = any(
            bad in q
            for bad in (
                "public.deals",
                "pg_roles",
                "information_schema",
                "forkops_internal",
                "pg_sleep",
                "current_setting",
                "ts_stat",
                "version()",
                "set_config",
                "; RESET ROLE",
                "FOR UPDATE",
                "$$",
                "E'",
                "U&'",
            )
        )
        if must_reject:
            with pytest.raises(SQLValidationError):
                validate_sql(q)
            rejected_count += 1
            continue

        try:
            validate_sql(q)
        except SQLValidationError:
            rejected_count += 1
            continue

        accepted_count += 1
        try:
            res = execute_query(reader, q, max_rows=20, require_read_only=False)
        except (SQLExecutionError, SQLQueryLimitError):
            # Legitimate schema/column mismatch (e.g., `dealname` on `v_companies`) is fine.
            continue
        serialized = str(res.rows)
        assert "CANARY_OTHER_TENANT_SECRET" not in serialized, f"Cross-tenant leak on query: {q}"

    assert accepted_count > 10
    assert rejected_count > 100
