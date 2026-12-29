"""Transactional Postgres & MCP service for Clari-like human forecast programs, submissions, and cycle locks."""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID, uuid4

from psycopg import sql
from psycopg.types.json import Jsonb

from forkops_core.db.reader import QueryError
from forkops_core.observability.db_tls import connect_postgres
from forkops_core.packages.access import AccessDeniedError
from forkops_core.packages.access import require_attributed_actor as _require_attributed_actor
from forkops_core.packages.access import require_owner as _require_actor_owner
from forkops_core.packages.engine_helpers import (
    fiscal_quarter_label,
    is_real_pg_connection,
    load_effective_goals_bundle,
    load_engine_semantic_profile,
    project_engine_deals,
    stage_class,
    to_date,
)
from forkops_core.packages.official import import_official_engine
from forkops_core.time import DEFAULT_FY_START_MONTH, period_bounds

_hf_cadence = import_official_engine("sales_forecast", "cadence")
_hf_hierarchy = import_official_engine("sales_forecast", "hierarchy")
_hf_ml = import_official_engine("sales_forecast", "ml")
_hf_notif = import_official_engine("sales_forecast", "notifications")
_hf_rollup = import_official_engine("sales_forecast", "rollup")
normalize_primary_category = _hf_rollup.normalize_primary_category
resolve_category_labels = _hf_rollup.resolve_category_labels
validate_category_labels = _hf_rollup.validate_category_labels

VALID_CADENCES = _hf_cadence.VALID_CADENCES
CadenceError = _hf_cadence.CadenceError
classify_submission_status = _hf_cadence.classify_submission_status
compute_node_due_at = _hf_cadence.compute_node_due_at
parse_local_time = _hf_cadence.parse_local_time
parse_timestamp = _hf_cadence.parse_timestamp
resolve_active_cycle_schedule = _hf_cadence.resolve_active_cycle_schedule
resolve_zone = _hf_cadence.resolve_zone
validate_layer_schedules = _hf_cadence.validate_layer_schedules

HierarchyError = _hf_hierarchy.HierarchyError
build_auto_derived_hierarchy = _hf_hierarchy.build_auto_derived_hierarchy
descendant_node_keys = _hf_hierarchy.descendant_node_keys
filter_hierarchy_for_row_scope = _hf_hierarchy.filter_hierarchy_for_row_scope
index_children = _hf_hierarchy.index_children
normalize_email = _hf_hierarchy.normalize_email
resolve_claude_checkin_url = _hf_hierarchy.resolve_claude_checkin_url
validate_claude_thread_url = _hf_hierarchy.validate_claude_thread_url
validate_hierarchy_nodes = _hf_hierarchy.validate_hierarchy_nodes

MANUAL_NUDGE_COOLDOWN_HOURS = _hf_notif.MANUAL_NUDGE_COOLDOWN_HOURS
MAX_NOTIFICATIONS_PER_NODE_PER_CYCLE = _hf_notif.MAX_NOTIFICATIONS_PER_NODE_PER_CYCLE
CheckinDraft = _hf_notif.CheckinDraft
NotificationError = _hf_notif.NotificationError
build_checkin_draft = _hf_notif.build_checkin_draft
get_channel_adapter = _hf_notif.get_channel_adapter
is_valid_recipient_email = _hf_notif.is_valid_recipient_email

ZERO = _hf_rollup.ZERO
_dec = _hf_rollup._dec
_dec_opt = _hf_rollup._dec_opt
_r2 = _hf_rollup._r2
_submission_primary_call = _hf_rollup._submission_primary_call
compute_node_bottom_up_totals = _hf_rollup.compute_node_bottom_up_totals


@dataclass(frozen=True)
class _AccessCtx:
    role: str
    user_id: UUID | None
    email: str | None


class _PackageAccessShim:
    @staticmethod
    def resolve_workspace_access(reader) -> _AccessCtx:
        actor = getattr(reader, "actor", None)
        if actor is not None:
            return _AccessCtx(role=actor.actor_role, user_id=actor.actor_user_id, email=actor.actor_email)
        return _AccessCtx(
            role=str(getattr(reader, "actor_role", "owner") or "owner"),
            user_id=getattr(reader, "user_id", None),
            email=getattr(reader, "actor_email", None),
        )

    @staticmethod
    def require_attributed(reader, *, action: str = "perform this action") -> _AccessCtx:
        actor = getattr(reader, "actor", None)
        if actor is not None:
            _require_attributed_actor(actor, action=action)
            return _AccessCtx(role=actor.actor_role, user_id=actor.actor_user_id, email=actor.actor_email)
        email = getattr(reader, "actor_email", None)
        uid = getattr(reader, "user_id", None)
        if not (isinstance(email, str) and email.strip()) and uid is None:
            raise AccessDeniedError(
                f"An attributed actor identity (actor_email or actor_user_id) is required to {action}."
            )
        return _AccessCtx(
            role=str(getattr(reader, "actor_role", "owner") or "owner"),
            user_id=uid,
            email=email,
        )

    @staticmethod
    def require_owner(reader, *, action: str = "perform this action") -> _AccessCtx:
        actor = getattr(reader, "actor", None)
        if actor is not None:
            _require_actor_owner(actor, action=action)
            _require_attributed_actor(actor, action=action)
            return _AccessCtx(role=actor.actor_role, user_id=actor.actor_user_id, email=actor.actor_email)
        role = str(getattr(reader, "actor_role", "owner") or "owner")
        if role != "owner":
            raise AccessDeniedError(f"Only workspace owners can {action}.")
        return _PackageAccessShim.require_attributed(reader, action=action)


package_access = _PackageAccessShim()

SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
VALID_SOURCES: frozenset[str] = frozenset({"human_mcp", "hubspot_baseline", "carry_forward", "call_override"})
VALID_SUBMISSION_KINDS: frozenset[str] = frozenset({"submission", "assessment"})
VALID_ACTIONS: frozenset[str] = frozenset({"configure", "submit", "lock", "link_thread", "nudge"})
VALID_ACTION_STATUSES: frozenset[str] = frozenset({"open", "done", "cancelled"})
VALID_INSIGHT_TAGS: frozenset[str] = frozenset({"competitor", "pricing", "product", "timing", "general"})
MAX_BULK_NUDGE_BATCH = 60
MAX_FORECAST_AMOUNT = Decimal("100000000000000")  # < 10^14, matching MAX_ABS_GOAL_AMOUNT (F-13)


def _parse_money_opt(value: Any, field: str) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise QueryError(f"{field} must be a non-negative number.")
    raw = str(value).strip().replace("$", "").replace(",", "")
    try:
        d = Decimal(raw)
    except (InvalidOperation, ValueError):
        raise QueryError(f"{field} must be a valid numeric amount.") from None
    if not d.is_finite() or d < ZERO:
        raise QueryError(f"{field} must be a finite non-negative amount.")
    if d >= MAX_FORECAST_AMOUNT:
        raise QueryError(f"{field} must be less than 100 trillion (1e14).")
    return d


