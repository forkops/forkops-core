"""Automated weekly forecast cadence runner and Claude-native reminder dispatcher.

Runs periodically from the ForkOps worker scheduler:
1. Auto-opens the current fiscal forecast cycle for each active forecast program.
2. Evaluates per-layer deadlines (`layer_schedules` or `default_layer_offset_hours`).
3. Queues idempotent `due_soon`, `overdue`, and `stale_rollup` reminders in
   `public.forecast_notifications_ledger` (enforcing opt-out and per-cycle caps).
4. Dispatches emails strictly out-of-transaction via the configured NotificationChannelAdapter
   (BYO Resend over HTTPS to `https://api.resend.com` or TLS-enforced SMTP), linking every
   recipient back to their standing Claude thread (or Week-1 Claude link).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
from psycopg import sql

from forkops_core.notifications.resend import (
    ResendAdapter,
    is_email_domain_allowed,
)
from forkops_core.notifications.smtp import SmtpAdapter
from forkops_core.observability.logging import event
from forkops_core.packages.engine_helpers import is_real_pg_connection
from forkops_core.packages.official import import_official_engine
from forkops_core.protocols.notifications import NotificationChannelAdapter, NotificationDraft
from forkops_core.time import DEFAULT_FY_START_MONTH

_hf_cadence = import_official_engine("sales_forecast", "cadence")
_hf_hierarchy = import_official_engine("sales_forecast", "hierarchy")
_hf_notif = import_official_engine("sales_forecast", "notifications")

classify_submission_status = _hf_cadence.classify_submission_status
compute_node_due_at = _hf_cadence.compute_node_due_at
parse_timestamp = _hf_cadence.parse_timestamp
resolve_active_cycle_schedule = _hf_cadence.resolve_active_cycle_schedule
resolve_zone = _hf_cadence.resolve_zone
index_children = _hf_hierarchy.index_children

DUE_SOON_WINDOW_HOURS = _hf_notif.DUE_SOON_WINDOW_HOURS
MAX_NOTIFICATIONS_PER_NODE_PER_CYCLE = _hf_notif.MAX_NOTIFICATIONS_PER_NODE_PER_CYCLE
CheckinDraft = _hf_notif.CheckinDraft
build_checkin_draft = _hf_notif.build_checkin_draft


def _draft_recipient(draft: Any) -> str:
    return str(getattr(draft, "recipient_address", None) or getattr(draft, "recipient_email", "") or "").strip().lower()


def _to_notification_draft(draft: Any) -> NotificationDraft:
    if isinstance(draft, NotificationDraft):
        return draft
    return NotificationDraft(
        node_key=str(draft.node_key),
        display_name=str(draft.display_name),
        recipient_address=_draft_recipient(draft),
        channel=draft.channel,
        notification_kind=draft.notification_kind,
        checkin_url=str(draft.checkin_url),
        is_thread_linked=bool(draft.is_thread_linked),
        subject=str(draft.subject),
        text_body=str(draft.text_body),
        html_body=str(draft.html_body),
    )


def resolve_email_adapter(
    *,
    environ: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    adapter: NotificationChannelAdapter | None = None,
) -> NotificationChannelAdapter:
    """Resolve the active Core NotificationChannelAdapter (injected -> Resend -> SMTP)."""
    if adapter is not None:
        return adapter
    resend = ResendAdapter(env=environ, transport=transport)
    if resend.is_configured():
        return resend
    smtp = SmtpAdapter(env=environ)
    if smtp.is_configured():
        return smtp
    return resend

LOG = logging.getLogger(__name__)
FORECAST_CADENCE_INTERVAL = timedelta(minutes=15)


def evaluate_program_cadence(
    *,
    program: Mapping[str, Any],
    nodes: Sequence[Mapping[str, Any]],
    cycle: Mapping[str, Any],
    current_subs_by_node_key: Mapping[str, Mapping[str, Any]],
    existing_notifications: Sequence[Mapping[str, Any]],
    now_dt: datetime,
) -> list[tuple[Mapping[str, Any], str, str, CheckinDraft]]:
    """Pure deterministic planner returning `(node, kind, idempotency_key, draft)` to dispatch.

    - Skips locked cycles, inactive nodes, opted-out nodes, invalid emails, and submitted non-stale nodes.
    - Enforces at-most-once delivery per `(cycle_id, node_id, kind)` and per-cycle cap.
    """
    if str(cycle.get("status") or "").lower() == "locked":
        return []
    if not nodes:
        return []

    tz = resolve_zone(program.get("timezone"))
    tz_name = str(program.get("timezone") or "America/Chicago")
    default_offset = int(
        program.get("default_layer_offset_hours")
        if program.get("default_layer_offset_hours") is not None
        else 24
    )
    biz_days = bool(program.get("business_days_only", True))
    layer_schedules = program.get("layer_schedules") if isinstance(program.get("layer_schedules"), list) else None
    final_due_at = (parse_timestamp(cycle.get("final_due_at"), default_tz=tz) or now_dt).astimezone(tz)

    id_to_key = {str(n["node_id"]): str(n["node_key"]) for n in nodes}
    enriched = [
        {**n, "parent_key": id_to_key.get(str(n["parent_node_id"])) if n.get("parent_node_id") else None}
        for n in nodes
    ]
    node_by_key = {str(n["node_key"]): n for n in enriched}
    children_map = index_children(enriched)
    memo: dict[str, dict[str, Any]] = {}

    def _eval(nk: str) -> dict[str, Any]:
        if nk in memo:
            return memo[nk]
        nd = node_by_key[nk]
        is_rollup = str(nd.get("node_type") or "rep") == "rollup"
        kids = children_map.get(nk, ())
        child_res = [_eval(str(ch["node_key"])) for ch in kids]

        sub = current_subs_by_node_key.get(nk)
        sub_custom = (
            sub.get("custom_categories")
            if isinstance(sub, Mapping) and isinstance(sub.get("custom_categories"), Mapping)
            else {}
        )
        is_assessment_only = bool(sub_custom.get("_assessment")) and not bool(sub_custom.get("_owner_submitted"))
        owner_sub = None if is_assessment_only else sub

        child_latest: datetime | None = None
        children_complete = True
        for c in child_res:
            if c["latest_ts"] is not None and (child_latest is None or c["latest_ts"] > child_latest):
                child_latest = c["latest_ts"]
            if not c["has_submission"]:
                children_complete = False

        due_at = compute_node_due_at(
            final_due_at,
            layer_depth=int(nd.get("layer_depth") or 0),
            default_layer_offset_hours=default_offset,
            node_due_offset_hours=nd.get("due_offset_hours"),
            timezone_name=tz_name,
            business_days_only=biz_days,
            layer_schedules=layer_schedules,
        )
        status = classify_submission_status(
            submission=owner_sub,
            child_latest_submitted_at=child_latest,
            children_complete=children_complete,
            due_at=due_at,
            as_of_dt=now_dt,
            is_rollup=is_rollup,
            tz=tz,
        )
        sub_ts = parse_timestamp(owner_sub.get("submitted_at"), default_tz=tz) if owner_sub is not None else None
        latest_ts = sub_ts
        if child_latest is not None and (latest_ts is None or child_latest > latest_ts):
            latest_ts = child_latest
        res = {
            "status": status,
            "due_at": due_at,
            "has_submission": owner_sub is not None,
            "latest_ts": latest_ts,
        }
        memo[nk] = res
        return res

    for n in enriched:
        _eval(str(n["node_key"]))

    existing_keys: set[str] = set()
    sent_count_by_node: dict[str, int] = {}
    for nf in existing_notifications:
        ik = str(nf.get("idempotency_key") or "")
        if ik:
            existing_keys.add(ik)
        if str(nf.get("status") or "") in {"queued", "sent"}:
            nid_s = str(nf.get("node_id") or "")
            sent_count_by_node[nid_s] = sent_count_by_node.get(nid_s, 0) + 1

    cycle_id_s = str(cycle.get("cycle_id") or cycle.get("cycle_key") or "")
    prog_title = str(program.get("title") or "Sales Forecast")
    cyc_label = str(cycle.get("cycle_label") or cycle.get("cycle_key") or "")
    fp = str(cycle.get("fiscal_period") or "")
    due_soon_horizon = timedelta(hours=DUE_SOON_WINDOW_HOURS)

    planned: list[tuple[Mapping[str, Any], str, str, CheckinDraft]] = []
    ordered = sorted(enriched, key=lambda n: (-int(n.get("layer_depth") or 0), str(n.get("display_name") or n["node_key"])))
    for nd in ordered:
        if nd.get("is_active") is False or nd.get("notifications_enabled") is False:
            continue
        if not is_email_domain_allowed(nd.get("owner_email")):
            continue
        nk = str(nd["node_key"])
        nid_s = str(nd["node_id"])
        if sent_count_by_node.get(nid_s, 0) >= MAX_NOTIFICATIONS_PER_NODE_PER_CYCLE:
            continue

        info = memo[nk]
        st = info["status"]
        due_at: datetime = info["due_at"]
        kind: str | None = None
        if st == "stale_rollup":
            kind = "stale_rollup"
        elif st == "overdue":
            kind = "overdue"
        elif st in {"due_soon", "waiting_on_children"} and timedelta(0) <= (due_at.astimezone(UTC) - now_dt.astimezone(UTC)) <= due_soon_horizon:
            kind = "due_soon"
        if kind is None:
            continue

        idem_key = f"worker:{cycle_id_s}:{nid_s}:{kind}"
        if idem_key in existing_keys:
            continue

        draft = build_checkin_draft(
            node=nd,
            program_title=prog_title,
            cycle_label=cyc_label,
            fiscal_period=fp,
            notification_kind=kind,
            channel="email",
            due_at=due_at,
            timezone_name=tz_name,
        )
        planned.append((nd, kind, idem_key, draft))
        existing_keys.add(idem_key)
        sent_count_by_node[nid_s] = sent_count_by_node.get(nid_s, 0) + 1

    return planned


def _workspace_fy_start_month(conn, team_id: UUID) -> int:
    try:
        row = conn.execute(
            "SELECT fiscal_year_start_month FROM public.workspace_semantic_profile WHERE team_id = %s",
            (team_id,),
        ).fetchone()
        if row and row.get("fiscal_year_start_month"):
            m = int(row["fiscal_year_start_month"])
            if 1 <= m <= 12:
                return m
    except Exception:
        pass
    return DEFAULT_FY_START_MONTH


def _set_rls_team(conn, team_id: UUID | str | None) -> None:
    """Scope Postgres transaction RLS (`forkops.team_id`) for NOBYPASSRLS + FORCE RLS roles."""
    if team_id is None or not is_real_pg_connection(conn):
        return
    conn.execute(
        sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(UUID(str(team_id)))))
    )


def run_forecast_cadence_pass(
    conn,
    *,
    team_id: UUID | None = None,
    now: datetime | None = None,
    environ: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    adapter: NotificationChannelAdapter | None = None,
    max_programs: int = 50,
) -> dict[str, int]:
    """Run one idempotent weekly forecast cadence & reminder pass across active programs.

    DB reservation runs inside a short per-program advisory-locked transaction with
    explicit `SET LOCAL forkops.team_id` (required under `NOBYPASSRLS` + `FORCE RLS`);
    email dispatch runs strictly outside any open DB transaction.
    """
    now_dt = (now if now is not None else datetime.now(UTC)).astimezone(UTC)
    summary = {
        "programs_checked": 0,
        "cycles_opened": 0,
        "queued": 0,
        "sent": 0,
        "skipped_unconfigured": 0,
        "failed": 0,
    }

    if team_id is not None:
        with conn.transaction():
            _set_rls_team(conn, team_id)
            programs = list(
                conn.execute(
                    """SELECT program_id, team_id, slug, title, pipeline_id, cadence,
                              final_due_weekday, final_due_time_local, timezone,
                              default_layer_offset_hours, business_days_only,
                              primary_call_category, layer_schedules
                       FROM public.forecast_programs
                       WHERE team_id = %s AND is_active = true
                       ORDER BY updated_at DESC
                       LIMIT %s""",
                    (team_id, max(1, int(max_programs))),
                ).fetchall()
            )
    else:
        programs = list(
            conn.execute(
                """SELECT program_id, team_id, slug, title, pipeline_id, cadence,
                          final_due_weekday, final_due_time_local, timezone,
                          default_layer_offset_hours, business_days_only,
                          primary_call_category, layer_schedules
                   FROM public.forecast_programs
                   WHERE is_active = true
                   ORDER BY updated_at DESC
                   LIMIT %s""",
                (max(1, int(max_programs)),),
            ).fetchall()
        )

    to_dispatch: list[tuple[UUID, UUID, CheckinDraft]] = []

    for prog in programs:
        prog_team_id = prog["team_id"]
        program_id = prog["program_id"]
        tz = resolve_zone(prog.get("timezone"))

        with conn.transaction():
            _set_rls_team(conn, prog_team_id)
            locked = conn.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 17)) AS ok",
                (f"{prog_team_id}:{program_id}",),
            ).fetchone()
            if not locked or not locked["ok"]:
                continue

            fy_start = _workspace_fy_start_month(conn, prog_team_id)
            sched = resolve_active_cycle_schedule(
                prog,
                as_of_date=now_dt.astimezone(tz).date(),
                fy_start_month=fy_start,
            )

            summary["programs_checked"] += 1
            nodes = list(
                conn.execute(
                    """SELECT node_id, team_id, program_id, node_key, parent_node_id,
                              layer_depth, layer_label, node_type, display_name,
                              owner_email, due_offset_hours, claude_thread_url,
                              (NOT COALESCE(notifications_opted_out, false)) AS notifications_enabled,
                              is_active
                       FROM public.forecast_hierarchy_nodes
                       WHERE team_id = %s AND program_id = %s AND is_active = true""",
                    (prog_team_id, program_id),
                ).fetchall()
            )
            if not nodes:
                continue

            cyc = conn.execute(
                """SELECT cycle_id, fiscal_period, cycle_key, cycle_label,
                          cycle_week_index, final_due_at, status
                   FROM public.forecast_cycles
                   WHERE team_id = %s AND program_id = %s
                     AND fiscal_period = %s AND cycle_key = %s""",
                (prog_team_id, program_id, sched.fiscal_period, sched.cycle_key),
            ).fetchone()
            if cyc is None:
                cyc = conn.execute(
                    """INSERT INTO public.forecast_cycles
                       (team_id, program_id, fiscal_period, cycle_key, cycle_label,
                        cycle_week_index, final_due_at, status)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, 'open')
                       ON CONFLICT (team_id, program_id, fiscal_period, cycle_key) DO NOTHING
                       RETURNING cycle_id, fiscal_period, cycle_key, cycle_label,
                                 cycle_week_index, final_due_at, status""",
                    (
                        prog_team_id,
                        program_id,
                        sched.fiscal_period,
                        sched.cycle_key,
                        sched.cycle_label,
                        sched.cycle_week_index,
                        sched.final_due_at,
                    ),
                ).fetchone()
                if cyc is not None:
                    summary["cycles_opened"] += 1
                else:
                    cyc = conn.execute(
                        """SELECT cycle_id, fiscal_period, cycle_key, cycle_label,
                                  cycle_week_index, final_due_at, status
                           FROM public.forecast_cycles
                           WHERE team_id = %s AND program_id = %s
                             AND fiscal_period = %s AND cycle_key = %s""",
                        (prog_team_id, program_id, sched.fiscal_period, sched.cycle_key),
                    ).fetchone()
            if cyc is None or str(cyc.get("status") or "").lower() == "locked":
                continue

            node_id_to_key = {str(n["node_id"]): str(n["node_key"]) for n in nodes}
            sub_rows = conn.execute(
                """SELECT node_id, submitted_at, custom_categories, version
                   FROM public.forecast_submissions
                   WHERE team_id = %s AND cycle_id = %s AND is_current = true""",
                (prog_team_id, cyc["cycle_id"]),
            ).fetchall()
            subs_by_key = {
                node_id_to_key[str(sr["node_id"])]: dict(sr)
                for sr in sub_rows
                if str(sr["node_id"]) in node_id_to_key
            }

            existing_notifs = list(
                conn.execute(
                    """SELECT node_id, idempotency_key, status
                       FROM public.forecast_notifications_ledger
                       WHERE team_id = %s AND cycle_id = %s""",
                    (prog_team_id, cyc["cycle_id"]),
                ).fetchall()
            )

            planned = evaluate_program_cadence(
                program=prog,
                nodes=nodes,
                cycle=cyc,
                current_subs_by_node_key=subs_by_key,
                existing_notifications=existing_notifs,
                now_dt=now_dt,
            )

            for nd, kind, idem_key, draft in planned:
                nid = uuid4()
                ins = conn.execute(
                    """INSERT INTO public.forecast_notifications_ledger
                       (notification_id, team_id, program_id, cycle_id, node_id, node_key,
                        recipient_email, channel, notification_kind, trigger_source,
                        idempotency_key, checkin_url, status, created_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'worker_cadence', %s, %s, 'queued', %s)
                       ON CONFLICT (team_id, cycle_id, node_id, idempotency_key) DO NOTHING
                       RETURNING notification_id""",
                    (
                        nid,
                        prog_team_id,
                        program_id,
                        cyc["cycle_id"],
                        nd["node_id"],
                        draft.node_key,
                        _draft_recipient(draft),
                        draft.channel,
                        kind,
                        idem_key,
                        draft.checkin_url,
                        now_dt,
                    ),
                ).fetchone()
                if ins is not None:
                    summary["queued"] += 1
                    to_dispatch.append((prog_team_id, ins["notification_id"], draft))

    if not to_dispatch:
        return summary

    # Out-of-transaction dispatch via canonical Core NotificationChannelAdapter (Resend / SMTP / injected)
    email_adapter = resolve_email_adapter(environ=environ, transport=transport, adapter=adapter)
    for prog_team_id, nid, draft in to_dispatch:
        outcome = email_adapter.send(_to_notification_draft(draft))
        dispatched_at = datetime.now(UTC)
        if outcome.status == "sent":
            summary["sent"] += 1
        elif outcome.status == "skipped_unconfigured":
            summary["skipped_unconfigured"] += 1
        else:
            summary["failed"] += 1
        try:
            with conn.transaction():
                _set_rls_team(conn, prog_team_id)
                conn.execute(
                    """UPDATE public.forecast_notifications_ledger
                       SET status = %s, provider_message_id = %s, dispatched_at = %s
                       WHERE team_id = %s AND notification_id = %s""",
                    (outcome.status, outcome.provider_message_id, dispatched_at, prog_team_id, nid),
                )
        except Exception:
            LOG.warning("Failed updating forecast_notifications status notification_id=%s", nid)

    if summary["queued"] > 0:
        event(
            LOG,
            "forecast_cadence_dispatched",
            programs_checked=summary["programs_checked"],
            cycles_opened=summary["cycles_opened"],
            sent=summary["sent"],
            skipped_unconfigured=summary["skipped_unconfigured"],
            failed=summary["failed"],
        )
    return summary
