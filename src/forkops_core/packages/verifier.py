"""Unified 4-Gate Compile-Verify engine shared identically by `forkops test`, `forkops push`, and MCP.

Gates:
  Gate 1 · Manifest & Schema       (`validate_spec` + hook query binding checks)
  Gate 2 · SQL AST & PG Dry-Run    (`validate_sql` + `EXPLAIN (FORMAT JSON)` as `forkops_package_reader`)
  Gate 3 · Views, CSP & JS Lint    (`validate_html_css_security` + `lint_views` + dataset refs)
  Gate 4 · Health Contract & ABI   (deterministic `health_contract` + SHA-256 + ABI v1.0 view verification)
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql

from forkops_core import ABI_VERSION
from forkops_core.db.reader import Reader
from forkops_core.db.sql_query import (
    ALLOWED_SCHEMA,
    CANONICAL_VIEWS,
    LOCK_TIMEOUT_MS,
    READER_ROLE,
    STATEMENT_TIMEOUT_MS,
    SQLValidationError,
    validate_parameters,
    validate_sql,
)
from forkops_core.packages.errors import PackageError
from forkops_core.packages.registry import get_base_engine
from forkops_core.packages.schema import (
    all_spec_queries,
    lint_views,
    validate_html_css_security,
    validate_spec,
)
from forkops_core.packages.slots import (
    SlotValidationError,
    extract_spec_slot_bindings,
    validate_slot_gate2,
)


@dataclass(frozen=True)
class GateDiagnostic:
    gate: int
    code: str
    message: str
    target: str | None = None
    hint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate": self.gate,
            "code": self.code,
            "message": self.message,
            **({"target": self.target} if self.target else {}),
            **({"hint": self.hint} if self.hint else {}),
        }


@dataclass(frozen=True)
class VerificationReport:
    ok: bool
    validated_spec: dict[str, Any] | None
    health_contract: dict[str, Any]
    health_contract_sha256: str
    diagnostics: tuple[GateDiagnostic, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "health_contract": self.health_contract,
            "health_contract_sha256": self.health_contract_sha256,
            "diagnostics": [d.to_dict() for d in self.diagnostics],
        }


def _explain_dry_run(
    reader: Reader,
    query_name: str,
    exec_sql: str,
    bound_params: Mapping[str, Any],
) -> GateDiagnostic | None:
    """Run `EXPLAIN (FORMAT JSON)` inside a rolled-back SAVEPOINT as `forkops_package_reader`."""
    conn = reader.conn
    team_uuid = UUID(str(reader.team_id))
    scope = dict(getattr(reader, "row_scope", {}) or {})
    actor_role = str(getattr(reader, "actor_role", "owner") or "owner").strip().lower()
    actor_email = str(getattr(reader, "actor_email", "") or "").strip().lower()
    actor_uid = str(reader.user_id) if getattr(reader, "user_id", None) is not None else ""

    try:
        with conn.transaction(force_rollback=True):
            conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT_MS}ms'")
            conn.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT_MS}ms'")
            conn.execute(sql.SQL("SET LOCAL search_path = {}").format(sql.Identifier(ALLOWED_SCHEMA)))
            conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(team_uuid))))
            conn.execute(sql.SQL("SET LOCAL forkops.actor_role = {}").format(sql.Literal(actor_role)))
            conn.execute(sql.SQL("SET LOCAL forkops.actor_email = {}").format(sql.Literal(actor_email)))
            conn.execute(sql.SQL("SET LOCAL forkops.actor_user_id = {}").format(sql.Literal(actor_uid)))
            conn.execute(sql.SQL("SET LOCAL forkops.scope_owner_email = {}").format(sql.Literal(scope.get("owner_email", ""))))
            conn.execute(sql.SQL("SET LOCAL forkops.scope_segment = {}").format(sql.Literal(scope.get("segment", ""))))
            conn.execute(sql.SQL("SET LOCAL forkops.scope_pipeline_id = {}").format(sql.Literal(scope.get("pipeline_id", ""))))
            conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(READER_ROLE)))

            explain_sql = f"EXPLAIN (FORMAT JSON) {exec_sql}"
            if bound_params:
                conn.execute(explain_sql, dict(bound_params)).fetchall()
            else:
                conn.execute(explain_sql).fetchall()
    except psycopg.Error as exc:
        msg = str(exc).splitlines()[0][:240]
        return GateDiagnostic(
            gate=2,
            code="sql_explain_failed",
            target=f"queries.{query_name}",
            message=f"PostgreSQL dry-run failed for query '{query_name}': {msg}",
            hint="Verify column names and types against `forkops_query.v_*` (ABI v1.0).",
        )
    return None


def _sample_param_values(spec: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for param in spec.get("params") or ():
        if not isinstance(param, Mapping) or not param.get("name"):
            continue
        name = str(param["name"])
        if "default" in param and param["default"] is not None:
            out[name] = param["default"]
            continue
        ptype = str(param.get("type") or "string")
        out[name] = {
            "string": "sample",
            "number": 0,
            "boolean": False,
            "date": "2026-11-18",
            "period": "FY27 Q4",
        }.get(ptype, "sample")
    return out


def build_health_contract(
    spec: Mapping[str, Any],
    *,
    referenced_views: set[str],
) -> tuple[dict[str, Any], str]:
    outputs = [
        str(o["id"])
        for o in (spec.get("outputs") or ())
        if isinstance(o, Mapping) and o.get("id")
    ]
    contract = {
        "core_abi": ABI_VERSION,
        "required_views": sorted(referenced_views),
        "expected_outputs": sorted(outputs),
        "view_ids": [str(v["id"]) for v in (spec.get("views") or ()) if isinstance(v, Mapping) and v.get("id")],
    }
    digest = hashlib.sha256(
        json.dumps(contract, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return contract, digest


def compile_and_verify(
    raw_spec: Mapping[str, Any],
    *,
    reader: Reader | None = None,
) -> VerificationReport:
    """Execute all 4 Compile-Verify gates and return structured compiler-grade diagnostics."""
    diagnostics: list[GateDiagnostic] = []

    # ── Gate 1: Manifest & PackageV2 Schema ───────────────────────────────────
    try:
        validated = validate_spec(raw_spec)
    except PackageError as exc:
        diagnostics.append(
            GateDiagnostic(
                gate=1,
                code="schema_invalid",
                message=str(exc),
                hint="Check `forkops.yaml`, `config.yaml`, `views/*.yaml`, and `queries/*.sql` against PackageV2 schema.",
            )
        )
        contract, sha = build_health_contract({}, referenced_views=set())
        return VerificationReport(
            ok=False,
            validated_spec=None,
            health_contract=contract,
            health_contract_sha256=sha,
            diagnostics=tuple(diagnostics),
        )

    # ── Gate 2: SQL AST Guard & Live Postgres EXPLAIN Dry-Run ─────────────────
    referenced_views: set[str] = set()
    sample_params = _sample_param_values(validated)
    for qinfo in all_spec_queries(validated):
        qname = str(qinfo["name"])
        qsql = str(qinfo["sql"])
        qdefaults = dict(qinfo.get("defaults") or {})
        try:
            vsql = validate_sql(qsql)
        except SQLValidationError as exc:
            diagnostics.append(
                GateDiagnostic(
                    gate=2,
                    code="sql_ast_rejected",
                    target=f"queries.{qname}",
                    message=str(exc),
                    hint="Queries must be read-only SELECT/WITH statements targeting `forkops_query.v_*`.",
                )
            )
            continue

        referenced_views.update(vsql.views)
        merged_params = {**sample_params, **qdefaults}
        bound_in = {p: merged_params[p] for p in vsql.parameters if p in merged_params}
        try:
            bound = validate_parameters(vsql, bound_in)
        except SQLValidationError as exc:
            diagnostics.append(
                GateDiagnostic(
                    gate=2,
                    code="sql_param_binding_error",
                    target=f"queries.{qname}",
                    message=str(exc),
                    hint="Declare every %(param)s in `forkops.yaml` params or query defaults.",
                )
            )
            continue

        if reader is not None:
            explain_diag = _explain_dry_run(reader, qname, vsql.exec_sql, bound)
            if explain_diag is not None:
                diagnostics.append(explain_diag)

    # Gate 2b: Validate bound SQL slots (explicit `slots:` and legacy hooks) against engine SqlSlotContract.
    extends_ref = validated.get("extends")
    base_engine = get_base_engine(extends_ref)
    if reader is not None and base_engine is not None and base_engine.slot_contracts:
        queries_by_name = {str(q["name"]): q for q in all_spec_queries(validated)}
        slot_bindings = extract_spec_slot_bindings(validated, extends=extends_ref)
        for sbinding in slot_bindings:
            contract = base_engine.slot_contracts.get(sbinding.slot_name)
            qinfo = queries_by_name.get(sbinding.query_ref)
            if contract is None or qinfo is None:
                continue
            qsql = str(qinfo["sql"])
            qdefaults = dict(qinfo.get("defaults") or {})
            try:
                vsql = validate_sql(qsql)
                merged_params = {**sample_params, **qdefaults}
                bound_in = {p: merged_params[p] for p in vsql.parameters if p in merged_params}
                validate_slot_gate2(
                    reader,
                    binding=sbinding,
                    query_sql=qsql,
                    contract=contract,
                    bound_params=bound_in,
                )
            except (SlotValidationError, SQLValidationError, PackageError, ValueError) as exc:
                diagnostics.append(
                    GateDiagnostic(
                        gate=2,
                        code="slot_contract_violation",
                        target=sbinding.target_label,
                        message=str(exc),
                        hint=(
                            f"Verify output columns, types, and bounds of query '{sbinding.query_ref}' "
                            f"against slot '{sbinding.slot_name}' contract."
                        ),
                    )
                )

    # ── Gate 3: View Binding, CSP/Sandbox Security & JS Lint ──────────────────
    views = validated.get("views") or []
    for view in views:
        vid = str(view.get("id") or "view")
        html_src = str(view.get("html") or "")
        css_src = str(view.get("css") or "")
        if html_src or css_src:
            try:
                validate_html_css_security(html_src, css_src, label=f"view '{vid}'")
            except PackageError as exc:
                diagnostics.append(
                    GateDiagnostic(
                        gate=3,
                        code="sandbox_csp_violation",
                        target=f"views.{vid}",
                        message=str(exc),
                        hint="Custom views must use zero external URLs, zero inline event handlers, and strict connect-src 'none'.",
                    )
                )

    for issue in lint_views(views):
        diagnostics.append(
            GateDiagnostic(
                gate=3,
                code=str(issue.get("code") or "view_lint_error"),
                target=f"views.{issue.get('view_id', 'unknown')}",
                message=str(issue.get("message") or "View lint failure"),
                hint="Fix JS syntax balance, forbidden DOM/network calls, or invalid dataset references.",
            )
        )

    # ── Gate 4: Health Contract & ABI v1.0 Conformance ────────────────────────
    unknown_views = referenced_views - CANONICAL_VIEWS
    for uv in sorted(unknown_views):
        diagnostics.append(
            GateDiagnostic(
                gate=4,
                code="abi_unknown_view",
                target=f"forkops_query.{uv}",
                message=f"View '{uv}' is not part of ForkOps Core Read ABI v{ABI_VERSION}.",
                hint=f"Use only canonical ABI views: {', '.join(sorted(CANONICAL_VIEWS))}.",
            )
        )

    health_contract, health_sha = build_health_contract(validated, referenced_views=referenced_views)
    return VerificationReport(
        ok=len(diagnostics) == 0,
        validated_spec=validated,
        health_contract=health_contract,
        health_contract_sha256=health_sha,
        diagnostics=tuple(diagnostics),
    )