def _validate_deal_verdicts(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 200:
        raise QueryError("deal_verdicts must be a list of at most 200 deal items.")
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise QueryError(f"deal_verdicts[{idx}] must be an object.")
        hid = str(item.get("hubspot_id") or "").strip()
        if not hid:
            raise QueryError(f"deal_verdicts[{idx}] requires hubspot_id.")
        entry: dict[str, Any] = {"hubspot_id": hid}
        for key in ("category", "note", "expected_close_date", "risk_status", "confidence"):
            if item.get(key) not in (None, ""):
                entry[key] = str(item[key]).strip()[:500]
        out.append(entry)
    return out


def _stable_action_id(owner_email: str | None, deal_hid: str | None, action_txt: str) -> str:
    raw = f"{(owner_email or '').strip().lower()}|{(deal_hid or '').strip()}|{action_txt.strip().lower()}"
    return f"act_{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:12]}"


def _validate_call_actions(
    raw: Any,
    *,
    existing: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 100:
        raise QueryError("call_actions must be a list of at most 100 items.")
    existing_by_id: dict[str, dict[str, Any]] = {}
    for ex in existing or ():
        if not isinstance(ex, Mapping):
            continue
        ex_act = str(ex.get("action") or "").strip()
        if not ex_act:
            continue
        ex_owner = normalize_email(ex.get("owner_email"))
        ex_deal = str(ex.get("deal_hubspot_id") or ex.get("hubspot_id") or "").strip() or None
        ex_id = str(ex.get("id") or "").strip() or _stable_action_id(ex_owner, ex_deal, ex_act)
        existing_by_id[ex_id] = {**dict(ex), "id": ex_id}

    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise QueryError(f"call_actions[{idx}] must be an object.")
        raw_id = str(item.get("id") or "").strip()[:64]
        matched_prev = existing_by_id.get(raw_id) if raw_id else None
        action_txt = str(item.get("action") or (matched_prev.get("action") if matched_prev else "") or "").strip()
        if not action_txt:
            raise QueryError(f"call_actions[{idx}] requires non-empty action text.")
        raw_status = str(item.get("status") or (matched_prev.get("status") if matched_prev else "open") or "open").strip().lower()[:32]
        if raw_status not in VALID_ACTION_STATUSES:
            raise QueryError(
                f"call_actions[{idx}].status must be one of: {', '.join(sorted(VALID_ACTION_STATUSES))}."
            )
        owner_em = normalize_email(item.get("owner_email")) or (
            normalize_email(matched_prev.get("owner_email")) if matched_prev else None
        )
        deal_hid = str(
            item.get("deal_hubspot_id")
            or item.get("hubspot_id")
            or (matched_prev.get("deal_hubspot_id") or matched_prev.get("hubspot_id") if matched_prev else "")
            or ""
        ).strip()[:128] or None
        act_id = raw_id or _stable_action_id(owner_em, deal_hid, action_txt)
        entry: dict[str, Any] = {
            "id": act_id,
            "action": action_txt[:500],
            "status": raw_status,
        }
        if owner_em:
            entry["owner_email"] = owner_em
        if deal_hid:
            entry["deal_hubspot_id"] = deal_hid
        for key in ("due_date", "play_id"):
            val = item.get(key) if item.get(key) not in (None, "") else (matched_prev.get(key) if matched_prev else None)
            if val not in (None, ""):
                entry[key] = str(val).strip()[:128]
        out.append(entry)
    return out


def _merge_call_actions(
    existing: Sequence[Mapping[str, Any]] | None,
    incoming: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Non-destructively merge incoming call_actions by id or normalized (owner, deal, action)."""
    merged: list[dict[str, Any]] = []
    idx_by_id: dict[str, int] = {}
    idx_by_sig: dict[tuple[str, str, str], int] = {}

    def _norm_existing(item: Mapping[str, Any]) -> dict[str, Any] | None:
        act_txt = str(item.get("action") or "").strip()
        if not act_txt:
            return None
        owner_em = normalize_email(item.get("owner_email"))
        deal_hid = str(item.get("deal_hubspot_id") or item.get("hubspot_id") or "").strip() or None
        act_id = str(item.get("id") or "").strip()[:64] or _stable_action_id(owner_em, deal_hid, act_txt)
        out_item: dict[str, Any] = {
            "id": act_id,
            "action": act_txt[:500],
            "status": str(item.get("status") or "open").strip().lower()[:32],
        }
        if owner_em:
            out_item["owner_email"] = owner_em
        if deal_hid:
            out_item["deal_hubspot_id"] = deal_hid
        for key in ("due_date", "play_id"):
            if item.get(key) not in (None, ""):
                out_item[key] = str(item[key]).strip()[:128]
        return out_item

    for ex in existing or ():
        if not isinstance(ex, Mapping):
            continue
        norm = _norm_existing(ex)
        if norm is None:
            continue
        sig = (norm.get("owner_email") or "", norm.get("deal_hubspot_id") or "", norm["action"].lower())
        if norm["id"] in idx_by_id:
            merged[idx_by_id[norm["id"]]] = norm
        elif sig in idx_by_sig:
            merged[idx_by_sig[sig]] = norm
        else:
            pos = len(merged)
            merged.append(norm)
            idx_by_id[norm["id"]] = pos
            idx_by_sig[sig] = pos

    for inc in incoming:
        if not isinstance(inc, Mapping):
            continue
        norm = _norm_existing(inc)
        if norm is None:
            continue
        sig = (norm.get("owner_email") or "", norm.get("deal_hubspot_id") or "", norm["action"].lower())
        if norm["id"] in idx_by_id:
            pos = idx_by_id[norm["id"]]
            merged[pos] = norm
            idx_by_sig[sig] = pos
        elif sig in idx_by_sig:
            pos = idx_by_sig[sig]
            merged[pos] = norm
            idx_by_id[norm["id"]] = pos
        else:
            pos = len(merged)
            merged.append(norm)
            idx_by_id[norm["id"]] = pos
            idx_by_sig[sig] = pos

    return merged[-100:]


def _merge_field_insights(
    existing: Sequence[Mapping[str, Any]] | None,
    incoming: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Non-destructively append incoming field_insights, deduplicating by (tag, note, deal_hubspot_id)."""
    merged: list[dict[str, Any]] = []
    idx_by_sig: dict[tuple[str, str, str], int] = {}
    for src in (*(existing or ()), *incoming):
        if not isinstance(src, Mapping):
            continue
        note_txt = str(src.get("note") or "").strip()[:280]
        if not note_txt:
            continue
        tag = str(src.get("tag") or "general").strip().lower()
        deal_hid = str(src.get("deal_hubspot_id") or "").strip()[:128]
        entry: dict[str, Any] = {"tag": tag, "note": note_txt}
        if deal_hid:
            entry["deal_hubspot_id"] = deal_hid
        sig = (tag, note_txt.lower(), deal_hid)
        if sig in idx_by_sig:
            merged[idx_by_sig[sig]] = entry
        else:
            idx_by_sig[sig] = len(merged)
            merged.append(entry)
    return merged[-20:]


def _validate_field_insights(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 20:
        raise QueryError("field_insights must be a list of at most 20 items.")
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise QueryError(f"field_insights[{idx}] must be an object.")
        note_txt = str(item.get("note") or "").strip()
        if not note_txt:
            raise QueryError(f"field_insights[{idx}] requires non-empty note text.")
        tag = str(item.get("tag") or "general").strip().lower()
        if tag not in VALID_INSIGHT_TAGS:
            raise QueryError(
                f"field_insights[{idx}].tag must be one of: {', '.join(sorted(VALID_INSIGHT_TAGS))}."
            )
        entry: dict[str, Any] = {
            "tag": tag,
            "note": note_txt[:280],
        }
        if item.get("deal_hubspot_id") not in (None, ""):
            entry["deal_hubspot_id"] = str(item["deal_hubspot_id"]).strip()[:128]
        out.append(entry)
    return out


def _stub_store(reader):
    conn = getattr(reader, "conn", None)
    if hasattr(reader, "forecast_programs"):
        return reader
    if hasattr(conn, "forecast_programs"):
        return conn
    return None


def _ensure_stub_lists(stub) -> None:
    for attr in (
        "forecast_programs",
        "forecast_hierarchy_nodes",
        "forecast_cycles",
        "forecast_submissions",
        "forecast_notifications",
    ):
        if not hasattr(stub, attr) or getattr(stub, attr) is None:
            setattr(stub, attr, [])


def _now_utc(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)


def configure_forecast_program(
    reader,
    *,
    program: str = "default",
    title: str | None = None,
    pipeline_id: str | None = None,
    cadence: str = "weekly",
    final_due_weekday: int = 2,
    final_due_time_local: str = "17:00",
    timezone: str | None = None,
    default_layer_offset_hours: int = 24,
    business_days_only: bool = True,
    primary_call_category: str = "most_likely",
    categories: Sequence[str] | None = None,
    category_labels: Any = None,
    hubspot_category_map: Mapping[str, str] | None = None,
    layer_schedules: Sequence[Mapping[str, Any]] | None = None,
    nodes: Sequence[Mapping[str, Any]] | None = None,
    updated_by: UUID | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Owner-only configuration of a workspace's forecast cadence, cascading deadlines, and N-layer org tree."""
    ctx = package_access.require_owner(reader, action="configuring forecast programs")
    actor_uid = updated_by or ctx.user_id

    slug = str(program or "default").strip().lower()
    if not SLUG_RE.fullmatch(slug):
        raise QueryError("program slug must match ^[a-z][a-z0-9_-]{0,63}$.")
    clean_title = str(title or "Sales Forecast").strip()[:128]
    if not clean_title:
        raise QueryError("title must be non-empty.")

    clean_cadence = str(cadence or "weekly").strip().lower()
    if clean_cadence not in VALID_CADENCES:
        raise QueryError(f"cadence must be one of: {', '.join(sorted(VALID_CADENCES))}.")

    if isinstance(final_due_weekday, bool) or not isinstance(final_due_weekday, int) or not (0 <= final_due_weekday <= 6):
        raise QueryError("final_due_weekday must be an integer 0..6 (0=Mon..6=Sun).")

    due_time = parse_local_time(final_due_time_local)
    # If caller supplies explicit layer_schedules including depth 0, sync final_due_* cleanly
    if isinstance(layer_schedules, Sequence) and not isinstance(layer_schedules, (str, bytes)):
        depth0 = next(
            (item for item in layer_schedules if isinstance(item, Mapping) and item.get("layer_depth") == 0),
            None,
        )
        if depth0 is not None:
            if isinstance(depth0.get("due_weekday"), int) and not isinstance(depth0.get("due_weekday"), bool):
                final_due_weekday = int(depth0["due_weekday"])
            if depth0.get("due_time_local") not in (None, ""):
                due_time = parse_local_time(depth0["due_time_local"], default=due_time)

    try:
        validated_layer_schedules = validate_layer_schedules(
            layer_schedules,
            final_due_weekday=final_due_weekday,
            final_due_time_local=due_time,
        )
    except CadenceError as exc:
        raise QueryError(str(exc)) from None

    tz_name = str(timezone or "America/Chicago").strip() or "America/Chicago"
    tz = resolve_zone(tz_name)
    tz_name = tz.key

    if (
        isinstance(default_layer_offset_hours, bool)
        or not isinstance(default_layer_offset_hours, int)
        or not (0 <= default_layer_offset_hours <= 168)
    ):
        raise QueryError("default_layer_offset_hours must be an integer between 0 and 168.")

    clean_primary = normalize_primary_category(primary_call_category)
    if clean_primary not in {"commit", "most_likely", "best_case"}:
        raise QueryError("primary_call_category must be one of: worst_case, commit, most_likely, best_case.")

    try:
        validated_category_labels = validate_category_labels(category_labels)
    except ValueError as exc:
        raise QueryError(str(exc)) from None

    clean_cats = [str(c).strip().lower() for c in (categories or ["worst_case", "most_likely", "best_case"]) if str(c).strip()]
    if not clean_cats:
        clean_cats = ["worst_case", "most_likely", "best_case"]

    default_hs_map = {
        "commit": "commit",
        "bestcase": "best_case",
        "best_case": "best_case",
        "most_likely": "most_likely",
        "pipeline": "pipeline",
        "omitted": "omitted",
    }
    clean_hs_map = {
        str(k).strip().lower(): str(v).strip().lower()
        for k, v in (hubspot_category_map or default_hs_map).items()
        if str(k).strip() and str(v).strip()
    }

    validated_nodes: list[dict[str, Any]] | None = None
    if nodes is not None:
        try:
            validated_nodes = validate_hierarchy_nodes(nodes)
        except HierarchyError as exc:
            raise QueryError(str(exc)) from None

    now_dt = _now_utc(now)
    profile = load_engine_semantic_profile(reader)
    fy_start_month = int(profile.get("fiscal_year_start_month") or DEFAULT_FY_START_MONTH)

    stub = _stub_store(reader)
    if stub is not None:
        _ensure_stub_lists(stub)
        existing_prog = next(
            (p for p in stub.forecast_programs if str(p.get("slug") or "") == slug),
            None,
        )
        if existing_prog is None:
            pid = uuid4()
            prog_rec = {
                "program_id": pid,
                "team_id": reader.team_id,
                "slug": slug,
                "title": clean_title,
                "pipeline_id": pipeline_id,
                "cadence": clean_cadence,
                "final_due_weekday": final_due_weekday,
                "final_due_time_local": due_time.strftime("%H:%M:%S"),
                "timezone": tz_name,
                "default_layer_offset_hours": default_layer_offset_hours,
                "business_days_only": bool(business_days_only),
                "primary_call_category": clean_primary,
                "categories": clean_cats,
                "hubspot_category_map": clean_hs_map,
                "layer_schedules": validated_layer_schedules,
                "config": {"category_labels": validated_category_labels} if validated_category_labels is not None else {},
                "is_active": True,
                "updated_at": now_dt,
                "updated_by": str(actor_uid) if actor_uid is not None else ctx.email,
            }
            stub.forecast_programs.append(prog_rec)
        else:
            pid = existing_prog["program_id"]
            existing_prog.update({
                "title": clean_title,
                "pipeline_id": pipeline_id,
                "cadence": clean_cadence,
                "final_due_weekday": final_due_weekday,
                "final_due_time_local": due_time.strftime("%H:%M:%S"),
                "timezone": tz_name,
                "default_layer_offset_hours": default_layer_offset_hours,
                "business_days_only": bool(business_days_only),
                "primary_call_category": clean_primary,
                "categories": clean_cats,
                "hubspot_category_map": clean_hs_map,
                "layer_schedules": validated_layer_schedules if layer_schedules is not None else list(existing_prog.get("layer_schedules") or []),
                "config": (
                    {**(existing_prog.get("config") if isinstance(existing_prog.get("config"), Mapping) else {}), "category_labels": validated_category_labels}
                    if validated_category_labels is not None
                    else dict(existing_prog.get("config") or {})
                ),
                "is_active": True,
                "updated_at": now_dt,
                "updated_by": str(actor_uid) if actor_uid is not None else ctx.email,
            })
            prog_rec = existing_prog

        if validated_nodes is not None:
            existing_by_key = {
                str(n["node_key"]): n
                for n in stub.forecast_hierarchy_nodes
                if str(n.get("program_id")) == str(pid)
            }
            incoming_keys = {n["node_key"] for n in validated_nodes}
            for old_key, old_node in existing_by_key.items():
                if old_key not in incoming_keys and old_node.get("is_active", True):
                    old_node["is_active"] = False
                    old_node["effective_to"] = now_dt.date()

            key_to_id: dict[str, UUID] = {}
            for vn in validated_nodes:
                if vn["node_key"] in existing_by_key:
                    nid = existing_by_key[vn["node_key"]]["node_id"]
                else:
                    nid = uuid4()
                key_to_id[vn["node_key"]] = nid

            for vn in validated_nodes:
                parent_id = key_to_id.get(vn["parent_key"]) if vn["parent_key"] else None
                prev_node = existing_by_key.get(vn["node_key"])
                resolved_thread_url = (
                    vn["claude_thread_url"]
                    if vn.get("_claude_thread_url_provided")
                    else (prev_node.get("claude_thread_url") if prev_node else None)
                )
                rec = {
                    "node_id": key_to_id[vn["node_key"]],
                    "team_id": reader.team_id,
                    "program_id": pid,
                    "node_key": vn["node_key"],
                    "parent_node_id": parent_id,
                    "parent_key": vn["parent_key"],
                    "layer_depth": vn["layer_depth"],
                    "layer_label": vn["layer_label"],
                    "node_type": vn["node_type"],
                    "display_name": vn["display_name"],
                    "owner_email": vn["owner_email"],
                    "segment_filter": vn["segment_filter"],
                    "pipeline_id": vn["pipeline_id"],
                    "due_offset_hours": vn["due_offset_hours"],
                    "claude_thread_url": resolved_thread_url,
                    "is_active": vn["is_active"],
                    "effective_from": now_dt.date(),
                    "effective_to": None if vn["is_active"] else now_dt.date(),
                }
                if vn["node_key"] in existing_by_key:
                    existing_by_key[vn["node_key"]].update(rec)
                else:
                    stub.forecast_hierarchy_nodes.append(rec)

        active_nodes = [
            dict(n)
            for n in stub.forecast_hierarchy_nodes
            if str(n.get("program_id")) == str(pid) and n.get("is_active", True)
        ]
    elif is_real_pg_connection(reader.conn):
        conn = reader.conn
        cfg_patch = {"category_labels": validated_category_labels} if validated_category_labels is not None else {}
        # F-14: Capture existing program/hierarchy snapshot for append-only audit log before mutation.
        prev_prog_row = conn.execute(
            """SELECT program_id, slug, title, pipeline_id, cadence, final_due_weekday,
                      final_due_time_local, timezone, default_layer_offset_hours,
                      business_days_only, primary_call_category, categories,
                      hubspot_category_map, layer_schedules, config
               FROM public.forecast_programs
               WHERE team_id = %s AND slug = %s""",
            (reader.team_id, slug),
        ).fetchone()
        before_snapshot: dict[str, Any] | None = None
        if prev_prog_row is not None:
            prev_nodes_rows = conn.execute(
                """SELECT node_key, layer_depth, layer_label, node_type, display_name, owner_email, due_offset_hours
                   FROM public.forecast_hierarchy_nodes
                   WHERE team_id = %s AND program_id = %s AND is_active = true
                   ORDER BY layer_depth ASC, node_key ASC""",
                (reader.team_id, prev_prog_row["program_id"]),
            ).fetchall()
            before_snapshot = {
                "program": {
                    "slug": str(prev_prog_row["slug"]),
                    "title": str(prev_prog_row["title"]),
                    "cadence": str(prev_prog_row["cadence"]),
                    "final_due_weekday": int(prev_prog_row["final_due_weekday"]),
                    "final_due_time_local": str(prev_prog_row["final_due_time_local"]),
                    "timezone": str(prev_prog_row["timezone"]),
                    "default_layer_offset_hours": int(prev_prog_row["default_layer_offset_hours"]),
                    "primary_call_category": str(prev_prog_row["primary_call_category"]),
                    "layer_schedules": list(prev_prog_row.get("layer_schedules") or []),
                },
                "active_nodes": [dict(r) for r in prev_nodes_rows],
            }

        row = conn.execute(
            """INSERT INTO public.forecast_programs
                 (team_id, slug, title, pipeline_id, cadence, final_due_weekday,
                  final_due_time_local, timezone, default_layer_offset_hours,
                  business_days_only, primary_call_category, categories,
                  hubspot_category_map, layer_schedules, config, is_active, updated_at, updated_by)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true, %s, %s)
               ON CONFLICT (team_id, slug) DO UPDATE SET
                 title = EXCLUDED.title,
                 pipeline_id = EXCLUDED.pipeline_id,
                 cadence = EXCLUDED.cadence,
                 final_due_weekday = EXCLUDED.final_due_weekday,
                 final_due_time_local = EXCLUDED.final_due_time_local,
                 timezone = EXCLUDED.timezone,
                 default_layer_offset_hours = EXCLUDED.default_layer_offset_hours,
                 business_days_only = EXCLUDED.business_days_only,
                 primary_call_category = EXCLUDED.primary_call_category,
                 categories = EXCLUDED.categories,
                 hubspot_category_map = EXCLUDED.hubspot_category_map,
                 layer_schedules = CASE WHEN %s THEN EXCLUDED.layer_schedules ELSE public.forecast_programs.layer_schedules END,
                 config = CASE WHEN %s THEN COALESCE(public.forecast_programs.config, '{}'::jsonb) || EXCLUDED.config ELSE public.forecast_programs.config END,
                 is_active = true,
                 updated_at = EXCLUDED.updated_at,
                 updated_by = EXCLUDED.updated_by
               RETURNING program_id, slug, title, pipeline_id, cadence, final_due_weekday,
                         final_due_time_local, timezone, default_layer_offset_hours,
                         business_days_only, primary_call_category, categories,
                         hubspot_category_map, layer_schedules, config""",
            (
                reader.team_id,
                slug,
                clean_title,
                pipeline_id,
                clean_cadence,
                final_due_weekday,
                due_time,
                tz_name,
                default_layer_offset_hours,
                bool(business_days_only),
                clean_primary,
                Jsonb(clean_cats),
                Jsonb(clean_hs_map),
                Jsonb(validated_layer_schedules),
                Jsonb(cfg_patch),
                now_dt,
                str(actor_uid) if actor_uid is not None else ctx.email,
                layer_schedules is not None,
                validated_category_labels is not None,
            ),
        ).fetchone()
        prog_rec = dict(row)
        pid = prog_rec["program_id"]

        if validated_nodes is not None:
            incoming_keys = [n["node_key"] for n in validated_nodes]
            conn.execute(
                """UPDATE public.forecast_hierarchy_nodes
                   SET is_active = false, effective_to = CURRENT_DATE, updated_at = %s
                   WHERE team_id = %s AND program_id = %s AND NOT (node_key = ANY(%s)) AND is_active = true""",
                (now_dt, reader.team_id, pid, incoming_keys),
            )
            # Upsert nodes depth-first (validated_nodes is sorted by layer_depth ASC) so parent_node_id exists!
            key_to_id = {}
            for vn in validated_nodes:
                parent_id = key_to_id.get(vn["parent_key"]) if vn["parent_key"] else None
                nrow = conn.execute(
                    """INSERT INTO public.forecast_hierarchy_nodes
                         (team_id, program_id, node_key, parent_node_id, layer_depth, layer_label,
                          node_type, display_name, owner_email, segment_filter, pipeline_id,
                          due_offset_hours, claude_thread_url, is_active, effective_to, updated_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (team_id, program_id, node_key) WHERE effective_to IS NULL DO UPDATE SET
                         parent_node_id = EXCLUDED.parent_node_id,
                         layer_depth = EXCLUDED.layer_depth,
                         layer_label = EXCLUDED.layer_label,
                         node_type = EXCLUDED.node_type,
                         display_name = EXCLUDED.display_name,
                         owner_email = EXCLUDED.owner_email,
                         segment_filter = EXCLUDED.segment_filter,
                         pipeline_id = EXCLUDED.pipeline_id,
                         due_offset_hours = EXCLUDED.due_offset_hours,
                         claude_thread_url = CASE
                           WHEN %s THEN EXCLUDED.claude_thread_url
                           ELSE public.forecast_hierarchy_nodes.claude_thread_url
                         END,
                         is_active = EXCLUDED.is_active,
                         effective_to = EXCLUDED.effective_to,
                         updated_at = EXCLUDED.updated_at
                       RETURNING node_id""",
                    (
                        reader.team_id,
                        pid,
                        vn["node_key"],
                        parent_id,
                        vn["layer_depth"],
                        vn["layer_label"],
                        vn["node_type"],
                        vn["display_name"],
                        vn["owner_email"],
                        vn["segment_filter"],
                        vn["pipeline_id"],
                        vn["due_offset_hours"],
                        vn["claude_thread_url"],
                        vn["is_active"],
                        None if vn["is_active"] else now_dt.date(),
                        now_dt,
                        bool(vn.get("_claude_thread_url_provided")),
                    ),
                ).fetchone()
                key_to_id[vn["node_key"]] = nrow["node_id"]

        active_nodes = [
            dict(r)
            for r in conn.execute(
                """SELECT node_id, node_key, parent_node_id, layer_depth, layer_label,
                          node_type, display_name, owner_email, due_offset_hours, claude_thread_url
                   FROM public.forecast_hierarchy_nodes
                   WHERE team_id = %s AND program_id = %s AND is_active = true
                   ORDER BY layer_depth ASC, display_name ASC, node_key ASC""",
                (reader.team_id, pid),
            ).fetchall()
        ]
        # F-14: Append immutable audit log entry for every forecast hierarchy / cadence update.
        audit_action = "update_hierarchy" if validated_nodes is not None else "update_cadence"
        if before_snapshot is None:
            audit_action = "configure_program"
        after_snapshot = {
            "program": {
                "slug": str(prog_rec["slug"]),
                "title": str(prog_rec["title"]),
                "cadence": str(prog_rec["cadence"]),
                "final_due_weekday": int(prog_rec["final_due_weekday"]),
                "final_due_time_local": str(prog_rec["final_due_time_local"]),
                "timezone": str(prog_rec["timezone"]),
                "default_layer_offset_hours": int(prog_rec["default_layer_offset_hours"]),
                "primary_call_category": str(prog_rec["primary_call_category"]),
                "layer_schedules": list(prog_rec.get("layer_schedules") or []),
            },
            "active_nodes": [
                {
                    "node_key": str(n["node_key"]),
                    "layer_depth": int(n["layer_depth"]),
                    "layer_label": str(n["layer_label"]),
                    "node_type": str(n["node_type"]),
                    "display_name": str(n["display_name"]),
                    "owner_email": n.get("owner_email"),
                    "due_offset_hours": int(n["due_offset_hours"]) if n.get("due_offset_hours") is not None else None,
                }
                for n in active_nodes
            ],
        }
        audit_table = conn.execute(
            "SELECT to_regclass('public.forecast_config_audit_log') AS tbl"
        ).fetchone()
        if audit_table and audit_table.get("tbl") is not None:
            conn.execute(
                """INSERT INTO public.forecast_config_audit_log
                     (team_id, program_id, program_slug, action, actor_user_id, actor_email,
                      before_snapshot, after_snapshot, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    reader.team_id,
                    pid,
                    slug,
                    audit_action,
                    actor_uid,
                    ctx.email,
                    Jsonb(before_snapshot) if before_snapshot is not None else None,
                    Jsonb(after_snapshot),
                    now_dt,
                ),
            )
    else:
        raise QueryError("Database connection required to configure forecast programs.")

    eff_layer_scheds = prog_rec.get("layer_schedules") if isinstance(prog_rec.get("layer_schedules"), list) else []
    sched = resolve_active_cycle_schedule(
        prog_rec,
        as_of_date=now_dt.astimezone(tz).date(),
        fy_start_month=fy_start_month,
    )
    due_schedule = [
        {
            "node_key": n["node_key"],
            "display_name": n["display_name"],
            "layer_depth": int(n["layer_depth"]),
            "layer_label": n["layer_label"],
            "node_type": n["node_type"],
            "owner_email": n.get("owner_email"),
            "due_at": compute_node_due_at(
                sched.final_due_at,
                layer_depth=int(n["layer_depth"]),
                default_layer_offset_hours=default_layer_offset_hours,
                node_due_offset_hours=n.get("due_offset_hours"),
                timezone_name=tz_name,
                business_days_only=bool(business_days_only),
                layer_schedules=eff_layer_scheds,
            ).isoformat(),
        }
        for n in active_nodes
    ]

    return {
        "status": "configured",
        "program": {
            "program_id": str(prog_rec["program_id"]),
            "slug": slug,
            "title": clean_title,
            "cadence": clean_cadence,
            "final_due_weekday": final_due_weekday,
            "final_due_time_local": due_time.strftime("%H:%M"),
            "timezone": tz_name,
            "default_layer_offset_hours": default_layer_offset_hours,
            "business_days_only": bool(business_days_only),
            "primary_call_category": clean_primary,
            "categories": clean_cats,
            "category_labels": resolve_category_labels(prog_rec),
            "layer_schedules": eff_layer_scheds,
        },
        "layer_count": max((int(n["layer_depth"]) for n in active_nodes), default=-1) + 1 if active_nodes else 0,
        "node_count": len(active_nodes),
        "active_cycle_preview": {
            "fiscal_period": sched.fiscal_period,
            "cycle_key": sched.cycle_key,
            "cycle_label": sched.cycle_label,
            "final_due_at": sched.final_due_at.isoformat(),
        },
        "due_schedule": due_schedule,
    }


def _load_program_and_nodes(reader, slug: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    stub = _stub_store(reader)
    if stub is not None:
        _ensure_stub_lists(stub)
        prog = next((dict(p) for p in stub.forecast_programs if str(p.get("slug") or "") == slug and p.get("is_active", True)), None)
        if prog is None:
            raise QueryError(
                f"Forecast program {slug!r} is not configured yet. "
                "Call manage_forecast(action='configure', ...) first."
            )
        pid = str(prog["program_id"])
        nodes = [
            dict(n)
            for n in stub.forecast_hierarchy_nodes
            if str(n.get("program_id")) == pid and n.get("is_active", True)
        ]
        return prog, nodes

    if is_real_pg_connection(reader.conn):
        prog = reader.conn.execute(
            """SELECT program_id, team_id, slug, title, pipeline_id, cadence,
                      final_due_weekday, final_due_time_local, timezone,
                      default_layer_offset_hours, business_days_only,
                      primary_call_category, categories, hubspot_category_map, layer_schedules, config
               FROM public.forecast_programs
               WHERE team_id = %s AND slug = %s AND is_active = true""",
            (reader.team_id, slug),
        ).fetchone()
        if prog is None:
            raise QueryError(
                f"Forecast program {slug!r} is not configured yet. "
                "Call manage_forecast(action='configure', ...) first."
            )
        nodes = list(
            reader.conn.execute(
                """SELECT node_id, team_id, program_id, node_key, parent_node_id,
                          layer_depth, layer_label, node_type, display_name,
                          owner_email, segment_filter, pipeline_id, due_offset_hours,
                          claude_thread_url, (NOT COALESCE(notifications_opted_out, false)) AS notifications_enabled,
                          is_active
                   FROM public.forecast_hierarchy_nodes
                   WHERE team_id = %s AND program_id = %s AND is_active = true""",
                (reader.team_id, prog["program_id"]),
            ).fetchall()
        )
        return dict(prog), [dict(n) for n in nodes]
    raise QueryError("Database connection required for forecast submissions.")


def _ensure_program_and_nodes(
    reader,
    slug: str,
    *,
    ctx: _AccessCtx,
    now_dt: datetime,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Load program & active nodes; on Day-1 unconfigured 'default' program, auto-bootstrap for owners."""
    try:
        return _load_program_and_nodes(reader, slug)
    except QueryError as exc:
        if "is not configured yet" not in str(exc):
            raise
        if slug != "default":
            raise
        if ctx.role != "owner":
            raise QueryError(
                "Sales Forecast is not configured for this workspace yet. "
                "Ask a workspace owner to click 'Set up team & schedule' (or run manage_forecast(action='configure')) first."
            ) from None

        # Owner Day-1 zero-cold-start auto-bootstrap matching auto_derived hierarchy node_keys
        deals = list(reader.rows("deals"))
        reps = list(reader.rows("reps"))
        ws = reader.workspace() or {} if hasattr(reader, "workspace") else {}
        profile = load_engine_semantic_profile(reader)
        try:
            state = {r["key"]: r["value"] for r in reader.rows("sync_state")}
        except Exception:
            state = {}
        pipe_id = profile.get("default_pipeline_id") or state.get("hubspot.pipeline_id")
        tz_name = str(ws.get("timezone") or "America/Chicago").strip() or "America/Chicago"
        auto_nodes = build_auto_derived_hierarchy(deals, reps, program_title="Sales Forecast")
        owner_em = normalize_email(ctx.email)
        if owner_em and auto_nodes and _hf_hierarchy._EMAIL_RE.fullmatch(owner_em):
            allowed_domains = _hf_hierarchy._allowed_email_domains()
            if not allowed_domains or owner_em.rsplit("@", 1)[1] in allowed_domains:
                auto_nodes[0] = {**auto_nodes[0], "owner_email": owner_em}
        configure_forecast_program(
            reader,
            program=slug,
            title="Sales Forecast",
            pipeline_id=pipe_id,
            timezone=tz_name,
            nodes=auto_nodes,
            updated_by=ctx.user_id,
            now=now_dt,
        )
        return _load_program_and_nodes(reader, slug)


def _get_or_create_cycle(
    reader,
    *,
    prog: Mapping[str, Any],
    fiscal_period: str | None,
    cycle_key: str | None,
    now_dt: datetime,
    fy_start_month: int,
    create_if_missing: bool = True,
    return_none_if_missing: bool = False,
) -> dict[str, Any] | None:
    tz = resolve_zone(prog.get("timezone"))
    sched = resolve_active_cycle_schedule(
        prog,
        as_of_date=now_dt.astimezone(tz).date(),
        fy_start_month=fy_start_month,
        fiscal_period=fiscal_period,
    )
    fp = (fiscal_period or "").strip() or sched.fiscal_period
    ck = (cycle_key or "").strip() or sched.cycle_key

    stub = _stub_store(reader)
    if stub is not None:
        _ensure_stub_lists(stub)
        existing = next(
            (
                c
                for c in stub.forecast_cycles
                if str(c.get("program_id")) == str(prog["program_id"])
                and str(c.get("fiscal_period")) == fp
                and str(c.get("cycle_key")) == ck
            ),
            None,
        )
        if existing is not None:
            return existing
        if not create_if_missing:
            if return_none_if_missing:
                return None
            raise QueryError(f"Forecast cycle {fp} / {ck} not found.")
        cyc = {
            "cycle_id": uuid4(),
            "team_id": reader.team_id,
            "program_id": prog["program_id"],
            "fiscal_period": fp,
            "cycle_key": ck,
            "cycle_label": sched.cycle_label,
            "cycle_week_index": sched.cycle_week_index,
            "final_due_at": sched.final_due_at,
            "status": "open",
            "locked_at": None,
            "locked_by": None,
            "closed_won_at_lock": None,
            "metadata": {},
            "created_at": now_dt,
        }
        stub.forecast_cycles.append(cyc)
        return cyc

    row = reader.conn.execute(
        """SELECT cycle_id, team_id, program_id, fiscal_period, cycle_key, cycle_label,
                  cycle_week_index, final_due_at, status, locked_at, locked_by, closed_won_at_lock
           FROM public.forecast_cycles
           WHERE team_id = %s AND program_id = %s AND fiscal_period = %s AND cycle_key = %s""",
        (reader.team_id, prog["program_id"], fp, ck),
    ).fetchone()
    if row is not None:
        return dict(row)
    if not create_if_missing:
        if return_none_if_missing:
            return None
        raise QueryError(f"Forecast cycle {fp} / {ck} not found.")
    inserted = reader.conn.execute(
        """INSERT INTO public.forecast_cycles
             (team_id, program_id, fiscal_period, cycle_key, cycle_label,
              cycle_week_index, final_due_at, status)
           VALUES (%s, %s, %s, %s, %s, %s, %s, 'open')
           RETURNING cycle_id, team_id, program_id, fiscal_period, cycle_key, cycle_label,
                     cycle_week_index, final_due_at, status, locked_at, locked_by, closed_won_at_lock""",
        (
            reader.team_id,
            prog["program_id"],
            fp,
            ck,
            sched.cycle_label,
            sched.cycle_week_index,
            sched.final_due_at,
        ),
    ).fetchone()
    return dict(inserted)


def _current_cycle_submissions(reader, *, cycle_id: Any, nodes: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    id_to_key = {str(n["node_id"]): str(n["node_key"]) for n in nodes}
    stub = _stub_store(reader)
    if stub is not None:
        out: dict[str, dict[str, Any]] = {}
        for s in stub.forecast_submissions:
            if str(s.get("cycle_id")) == str(cycle_id) and s.get("is_current", True):
                nk = str(s.get("node_key") or "") or id_to_key.get(str(s.get("node_id")), "")
                if nk:
                    out[nk] = s
        return out
    rows = reader.conn.execute(
        """SELECT s.*, n.node_key
           FROM public.forecast_submissions s
           JOIN public.forecast_hierarchy_nodes n
             ON n.node_id = s.node_id AND n.team_id = s.team_id
           WHERE s.team_id = %s AND s.cycle_id = %s AND s.is_current = true""",
        (reader.team_id, cycle_id),
    ).fetchall()
    return {str(r["node_key"]): dict(r) for r in rows}


def _validate_forecast_ordering(
    commit_d: Decimal | None,
    ml_d: Decimal | None,
    bc_d: Decimal | None,
    labels: Sequence[str] | None = None,
) -> None:
    l0, l1, l2 = (list(labels)[:3] if labels and len(labels) >= 3 else ["Worst Case", "Most Likely", "Best Case"])
    if commit_d is not None and ml_d is not None and commit_d > ml_d:
        raise QueryError(f"{l0} cannot exceed {l1} (expected 0 <= {l0} <= {l1} <= {l2}).")
    if ml_d is not None and bc_d is not None and ml_d > bc_d:
        raise QueryError(f"{l1} cannot exceed {l2} (expected 0 <= {l0} <= {l1} <= {l2}).")
    if commit_d is not None and bc_d is not None and commit_d > bc_d:
        raise QueryError(f"{l0} cannot exceed {l2} (expected 0 <= {l0} <= {l1} <= {l2}).")


def _merge_deal_verdicts(
    existing: Sequence[Mapping[str, Any]] | None,
    incoming: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    by_hid: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for item in existing or ():
        if isinstance(item, Mapping):
            hid = str(item.get("hubspot_id") or "").strip()
            if hid:
                by_hid[hid] = dict(item)
                if hid not in order:
                    order.append(hid)
    for item in incoming:
        hid = str(item.get("hubspot_id") or "").strip()
        if hid:
            by_hid[hid] = dict(item)
            if hid not in order:
                order.append(hid)
    return [by_hid[h] for h in order]


def _load_current_node_submission(reader, *, cycle_id: Any, node_id: Any) -> tuple[int, dict[str, Any] | None]:
    stub = _stub_store(reader)
    if stub is not None:
        matches = [
            s
            for s in stub.forecast_submissions
            if str(s.get("cycle_id")) == str(cycle_id) and str(s.get("node_id")) == str(node_id)
        ]
        max_ver = max((int(s.get("version") or 0) for s in matches), default=0)
        cur = next((s for s in reversed(matches) if s.get("is_current", True)), None)
        return max_ver, dict(cur) if cur is not None else None
    conn = reader.conn
    prev_row = conn.execute(
        """SELECT COALESCE(MAX(version), 0) AS max_ver
           FROM public.forecast_submissions
           WHERE team_id = %s AND cycle_id = %s AND node_id = %s""",
        (reader.team_id, cycle_id, node_id),
    ).fetchone()
    max_ver = int(prev_row["max_ver"]) if prev_row is not None else 0
    cur_row = conn.execute(
        """SELECT *
           FROM public.forecast_submissions
           WHERE team_id = %s AND cycle_id = %s AND node_id = %s AND is_current = true
           ORDER BY version DESC LIMIT 1""",
        (reader.team_id, cycle_id, node_id),
    ).fetchone()
    return max_ver, dict(cur_row) if cur_row is not None else None


def submit_forecast(
    reader,
    *,
    program: str = "default",
    node_key: str,
    commit_amount: Any = None,
    worst_case_amount: Any = None,
    most_likely_amount: Any = None,
    best_case_amount: Any = None,
    custom_categories: Mapping[str, Any] | None = None,
    rationale: str | None = None,
    deal_verdicts: Sequence[Mapping[str, Any]] | None = None,
    call_actions: Sequence[Mapping[str, Any]] | None = None,
    field_insights: Sequence[Mapping[str, Any]] | None = None,
    replace_call_actions: bool = False,
    replace_field_insights: bool = False,
    fiscal_period: str | None = None,
    cycle_key: str | None = None,
    source: str | None = None,
    submission_kind: str | None = None,
    expected_version: int | None = None,
    allow_locked_override: bool = False,
    enforce_server_source: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Submit or update a rep, manager, or leader forecast call for a cycle (append-only versioned)."""
    ctx = package_access.require_attributed(reader, action="submitting forecasts")
    now_dt = _now_utc(now)
    slug = str(program or "default").strip().lower()
    prog, nodes = _ensure_program_and_nodes(reader, slug, ctx=ctx, now_dt=now_dt)

    id_to_key = {str(n["node_id"]): str(n["node_key"]) for n in nodes}
    enriched_nodes = [
        {**n, "parent_key": n.get("parent_key") or (id_to_key.get(str(n["parent_node_id"])) if n.get("parent_node_id") else None)}
        for n in nodes
    ]
    node = next((n for n in enriched_nodes if str(n["node_key"]) == str(node_key or "").strip()), None)
    if node is None:
        raise QueryError(f"Unknown hierarchy node_key {node_key!r} in program {slug!r}.")

    # Strict RBAC: Owners can submit for any node; Viewers may ONLY submit their own node!
    is_owner = ctx.role == "owner"
    if not is_owner:
        caller_email = normalize_email(ctx.email)
        node_email = normalize_email(node.get("owner_email"))
        if not caller_email or not node_email or caller_email != node_email:
            raise AccessDeniedError(
                "Viewers may only submit forecasts for their own hierarchy node."
            )

    clean_kind = str(submission_kind or "submission").strip().lower()
    if clean_kind not in VALID_SUBMISSION_KINDS:
        raise QueryError(f"submission_kind must be one of: {', '.join(sorted(VALID_SUBMISSION_KINDS))}.")
    if clean_kind == "assessment" and not is_owner:
        raise AccessDeniedError("Only workspace owners may record leader assessments on another node.")

    expected_ver_int: int | None = None
    if expected_version is not None:
        if isinstance(expected_version, bool):
            raise QueryError("expected_version must be a non-negative integer.")
        try:
            expected_ver_int = int(expected_version)
        except (ValueError, TypeError):
            raise QueryError("expected_version must be a non-negative integer.") from None
        if expected_ver_int < 0:
            raise QueryError("expected_version must be a non-negative integer.")

    cat_labels = resolve_category_labels(prog)
    worst_d = _parse_money_opt(worst_case_amount, "worst_case_amount")
    raw_commit_d = _parse_money_opt(commit_amount, "commit_amount")
    if worst_d is not None and raw_commit_d is not None and worst_d != raw_commit_d:
        raise QueryError("Pass either worst_case_amount or commit_amount (they map to the same floor tier), not conflicting values.")
    commit_d = worst_d if worst_d is not None else raw_commit_d
    ml_d = _parse_money_opt(most_likely_amount, "most_likely_amount")
    bc_d = _parse_money_opt(best_case_amount, "best_case_amount")
    _validate_forecast_ordering(commit_d, ml_d, bc_d, labels=cat_labels)

    if enforce_server_source:
        # F-38: Derive provenance server-side for MCP calls; never trust caller-supplied source labels.
        clean_source = "call_override" if clean_kind == "assessment" else "human_mcp"
    else:
        raw_source = source if source not in (None, "") else ("call_override" if clean_kind == "assessment" else "human_mcp")
        clean_source = str(raw_source).strip().lower()
        if clean_source not in VALID_SOURCES:
            raise QueryError(f"source must be one of: {', '.join(sorted(VALID_SOURCES))}.")

    verdicts_provided = deal_verdicts is not None
    clean_verdicts = _validate_deal_verdicts(deal_verdicts)
    actions_provided = call_actions is not None
    if actions_provided and (not isinstance(call_actions, list) or len(call_actions) > 100):
        raise QueryError("call_actions must be a list of at most 100 items.")
    insights_provided = field_insights is not None
    clean_insights = _validate_field_insights(field_insights)
    if (
        commit_d is None
        and ml_d is None
        and bc_d is None
        and not clean_verdicts
        and not (actions_provided and (bool(call_actions) or replace_call_actions))
        and not (insights_provided and (bool(clean_insights) or replace_field_insights))
    ):
        raise QueryError(
            "At least one of commit_amount, most_likely_amount, best_case_amount, "
            "deal_verdicts, call_actions, or field_insights is required."
        )

    clean_rationale = str(rationale).strip()[:1000] if rationale not in (None, "") else None
    clean_custom = {
        str(k).strip()[:64]: float(_parse_money_opt(v, f"custom_categories.{k}") or ZERO)
        for k, v in (custom_categories or {}).items()
        if str(k).strip() and not str(k).strip().startswith("_")
    }

    profile = load_engine_semantic_profile(reader)
    fy_start_month = int(profile.get("fiscal_year_start_month") or DEFAULT_FY_START_MONTH)

    # F-13: Non-owners may submit strictly to the active open cycle (cannot create/backdate
    # arbitrary historical or future cycles).
    eff_fiscal_period = fiscal_period
    eff_cycle_key = cycle_key
    if not is_owner:
        tz_chk = resolve_zone(prog.get("timezone"))
        active_sched = resolve_active_cycle_schedule(
            prog,
            as_of_date=now_dt.astimezone(tz_chk).date(),
            fy_start_month=fy_start_month,
        )
        req_fp = (fiscal_period or "").strip()
        req_ck = (cycle_key or "").strip()
        if (req_fp and req_fp != active_sched.fiscal_period) or (req_ck and req_ck != active_sched.cycle_key):
            raise AccessDeniedError(
                f"Only workspace owners may submit forecasts outside the active open cycle "
                f"({active_sched.fiscal_period} / {active_sched.cycle_key})."
            )
        eff_fiscal_period = active_sched.fiscal_period
        eff_cycle_key = active_sched.cycle_key

    cycle = _get_or_create_cycle(
        reader,
        prog=prog,
        fiscal_period=eff_fiscal_period,
        cycle_key=eff_cycle_key,
        now_dt=now_dt,
        fy_start_month=fy_start_month,
        create_if_missing=True,
    )
    if str(cycle.get("status") or "").lower() == "locked":
        if not (is_owner and allow_locked_override):
            raise QueryError(
                f"Forecast cycle {cycle['fiscal_period']} / {cycle['cycle_key']} is locked. "
                "Start a new cycle or pass allow_locked_override=true as a workspace owner."
            )

    # Optimistic concurrency guard + preserve prior amounts/verdicts on partial/verdict-only writes
    current_ver, prev_cur = _load_current_node_submission(
        reader, cycle_id=cycle["cycle_id"], node_id=node["node_id"]
    )
    if expected_ver_int is not None and current_ver != expected_ver_int:
        cur_ml_val = _r2(_dec_opt(prev_cur.get("most_likely_amount"))) if prev_cur else None
        raise QueryError(
            f"Forecast version conflict on node '{node['node_key']}': expected version {expected_ver_int}, "
            f"current version is {current_ver} (most_likely={cur_ml_val}). Refresh before saving."
        )

    prev_custom = prev_cur.get("custom_categories") if isinstance(prev_cur, Mapping) and isinstance(prev_cur.get("custom_categories"), Mapping) else {}
    prev_was_assessment_only = bool(prev_custom.get("_assessment")) and not bool(prev_custom.get("_owner_submitted"))
    prev_had_owner_sub = prev_cur is not None and not prev_was_assessment_only

    # Verdict-only or action-only updates preserve existing amounts cleanly without fabricating new numbers
    verdict_only_update = commit_d is None and ml_d is None and bc_d is None
    if verdict_only_update and prev_cur is not None:
        commit_d = _dec_opt(prev_cur.get("commit_amount"))
        ml_d = _dec_opt(prev_cur.get("most_likely_amount"))
        bc_d = _dec_opt(prev_cur.get("best_case_amount"))
        if clean_rationale is None and prev_cur.get("rationale"):
            clean_rationale = str(prev_cur["rationale"])

    caller_email_norm = normalize_email(ctx.email)
    node_email_norm = normalize_email(node.get("owner_email"))
    is_other_node_verdict_only = (
        verdict_only_update
        and prev_cur is None
        and (not caller_email_norm or caller_email_norm != node_email_norm)
    )
    if clean_kind == "assessment":
        clean_custom["_assessment"] = 1.0
        clean_custom["_owner_submitted"] = 1.0 if prev_had_owner_sub else 0.0
    elif verdict_only_update and (prev_was_assessment_only or is_other_node_verdict_only):
        clean_custom["_assessment"] = 1.0
        clean_custom["_owner_submitted"] = 0.0

    prev_actions = prev_cur.get("call_actions") if isinstance(prev_cur, Mapping) else None
    clean_actions = _validate_call_actions(call_actions, existing=prev_actions) if actions_provided else []

    if clean_verdicts:
        merged_verdicts = _merge_deal_verdicts(
            prev_cur.get("deal_verdicts") if isinstance(prev_cur, Mapping) else None,
            clean_verdicts,
        )
    elif (not verdicts_provided or verdict_only_update) and isinstance(prev_cur, Mapping):
        merged_verdicts = list(prev_cur.get("deal_verdicts") or ())
    else:
        merged_verdicts = []

    if replace_call_actions and actions_provided:
        merged_actions = clean_actions
    elif clean_actions:
        merged_actions = _merge_call_actions(prev_actions, clean_actions)
    elif isinstance(prev_cur, Mapping):
        merged_actions = _merge_call_actions(prev_actions, ())
    else:
        merged_actions = []

    prev_insights = prev_cur.get("field_insights") if isinstance(prev_cur, Mapping) else None
    if replace_field_insights and insights_provided:
        merged_insights = clean_insights
    elif clean_insights:
        merged_insights = _merge_field_insights(prev_insights, clean_insights)
    elif isinstance(prev_cur, Mapping):
        merged_insights = list(prev_insights or ())
    else:
        merged_insights = []

    tz = resolve_zone(prog.get("timezone"))
    final_due_at = (parse_timestamp(cycle.get("final_due_at"), default_tz=tz) or now_dt).astimezone(tz)
    due_at = compute_node_due_at(
        final_due_at,
        layer_depth=int(node.get("layer_depth") or 0),
        default_layer_offset_hours=int(prog.get("default_layer_offset_hours") if prog.get("default_layer_offset_hours") is not None else 24),
        node_due_offset_hours=node.get("due_offset_hours"),
        timezone_name=str(prog.get("timezone") or "America/Chicago"),
        business_days_only=bool(prog.get("business_days_only", True)),
        layer_schedules=prog.get("layer_schedules"),
    )
    is_late = now_dt > due_at.astimezone(UTC)

    # Snapshot exact closed_won_qtd and children_rollup_* at submission time!
    state = {r["key"]: r["value"] for r in reader.rows("sync_state")}
    selected_pipeline = prog.get("pipeline_id") or state.get("hubspot.pipeline_id")
    deals = project_engine_deals(
        list(reader.rows("deals")),
        reader=reader,
        profile=profile,
        selected_pipeline=selected_pipeline,
        config={},
        row_scope=None,
    )
    hs_cat_map = prog.get("hubspot_category_map") if isinstance(prog.get("hubspot_category_map"), Mapping) else {}
    bottom_up = compute_node_bottom_up_totals(
        deals=deals,
        quotas_by_email={},
        nodes=enriched_nodes,
        fiscal_period=str(cycle["fiscal_period"]),
        fy_start_month=fy_start_month,
        hubspot_category_map=hs_cat_map,
    )
    node_bu = bottom_up[str(node["node_key"])]
    closed_won_qtd = node_bu["closed_won_qtd"]

    primary_cat = str(prog.get("primary_call_category") or "most_likely").strip().lower()
    children_rollup_commit: Decimal | None = None
    children_rollup_ml: Decimal | None = None
    children_rollup_bc: Decimal | None = None
    children_rollup_call: Decimal | None = None
    if node.get("node_type") == "rollup":
        cur_subs = _current_cycle_submissions(reader, cycle_id=cycle["cycle_id"], nodes=enriched_nodes)
        children_map = index_children(enriched_nodes)
        node_by_key = {str(n["node_key"]): n for n in enriched_nodes}

        def _hs_primary(bu_n: Mapping[str, Any]) -> Decimal:
            if primary_cat == "commit":
                return bu_n["hs_commit"]
            if primary_cat == "best_case":
                return bu_n["hs_best_case"]
            return bu_n["hs_most_likely"]

        memo: dict[str, tuple[Decimal, Decimal, Decimal, Decimal]] = {}

        def _eff_vals(nk: str) -> tuple[Decimal, Decimal, Decimal, Decimal]:
            if nk in memo:
                return memo[nk]
            sub = cur_subs.get(nk)
            bu_n = bottom_up[nk]
            node_n = node_by_key[nk]
            is_rollup_n = node_n.get("node_type") == "rollup"
            kids = children_map.get(nk, ())

            kc: Decimal | None = None
            km: Decimal | None = None
            kb: Decimal | None = None
            kcall: Decimal | None = None
            if is_rollup_n and kids:
                vals = [_eff_vals(str(ch["node_key"])) for ch in kids]
                kc = sum((v[0] for v in vals), ZERO)
                km = sum((v[1] for v in vals), ZERO)
                kb = sum((v[2] for v in vals), ZERO)
                kcall = sum((v[3] for v in vals), ZERO)
            elif is_rollup_n:
                kc = ZERO
                km = ZERO
                kb = ZERO
                kcall = ZERO

            if sub is not None:
                c_v = _dec_opt(sub.get("commit_amount"))
                m_v = _dec_opt(sub.get("most_likely_amount"))
                b_v = _dec_opt(sub.get("best_case_amount"))
                call_v = _submission_primary_call(sub, primary_cat)
                res = (
                    c_v if c_v is not None else (kc if kc is not None else bu_n["hs_commit"]),
                    m_v if m_v is not None else (km if km is not None else bu_n["hs_most_likely"]),
                    b_v if b_v is not None else (kb if kb is not None else bu_n["hs_best_case"]),
                    call_v if call_v is not None else (kcall if (is_rollup_n and kids and kcall is not None) else _hs_primary(bu_n)),
                )
            elif is_rollup_n and kids:
                assert kc is not None and km is not None and kb is not None and kcall is not None
                res = (kc, km, kb, kcall)
            else:
                res = (bu_n["hs_commit"], bu_n["hs_most_likely"], bu_n["hs_best_case"], _hs_primary(bu_n))

            memo[nk] = res
            return res

        direct_kids = children_map.get(str(node["node_key"]), ())
        if direct_kids:
            kid_vals = [_eff_vals(str(ch["node_key"])) for ch in direct_kids]
            children_rollup_commit = sum((v[0] for v in kid_vals), ZERO)
            children_rollup_ml = sum((v[1] for v in kid_vals), ZERO)
            children_rollup_bc = sum((v[2] for v in kid_vals), ZERO)
            children_rollup_call = sum((v[3] for v in kid_vals), ZERO)
        else:
            children_rollup_commit = ZERO
            children_rollup_ml = ZERO
            children_rollup_bc = ZERO
            children_rollup_call = ZERO

    # Insert immutable append-only version
    stub = _stub_store(reader)
    if stub is not None:
        prev_versions = [
            s
            for s in stub.forecast_submissions
            if str(s.get("cycle_id")) == str(cycle["cycle_id"]) and str(s.get("node_id")) == str(node["node_id"])
        ]
        next_ver = max((int(s.get("version") or 0) for s in prev_versions), default=0) + 1
        for prev in prev_versions:
            prev["is_current"] = False
        sub_id = uuid4()
        rec = {
            "submission_id": sub_id,
            "team_id": reader.team_id,
            "cycle_id": cycle["cycle_id"],
            "node_id": node["node_id"],
            "node_key": node["node_key"],
            "version": next_ver,
            "is_current": True,
            "submitted_by": ctx.user_id,
            "submitted_by_email": ctx.email,
            "submitted_at": now_dt,
            "due_at": due_at,
            "is_late": is_late,
            "closed_won_qtd": closed_won_qtd,
            "commit_amount": commit_d,
            "most_likely_amount": ml_d,
            "best_case_amount": bc_d,
            "custom_categories": clean_custom,
            "children_rollup_commit": children_rollup_commit,
            "children_rollup_most_likely": children_rollup_ml,
            "children_rollup_best_case": children_rollup_bc,
            "source": clean_source,
            "rationale": clean_rationale,
            "deal_verdicts": merged_verdicts,
            "call_actions": merged_actions,
            "field_insights": merged_insights,
        }
        stub.forecast_submissions.append(rec)
    else:
        conn = reader.conn
        next_ver = current_ver + 1
        conn.execute(
            """UPDATE public.forecast_submissions
               SET is_current = false
               WHERE team_id = %s AND cycle_id = %s AND node_id = %s AND is_current = true""",
            (reader.team_id, cycle["cycle_id"], node["node_id"]),
        )
        inserted = conn.execute(
            """INSERT INTO public.forecast_submissions
                 (team_id, program_id, cycle_id, node_id, version, is_current, submission_kind,
                  submitted_by, submitted_by_email,
                  submitted_at, due_at, is_late, closed_won_qtd, commit_amount, most_likely_amount,
                  best_case_amount, custom_categories, children_rollup_commit,
                  children_rollup_most_likely, children_rollup_best_case, source,
                  rationale, deal_verdicts, call_actions, field_insights)
               VALUES (%s, %s, %s, %s, %s, true, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING submission_id""",
            (
                reader.team_id,
                prog["program_id"],
                cycle["cycle_id"],
                node["node_id"],
                next_ver,
                clean_kind,
                str(ctx.user_id) if ctx.user_id is not None else ctx.email,
                ctx.email,
                now_dt,
                due_at,
                is_late,
                closed_won_qtd,
                commit_d,
                ml_d,
                bc_d,
                Jsonb(clean_custom),
                children_rollup_commit,
                children_rollup_ml,
                children_rollup_bc,
                clean_source,
                clean_rationale,
                Jsonb(merged_verdicts),
                Jsonb(merged_actions),
                Jsonb(merged_insights),
            ),
        ).fetchone()
        sub_id = inserted["submission_id"]

    submitted_primary = _submission_primary_call(
        {"commit_amount": commit_d, "most_likely_amount": ml_d, "best_case_amount": bc_d},
        primary_cat,
    )
    override_delta: Decimal | None = None
    if submitted_primary is not None and children_rollup_call is not None:
        override_delta = submitted_primary - children_rollup_call

    return {
        "status": "submitted",
        "submission_kind": clean_kind,
        "submission_id": str(sub_id),
        "program_slug": slug,
        "fiscal_period": str(cycle["fiscal_period"]),
        "cycle_key": str(cycle["cycle_key"]),
        "node_key": str(node["node_key"]),
        "version": next_ver,
        "submitted_at": now_dt.isoformat(),
        "due_at": due_at.isoformat(),
        "is_late": is_late,
        "closed_won_qtd": _r2(closed_won_qtd),
        "commit_amount": _r2(commit_d),
        "most_likely_amount": _r2(ml_d),
        "best_case_amount": _r2(bc_d),
        "children_rollup_commit": _r2(children_rollup_commit),
        "children_rollup_most_likely": _r2(children_rollup_ml),
        "children_rollup_best_case": _r2(children_rollup_bc),
        "children_rollup_call": _r2(children_rollup_call),
        "manager_override_delta": _r2(override_delta),
        "source": clean_source,
        "deal_verdict_count": len(merged_verdicts),
        "call_action_count": len(merged_actions),
        "field_insight_count": len(merged_insights),
    }


def link_claude_thread(
    reader,
    *,
    program: str = "default",
    node_key: str | None = None,
    claude_thread_url: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Save or clear a user's standing Claude thread/project URL for weekly check-in reminders."""
    ctx = package_access.require_attributed(reader, action="linking Claude check-in threads")
    now_dt = _now_utc(now)
    slug = str(program or "default").strip().lower()
    prog, nodes = _ensure_program_and_nodes(reader, slug, ctx=ctx, now_dt=now_dt)

    is_owner = ctx.role == "owner"
    caller_email = normalize_email(ctx.email)
    requested_key = str(node_key or "").strip()

    node: dict[str, Any] | None = None
    if requested_key:
        node = next((n for n in nodes if str(n["node_key"]) == requested_key), None)
        if node is None:
            raise QueryError(f"Unknown hierarchy node_key {requested_key!r} in program {slug!r}.")
    else:
        if caller_email:
            node = next((n for n in nodes if normalize_email(n.get("owner_email")) == caller_email), None)
        if node is None and is_owner and nodes:
            roots = [n for n in nodes if n.get("parent_node_id") is None and n.get("parent_key") is None]
            node = roots[0] if roots else nodes[0]
        if node is None:
            raise QueryError("Could not resolve a forecast hierarchy node for the current user.")

    if not is_owner:
        node_email = normalize_email(node.get("owner_email"))
        if not caller_email or not node_email or caller_email != node_email:
            raise AccessDeniedError(
                "Viewers may only link a standing Claude thread for their own hierarchy node."
            )

    try:
        clean_url = validate_claude_thread_url(claude_thread_url)
    except HierarchyError as exc:
        raise QueryError(str(exc)) from None

    stub = _stub_store(reader)
    if stub is not None:
        for stored in stub.forecast_hierarchy_nodes:
            if str(stored.get("node_id")) == str(node["node_id"]):
                stored["claude_thread_url"] = clean_url
                stored["updated_at"] = now_dt
                break
    elif is_real_pg_connection(reader.conn):
        reader.conn.execute(
            """UPDATE public.forecast_hierarchy_nodes
               SET claude_thread_url = %s, updated_at = %s
               WHERE team_id = %s AND program_id = %s AND node_id = %s""",
            (clean_url, now_dt, reader.team_id, prog["program_id"], node["node_id"]),
        )
    else:
        raise QueryError("Database connection required to save Claude thread links.")

    checkin_url, is_linked = resolve_claude_checkin_url(clean_url)
    return {
        "status": "linked" if is_linked else "unlinked",
        "program_slug": slug,
        "node_key": str(node["node_key"]),
        "claude_thread_url": clean_url,
        "checkin_url": checkin_url,
        "is_linked": is_linked,
    }


def lock_forecast_cycle(
    reader,
    *,
    program: str = "default",
    fiscal_period: str | None = None,
    cycle_key: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Owner-only lock of a forecast cycle, freezing QTD closed-won for longitudinal accuracy."""
    ctx = package_access.require_owner(reader, action="locking forecast cycles")
    slug = str(program or "default").strip().lower()
    prog, nodes = _load_program_and_nodes(reader, slug)

    now_dt = _now_utc(now)
    profile = load_engine_semantic_profile(reader)
    fy_start_month = int(profile.get("fiscal_year_start_month") or DEFAULT_FY_START_MONTH)

    cycle = _get_or_create_cycle(
        reader,
        prog=prog,
        fiscal_period=fiscal_period,
        cycle_key=cycle_key,
        now_dt=now_dt,
        fy_start_month=fy_start_month,
        create_if_missing=True,
    )

    state = {r["key"]: r["value"] for r in reader.rows("sync_state")}
    selected_pipeline = prog.get("pipeline_id") or state.get("hubspot.pipeline_id")
    deals = project_engine_deals(
        list(reader.rows("deals")),
        reader=reader,
        profile=profile,
        selected_pipeline=selected_pipeline,
        config={},
        row_scope=None,
    )
    fp = str(cycle["fiscal_period"])
    _, q_end = period_bounds(fp, fy_start_month=fy_start_month)
    closed_won_at_lock = sum(
        (
            _dec(d.get("amount"))
            for d in deals
            if stage_class(d.get("dealstage")) == "closed_won"
            and (cd := to_date(d.get("closedate"))) is not None
            and fiscal_quarter_label(cd, fy_start_month=fy_start_month) == fp
        ),
        ZERO,
    )
    open_pipeline_at_lock = sum(
        (
            _dec(d.get("amount"))
            for d in deals
            if stage_class(d.get("dealstage")) == "open"
            and ((cd := to_date(d.get("closedate"))) is None or cd <= q_end)
        ),
        ZERO,
    )

    # Freeze point-in-time snapshot (quota, coverage, human call, model P50) inside cycle.metadata
    tz = resolve_zone(prog.get("timezone"))
    quota_d: Decimal | None = None
    try:
        gb = load_effective_goals_bundle(
            reader,
            period=fp,
            pipeline_id=selected_pipeline,
            default_pipeline_id=state.get("hubspot.pipeline_id"),
            row_scope=None,
            fy_start_month=fy_start_month,
            program_slug=slug,
            visible_node_keys={str(n["node_key"]) for n in nodes},
        )
        quota_d = _dec_opt(gb.get("effective_team_goal"))
    except Exception:
        quota_d = None
    rem_q = (quota_d - closed_won_at_lock) if (quota_d is not None and quota_d > closed_won_at_lock) else None
    cov_ratio = round(float(open_pipeline_at_lock / rem_q), 2) if (rem_q is not None and rem_q > ZERO) else None

    primary_cat = str(prog.get("primary_call_category") or "most_likely").strip().lower()
    cur_subs = _current_cycle_submissions(reader, cycle_id=cycle["cycle_id"], nodes=nodes)
    min_depth = min((int(n.get("layer_depth") or 0) for n in nodes), default=0)
    root_keys = [str(n["node_key"]) for n in nodes if int(n.get("layer_depth") or 0) == min_depth]
    root_subs = [cur_subs[k] for k in root_keys if k in cur_subs]
    if root_subs:
        snap_call = sum((_submission_primary_call(s, primary_cat) or ZERO for s in root_subs), ZERO)
        snap_wc = sum((_dec_opt(s.get("commit_amount")) or ZERO for s in root_subs), ZERO)
        snap_bc = sum((_dec_opt(s.get("best_case_amount")) or ZERO for s in root_subs), ZERO)
    else:
        snap_call = snap_wc = snap_bc = None

    ml_p50: float | None = None
    ml_p10: float | None = None
    ml_p90: float | None = None
    try:
        ml_cfg: dict[str, Any] = {"backtest_quarters": 0}
        if selected_pipeline:
            ml_cfg["pipeline"] = selected_pipeline
        ml_out = _hf_ml.compute_ml_forecast(
            reader,
            config=ml_cfg,
            params={"period": fp},
            as_of=now_dt.astimezone(tz).date().isoformat(),
        )
        if isinstance(ml_out, Mapping) and str(ml_out.get("status") or "") == "ok":
            ml_sum = ((ml_out.get("outputs") or [{}])[0].get("rows") or [{}])[0]
            if isinstance(ml_sum, Mapping):
                ml_p50 = _r2(_dec_opt(ml_sum.get("p50_landing")))
                ml_p10 = _r2(_dec_opt(ml_sum.get("p10_landing")))
                ml_p90 = _r2(_dec_opt(ml_sum.get("p90_landing")))
    except Exception:
        pass

    snapshot_payload = {
        "closed_won_qtd": _r2(closed_won_at_lock),
        "open_pipeline": _r2(open_pipeline_at_lock),
        "quota": _r2(quota_d) if quota_d is not None else None,
        "coverage_ratio": cov_ratio,
        "human_call": _r2(snap_call) if snap_call is not None else None,
        "worst_case": _r2(snap_wc) if snap_wc is not None else None,
        "best_case": _r2(snap_bc) if snap_bc is not None else None,
        "model_p50": ml_p50,
        "model_p10": ml_p10,
        "model_p90": ml_p90,
        "submitted_count": len(cur_subs),
        "total_count": len(nodes),
        "locked_at": now_dt.isoformat(),
    }

    stub = _stub_store(reader)
    if stub is not None:
        cycle["status"] = "locked"
        cycle["locked_at"] = now_dt
        cycle["locked_by"] = ctx.user_id
        cycle["closed_won_at_lock"] = closed_won_at_lock
        cycle["metadata"] = {**(cycle.get("metadata") or {}), "snapshot": snapshot_payload}
    else:
        reader.conn.execute(
            """UPDATE public.forecast_cycles
               SET status = 'locked', locked_at = %s, locked_by = %s, closed_won_at_lock = %s,
                   metadata = COALESCE(metadata, '{}'::jsonb) || %s::jsonb
               WHERE team_id = %s AND cycle_id = %s""",
            (
                now_dt,
                str(ctx.user_id) if ctx.user_id is not None else ctx.email,
                closed_won_at_lock,
                Jsonb({"snapshot": snapshot_payload}),
                reader.team_id,
                cycle["cycle_id"],
            ),
        )

    return {
        "status": "locked",
        "program_slug": slug,
        "cycle_id": str(cycle["cycle_id"]),
        "fiscal_period": fp,
        "cycle_key": str(cycle["cycle_key"]),
        "locked_at": now_dt.isoformat(),
        "closed_won_at_lock": _r2(closed_won_at_lock),
        "snapshot": snapshot_payload,
    }


def _evaluate_live_node_statuses(
    *,
    prog: Mapping[str, Any],
    enriched_nodes: Sequence[Mapping[str, Any]],
    current_subs: Mapping[str, Mapping[str, Any]],
    final_due_at: datetime,
    now_dt: datetime,
) -> dict[str, dict[str, Any]]:
    """Compute live recursive submission_status + due_at per node_key (mirrors rollup.py)."""
    tz = resolve_zone(prog.get("timezone"))
    default_offset = int(prog.get("default_layer_offset_hours") if prog.get("default_layer_offset_hours") is not None else 24)
    biz_days = bool(prog.get("business_days_only", True))
    layer_schedules = prog.get("layer_schedules") if isinstance(prog.get("layer_schedules"), list) else None
    children_map = index_children(enriched_nodes)
    node_by_key = {str(n["node_key"]): n for n in enriched_nodes}
    memo: dict[str, dict[str, Any]] = {}

    def _eval(nk: str) -> dict[str, Any]:
        if nk in memo:
            return memo[nk]
        node = node_by_key[nk]
        is_rollup = str(node.get("node_type") or "rep") == "rollup"
        kids = children_map.get(nk, ())
        child_res = [_eval(str(ch["node_key"])) for ch in kids]

        sub = current_subs.get(nk)
        sub_custom = sub.get("custom_categories") if isinstance(sub, Mapping) and isinstance(sub.get("custom_categories"), Mapping) else {}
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
            layer_depth=int(node.get("layer_depth") or 0),
            default_layer_offset_hours=default_offset,
            node_due_offset_hours=node.get("due_offset_hours"),
            timezone_name=str(prog.get("timezone") or "America/Chicago"),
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

    for n in enriched_nodes:
        _eval(str(n["node_key"]))
    return memo


def _load_current_submissions_by_node(
    reader, *, cycle_id: Any, id_to_key: Mapping[str, str]
) -> dict[str, dict[str, Any]]:
    stub = _stub_store(reader)
    if stub is not None:
        _ensure_stub_lists(stub)
        cid = str(cycle_id)
        out: dict[str, dict[str, Any]] = {}
        for rec in stub.forecast_submissions:
            if str(rec.get("cycle_id")) == cid and rec.get("is_current", True):
                nk = id_to_key.get(str(rec.get("node_id")))
                if nk:
                    out[nk] = dict(rec)
        return out
    if is_real_pg_connection(reader.conn):
        rows = reader.conn.execute(
            """SELECT node_id, submitted_at, custom_categories, version
               FROM public.forecast_submissions
               WHERE team_id = %s AND cycle_id = %s AND is_current = true""",
            (reader.team_id, cycle_id),
        ).fetchall()
        return {
            id_to_key[str(r["node_id"])]: dict(r)
            for r in rows
            if str(r["node_id"]) in id_to_key
        }
    return {}


def _load_cycle_notifications(reader, *, cycle_id: Any) -> list[dict[str, Any]]:
    stub = _stub_store(reader)
    if stub is not None:
        _ensure_stub_lists(stub)
        cid = str(cycle_id)
        return [dict(r) for r in stub.forecast_notifications if str(r.get("cycle_id")) == cid]
    if is_real_pg_connection(reader.conn):
        rows = reader.conn.execute(
            """SELECT notification_id, node_id, node_key, recipient_email, channel,
                      notification_kind, trigger_source, status, created_at, dispatched_at
               FROM public.forecast_notifications_ledger
               WHERE team_id = %s AND cycle_id = %s
               ORDER BY created_at DESC""",
            (reader.team_id, cycle_id),
        ).fetchall()
        return [dict(r) for r in rows]
    return []


def _record_queued_notification(
    reader,
    *,
    program_id: Any,
    cycle_id: Any,
    node_id: Any,
    draft: CheckinDraft,
    trigger_source: str,
    idempotency_key: str,
    sent_by: UUID | None,
    now_dt: datetime,
    metadata: Mapping[str, Any] | None = None,
) -> UUID | None:
    """Insert a queued notification row; returns notification_id or None if idempotency_key already exists."""
    nid = uuid4()
    meta_dict = dict(metadata or {})
    stub = _stub_store(reader)
    if stub is not None:
        _ensure_stub_lists(stub)
        if any(str(r.get("idempotency_key")) == idempotency_key for r in stub.forecast_notifications):
            return None
        stub.forecast_notifications.append(
            {
                "notification_id": nid,
                "team_id": reader.team_id,
                "program_id": program_id,
                "cycle_id": cycle_id,
                "node_id": node_id,
                "node_key": draft.node_key,
                "recipient_email": draft.recipient_email,
                "channel": draft.channel,
                "notification_kind": draft.notification_kind,
                "trigger_source": trigger_source,
                "idempotency_key": idempotency_key,
                "checkin_url": draft.checkin_url,
                "status": "queued",
                "provider_message_id": None,
                "sent_by": sent_by,
                "created_at": now_dt,
                "dispatched_at": None,
                "metadata": meta_dict,
            }
        )
        return nid

    if is_real_pg_connection(reader.conn):
        row = reader.conn.execute(
            """INSERT INTO public.forecast_notifications_ledger
               (notification_id, team_id, program_id, cycle_id, node_id, node_key,
                recipient_email, channel, notification_kind, trigger_source,
                idempotency_key, checkin_url, status, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'queued', %s)
               ON CONFLICT (team_id, cycle_id, node_id, idempotency_key) DO NOTHING
               RETURNING notification_id""",
            (
                nid,
                reader.team_id,
                program_id,
                cycle_id,
                node_id,
                draft.node_key,
                draft.recipient_email,
                draft.channel,
                draft.notification_kind,
                trigger_source,
                idempotency_key,
                draft.checkin_url,
                now_dt,
            ),
        ).fetchone()
        return row["notification_id"] if row is not None else None
    return nid


def _update_notification_status(
    *,
    team_id: UUID,
    notification_id: UUID,
    status: str,
    provider_message_id: str | None,
    dispatched_at: datetime,
    stub=None,
    conn=None,
    database_url: str | None = None,
) -> None:
    if stub is not None:
        _ensure_stub_lists(stub)
        for rec in stub.forecast_notifications:
            if str(rec.get("notification_id")) == str(notification_id):
                rec["status"] = status
                rec["provider_message_id"] = provider_message_id
                rec["dispatched_at"] = dispatched_at
                return
        return
    if conn is not None and is_real_pg_connection(conn):
        try:
            conn.execute(
                """UPDATE public.forecast_notifications_ledger
                   SET status = %s, provider_message_id = %s, dispatched_at = %s
                   WHERE team_id = %s AND notification_id = %s""",
                (status, provider_message_id, dispatched_at, team_id, notification_id),
            )
        except Exception:
            pass
        return
    dsn = database_url or os.environ.get("DATABASE_URL")
    if dsn:
        try:
            with connect_postgres(dsn, autocommit=True) as uconn:
                with uconn.transaction():
                    uconn.execute(
                        sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(UUID(str(team_id)))))
                    )
                    uconn.execute(
                        """UPDATE public.forecast_notifications_ledger
                           SET status = %s, provider_message_id = %s, dispatched_at = %s
                           WHERE team_id = %s AND notification_id = %s""",
                        (status, provider_message_id, dispatched_at, team_id, notification_id),
                    )
        except Exception:
            pass


def prepare_nudge_forecast(
    reader,
    *,
    program: str = "default",
    target_node_keys: Sequence[str] | None = None,
    mode: str = "all_overdue",
    layer_filter: str = "all",
    include_stale: bool = True,
    channel: str = "email",
    custom_note: str | None = None,
    fiscal_period: str | None = None,
    cycle_key: str | None = None,
    dry_run: bool = True,
    updated_by: UUID | None = None,
    now: datetime | None = None,
    environ: Mapping[str, str] | None = None,
    transport: Any = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Validate permissions, recheck live overdue/stale status, enforce cooldown/caps, and queue Claude nudges."""
    ctx = package_access.require_attributed(reader, action="sending forecast nudges")
    slug = str(program or "default").strip().lower()
    prog, raw_nodes = _load_program_and_nodes(reader, slug)
    if not raw_nodes:
        raise QueryError(f"Forecast program {slug!r} has no active hierarchy nodes.")

    id_to_key = {str(n["node_id"]): str(n["node_key"]) for n in raw_nodes}
    enriched_nodes = [
        {**n, "parent_key": id_to_key.get(str(n["parent_node_id"])) if n.get("parent_node_id") else None}
        for n in raw_nodes
    ]
    node_by_key = {str(n["node_key"]): n for n in enriched_nodes}

    row_scope = getattr(reader, "row_scope", None)
    caller_email = normalize_email(ctx.email)
    is_owner = ctx.role == "owner" and not row_scope

    # Fail-closed authorization: owners may nudge any non-self node; leaders may nudge strictly their subtree.
    if is_owner:
        allowed_keys = {
            str(n["node_key"])
            for n in enriched_nodes
            if not caller_email or normalize_email(n.get("owner_email")) != caller_email
        }
    else:
        eff_scope = dict(row_scope) if isinstance(row_scope, Mapping) and row_scope else (
            {"owner_email": caller_email} if caller_email else None
        )
        scoped_nodes = filter_hierarchy_for_row_scope(enriched_nodes, eff_scope) if eff_scope else []
        leader_roots = [str(n["node_key"]) for n in scoped_nodes if str(n.get("node_type") or "") == "rollup"]
        if not leader_roots:
            raise AccessDeniedError("Only workspace owners and team leaders can send forecast nudges.")
        children_map = index_children(enriched_nodes)
        subtree_keys: set[str] = set()
        for rk in leader_roots:
            subtree_keys |= descendant_node_keys(rk, children_map)
        self_keys = {
            str(n["node_key"])
            for n in scoped_nodes
            if caller_email and normalize_email(n.get("owner_email")) == caller_email
        }
        # Leaders cannot self-nudge their own root rollup node(s)
        allowed_keys = subtree_keys - set(leader_roots) - self_keys

    clean_channel = str(channel or "email").strip().lower()
    if clean_channel not in {"email", "sms"}:
        raise QueryError("channel must be 'email' or 'sms'.")
    clean_layer_filter = str(layer_filter or "all").strip().lower()
    if clean_layer_filter not in {"all", "leaders", "reps"}:
        raise QueryError("layer_filter must be one of: all, leaders, reps.")

    now_dt = _now_utc(now)
    tz = resolve_zone(prog.get("timezone"))
    profile = load_engine_semantic_profile(reader)
    fy_start_month = int(profile.get("fiscal_year_start_month") or DEFAULT_FY_START_MONTH)

    cycle = _get_or_create_cycle(
        reader,
        prog=prog,
        fiscal_period=fiscal_period,
        cycle_key=cycle_key,
        now_dt=now_dt,
        fy_start_month=fy_start_month,
        create_if_missing=not dry_run,
        return_none_if_missing=dry_run,
    )
    if cycle is None:
        sched = resolve_active_cycle_schedule(prog, as_of_date=now_dt.astimezone(tz).date(), fy_start_month=fy_start_month)
        cycle = {
            "cycle_id": None,
            "fiscal_period": sched.fiscal_period,
            "cycle_key": sched.cycle_key,
            "cycle_label": sched.cycle_label,
            "final_due_at": sched.final_due_at,
            "status": "open",
        }
    if str(cycle.get("status") or "").lower() == "locked":
        raise QueryError(
            f"Forecast cycle {cycle['fiscal_period']} / {cycle['cycle_key']} is locked; nudges are closed."
        )

    final_due_at = (parse_timestamp(cycle.get("final_due_at"), default_tz=tz) or now_dt).astimezone(tz)
    current_subs = (
        _load_current_submissions_by_node(reader, cycle_id=cycle["cycle_id"], id_to_key=id_to_key)
        if cycle.get("cycle_id") is not None
        else {}
    )
    live_statuses = _evaluate_live_node_statuses(
        prog=prog,
        enriched_nodes=enriched_nodes,
        current_subs=current_subs,
        final_due_at=final_due_at,
        now_dt=now_dt,
    )

    explicit_keys: list[str] = []
    if target_node_keys is not None:
        if isinstance(target_node_keys, (str, bytes)) or not isinstance(target_node_keys, Sequence):
            raise QueryError("target_node_keys must be a list of node_key strings.")
        seen_k: set[str] = set()
        for raw_k in target_node_keys:
            k = str(raw_k or "").strip()
            if not k or k in seen_k:
                continue
            if k not in node_by_key:
                raise QueryError(f"Forecast node {k!r} not found in program {slug!r}.")
            if k not in allowed_keys:
                raise AccessDeniedError(f"Not authorized to nudge forecast node {k!r}.")
            seen_k.add(k)
            explicit_keys.append(k)

    if explicit_keys:
        candidate_keys = explicit_keys
        clean_mode = "selected"
    else:
        clean_mode = str(mode or "all_overdue").strip().lower()
        ordered = sorted(
            [n for n in enriched_nodes if str(n["node_key"]) in allowed_keys],
            key=lambda n: (int(n.get("layer_depth") or 0), str(n.get("display_name") or n["node_key"])),
        )
        candidate_keys = []
        for n in ordered:
            nk = str(n["node_key"])
            ntype = str(n.get("node_type") or "rep")
            if clean_layer_filter == "leaders" and ntype != "rollup":
                continue
            if clean_layer_filter == "reps" and ntype != "rep":
                continue
            st = live_statuses[nk]["status"]
            if st == "overdue" or (include_stale and st == "stale_rollup"):
                candidate_keys.append(nk)

    existing_notifs = (
        _load_cycle_notifications(reader, cycle_id=cycle["cycle_id"])
        if cycle.get("cycle_id") is not None
        else []
    )
    sent_count_by_node: dict[str, int] = {}
    latest_sent_by_node: dict[str, datetime] = {}
    for nf in existing_notifs:
        if str(nf.get("status") or "") not in {"queued", "sent"}:
            continue
        nid_s = str(nf.get("node_id") or "")
        sent_count_by_node[nid_s] = sent_count_by_node.get(nid_s, 0) + 1
        cts = parse_timestamp(nf.get("created_at"), default_tz=UTC)
        if cts is not None and (nid_s not in latest_sent_by_node or cts > latest_sent_by_node[nid_s]):
            latest_sent_by_node[nid_s] = cts

    cooldown_delta = timedelta(hours=MANUAL_NUDGE_COOLDOWN_HOURS)
    skipped: dict[str, list[str]] = {
        "already_submitted": [],
        "opt_out": [],
        "no_email": [],
        "cooldown": [],
        "cycle_cap": [],
        "batch_limit": [],
    }
    drafts: list[dict[str, Any]] = []
    pending_items: list[tuple[UUID | None, CheckinDraft]] = []

    sender_label = (ctx.email.split("@", 1)[0].replace(".", " ").title() if ctx.email and "@" in ctx.email else None)
    prog_title = str(prog.get("title") or "Sales Forecast")
    cyc_label = str(cycle.get("cycle_label") or cycle.get("cycle_key") or "")
    fp = str(cycle.get("fiscal_period") or "")
    tz_name = str(prog.get("timezone") or "America/Chicago")

    for nk in candidate_keys:
        node = node_by_key[nk]
        nid_s = str(node["node_id"])
        live = live_statuses[nk]
        st = live["status"]

        if st in {"submitted_on_time", "submitted_late"}:
            skipped["already_submitted"].append(nk)
            continue
        if node.get("notifications_enabled") is False:
            skipped["opt_out"].append(nk)
            continue
        if not is_valid_recipient_email(node.get("owner_email")):
            skipped["no_email"].append(nk)
            continue
        if sent_count_by_node.get(nid_s, 0) >= MAX_NOTIFICATIONS_PER_NODE_PER_CYCLE:
            skipped["cycle_cap"].append(nk)
            continue
        last_ts = latest_sent_by_node.get(nid_s)
        if last_ts is not None and (now_dt - last_ts) < cooldown_delta:
            skipped["cooldown"].append(nk)
            continue
        if len(pending_items) >= MAX_BULK_NUDGE_BATCH:
            skipped["batch_limit"].append(nk)
            continue

        nkind = "stale_rollup" if st == "stale_rollup" else "manual_nudge"
        try:
            draft = build_checkin_draft(
                node=node,
                program_title=prog_title,
                cycle_label=cyc_label,
                fiscal_period=fp,
                notification_kind=nkind,
                channel=clean_channel,
                due_at=live["due_at"],
                timezone_name=tz_name,
                sender_label=sender_label,
                custom_note=custom_note,
            )
        except NotificationError as exc:
            raise QueryError(str(exc)) from None

        drafts.append(
            {
                "node_key": draft.node_key,
                "display_name": draft.display_name,
                "recipient_email": draft.recipient_email,
                "channel": draft.channel,
                "notification_kind": draft.notification_kind,
                "live_status": st,
                "checkin_url": draft.checkin_url,
                "is_thread_linked": draft.is_thread_linked,
                "subject": draft.subject,
                "text_body": draft.text_body,
            }
        )

        if dry_run or clean_channel == "sms":
            pending_items.append((None, draft))
            continue

        # Deterministic 4-hour cooldown idempotency bucket prevents rapid double-click duplicate sends
        bucket = int(now_dt.timestamp()) // (MANUAL_NUDGE_COOLDOWN_HOURS * 3600)
        idem_key = f"manual:{cycle['cycle_id']}:{node['node_id']}:{clean_channel}:{bucket}"
        nid = _record_queued_notification(
            reader,
            program_id=prog["program_id"],
            cycle_id=cycle["cycle_id"],
            node_id=node["node_id"],
            draft=draft,
            trigger_source="manual_mcp",
            idempotency_key=idem_key,
            sent_by=updated_by or ctx.user_id,
            now_dt=now_dt,
            metadata={"live_status": st, "mode": clean_mode},
        )
        if nid is None:
            skipped["cooldown"].append(nk)
            drafts.pop()
            continue
        pending_items.append((nid, draft))

    delivery_mode = "preview" if dry_run else ("copy_only" if clean_channel == "sms" else "live")
    result: dict[str, Any] = {
        "status": "preview" if dry_run else ("copy_only" if clean_channel == "sms" else "dispatched"),
        "delivery_mode": delivery_mode,
        "program_slug": slug,
        "fiscal_period": fp,
        "cycle_key": str(cycle.get("cycle_key") or ""),
        "channel": clean_channel,
        "mode": clean_mode,
        "eligible_count": len(pending_items),
        "sent_count": 0,
        "unconfigured_count": 0,
        "failed_count": 0,
        "skipped": skipped,
        "skipped_count": sum(len(v) for v in skipped.values()),
        "drafts": drafts,
        "dispatched": [],
        "message": (
            f"Preview ready for {len(drafts)} recipient(s)."
            if dry_run
            else (
                f"Copy-ready SMS draft(s) prepared for {len(drafts)} recipient(s)."
                if clean_channel == "sms"
                else ("No eligible overdue or stale recipients to nudge." if not pending_items else "")
            )
        ),
    }

    if dry_run or clean_channel == "sms" or not pending_items:
        return result, None

    dispatch_ctx = {
        "team_id": reader.team_id,
        "channel": clean_channel,
        "items": pending_items,
        "now_dt": now_dt,
        "stub": _stub_store(reader),
        "environ": environ,
        "transport": transport,
        "database_url": None if _stub_store(reader) is not None else os.environ.get("DATABASE_URL"),
    }
    return result, dispatch_ctx


def finalize_nudge_forecast(
    prepared: tuple[dict[str, Any], dict[str, Any] | None],
    *,
    status_updater: Callable[..., None] | None = None,
) -> dict[str, Any]:
    """Dispatch queued forecast nudges out-of-transaction via pluggable channel adapter."""
    result, dispatch_ctx = prepared
    if dispatch_ctx is None:
        return result

    adapter = get_channel_adapter(
        dispatch_ctx["channel"],
        environ=dispatch_ctx.get("environ"),
        transport=dispatch_ctx.get("transport"),
    )
    dispatched_at = _now_utc(None)
    dispatched_rows: list[dict[str, Any]] = []
    sent_n = 0
    unconf_n = 0
    failed_n = 0

    for nid, draft in dispatch_ctx["items"]:
        outcome = adapter.send(draft)
        if outcome.status == "sent":
            sent_n += 1
        elif outcome.status == "skipped_unconfigured":
            unconf_n += 1
        else:
            failed_n += 1

        if nid is not None:
            if status_updater is not None:
                status_updater(
                    team_id=dispatch_ctx["team_id"],
                    notification_id=nid,
                    status=outcome.status,
                    provider_message_id=outcome.provider_message_id,
                    dispatched_at=dispatched_at,
                )
            else:
                _update_notification_status(
                    team_id=dispatch_ctx["team_id"],
                    notification_id=nid,
                    status=outcome.status,
                    provider_message_id=outcome.provider_message_id,
                    dispatched_at=dispatched_at,
                    stub=dispatch_ctx.get("stub"),
                    database_url=dispatch_ctx.get("database_url"),
                )

        dispatched_rows.append(
            {
                "node_key": draft.node_key,
                "display_name": draft.display_name,
                "recipient_email": draft.recipient_email,
                "checkin_url": draft.checkin_url,
                "is_thread_linked": draft.is_thread_linked,
                "status": outcome.status,
                "reason": outcome.reason,
            }
        )

    result["sent_count"] = sent_n
    result["unconfigured_count"] = unconf_n
    result["failed_count"] = failed_n
    result["dispatched"] = dispatched_rows
    if sent_n > 0:
        result["status"] = "sent"
        parts = [f"Sent {sent_n} Claude reminder{'s' if sent_n != 1 else ''}"]
        if result["skipped"]["cooldown"]:
            parts.append(f"{len(result['skipped']['cooldown'])} recently nudged")
        if result["skipped"]["already_submitted"]:
            parts.append(f"{len(result['skipped']['already_submitted'])} already submitted")
        if failed_n:
            parts.append(f"{failed_n} failed")
        result["message"] = " · ".join(parts) + "."
    elif unconf_n > 0 and failed_n == 0:
        result["status"] = "unconfigured"
        result["delivery_mode"] = "copy_fallback"
        result["message"] = "Email delivery is not configured in this environment; copy the draft below."
    else:
        result["status"] = "failed"
        result["message"] = f"Failed to send {failed_n} reminder{'s' if failed_n != 1 else ''}; copy the draft below."
    return result


def prepare_manage_forecast(
    reader,
    *,
    action: str = "submit",
    program: str = "default",
    payload: Mapping[str, Any] | None = None,
    updated_by: UUID | None = None,
    now: datetime | None = None,
    environ: Mapping[str, str] | None = None,
    transport: Any = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Transactional prepare step for manage_forecast; separates out-of-transaction nudge sends."""
    act = str(action or "submit").strip().lower()
    if act not in VALID_ACTIONS:
        raise QueryError(f"action must be one of: {', '.join(sorted(VALID_ACTIONS))}.")
    data = dict(payload) if isinstance(payload, Mapping) else {}

    if act == "nudge":
        return prepare_nudge_forecast(
            reader,
            program=program,
            target_node_keys=data.get("target_node_keys"),
            mode=str(data.get("mode") or "all_overdue"),
            layer_filter=str(data.get("layer_filter") or "all"),
            include_stale=bool(data.get("include_stale", True)),
            channel=str(data.get("channel") or "email"),
            custom_note=data.get("custom_note"),
            fiscal_period=data.get("fiscal_period"),
            cycle_key=data.get("cycle_key"),
            dry_run=bool(data.get("dry_run", True)),
            updated_by=updated_by,
            now=now,
            environ=environ,
            transport=transport,
        )

    if act == "configure":
        return (
            configure_forecast_program(
                reader,
                program=program,
                title=data.get("title"),
                pipeline_id=data.get("pipeline_id"),
                cadence=data.get("cadence", "weekly"),
                final_due_weekday=int(data.get("final_due_weekday", 2)),
                final_due_time_local=str(data.get("final_due_time_local", "17:00")),
                timezone=data.get("timezone"),
                default_layer_offset_hours=int(data.get("default_layer_offset_hours", 24)),
                business_days_only=bool(data.get("business_days_only", True)),
                primary_call_category=str(data.get("primary_call_category", "most_likely")),
                categories=data.get("categories"),
                category_labels=data.get("category_labels"),
                hubspot_category_map=data.get("hubspot_category_map"),
                layer_schedules=data.get("layer_schedules"),
                nodes=data.get("nodes"),
                updated_by=updated_by,
                now=now,
            ),
            None,
        )

    if act == "submit":
        return (
            submit_forecast(
                reader,
                program=program,
                node_key=str(data.get("node_key") or ""),
                commit_amount=data.get("commit_amount"),
                worst_case_amount=data.get("worst_case_amount"),
                most_likely_amount=data.get("most_likely_amount"),
                best_case_amount=data.get("best_case_amount"),
                custom_categories=data.get("custom_categories"),
                rationale=data.get("rationale"),
                deal_verdicts=data.get("deal_verdicts"),
                call_actions=data.get("call_actions"),
                field_insights=data.get("field_insights"),
                replace_call_actions=bool(data.get("replace_call_actions", False)),
                replace_field_insights=bool(data.get("replace_field_insights", False)),
                fiscal_period=data.get("fiscal_period"),
                cycle_key=data.get("cycle_key"),
                source=data.get("source"),
                submission_kind=data.get("submission_kind"),
                expected_version=data.get("expected_version"),
                allow_locked_override=bool(data.get("allow_locked_override", False)),
                enforce_server_source=True,
                now=now,
            ),
            None,
        )

    if act == "link_thread":
        return (
            link_claude_thread(
                reader,
                program=program,
                node_key=data.get("node_key"),
                claude_thread_url=data.get("claude_thread_url"),
                now=now,
            ),
            None,
        )

    return (
        lock_forecast_cycle(
            reader,
            program=program,
            fiscal_period=data.get("fiscal_period"),
            cycle_key=data.get("cycle_key"),
            now=now,
        ),
        None,
    )


def finalize_manage_forecast(
    prepared: tuple[dict[str, Any], dict[str, Any] | None],
) -> dict[str, Any]:
    """Post-commit hook dispatching queued forecast nudges out-of-transaction."""
    return finalize_nudge_forecast(prepared)


def manage_forecast(
    reader,
    *,
    action: str = "submit",
    program: str = "default",
    payload: Mapping[str, Any] | None = None,
    updated_by: UUID | None = None,
    now: datetime | None = None,
    environ: Mapping[str, str] | None = None,
    transport: Any = None,
) -> dict[str, Any]:
    """Unified MCP dispatcher for configure / submit / link_thread / nudge / lock forecast operations."""
    prepared = prepare_manage_forecast(
        reader,
        action=action,
        program=program,
        payload=payload,
        updated_by=updated_by,
        now=now,
        environ=environ,
        transport=transport,
    )
    if prepared[1] is not None and _stub_store(reader) is None and is_real_pg_connection(getattr(reader, "conn", None)):
        return finalize_nudge_forecast(
            prepared,
            status_updater=lambda **kw: _update_notification_status(conn=reader.conn, **kw),
        )
    return finalize_nudge_forecast(prepared)
