"""Zero-Auth, Zero-Docker in-memory FairHarbor sandbox for `forkops-mcp --demo`.

Loads bundled synthetic FairHarbor fixtures (`fixtures/fairharbor/revenue_pulse_demo.json`)
directly into an immutable in-memory `Reader` so both official packages (`sales_analytics`, `sales_forecast`),
`list_packages`, `describe_package`, `inspect_workspace`, `get_goals`, `get_workspace_profile`, and
`run_workflow` work in <100ms with zero PostgreSQL or HubSpot credentials.
All mutating operations fail closed strictly.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from typing import Any, Literal
from uuid import UUID, uuid5

from forkops_core.auth.local import DEMO_FAIRHARBOR_TEAM_ID
from forkops_core.db.reader import QueryError
from forkops_core.paths import fairharbor_fixtures_dir
from forkops_core.protocols.auth import AccessDecision, ActorContext, CapabilityLevel
from forkops_core.time import local_date, period_label, resolve_zone

_DEMO_NS = UUID("8b6f2b3a-73c1-44ce-9775-6a7910051100")
_DEFAULT_PIPELINE_ID = "999000100"

_STAGE_DEFINITIONS: tuple[tuple[str, str, str, int, Decimal], ...] = (
    ("appointmentscheduled", "Discovery", "open", 1, Decimal("0.15")),
    ("qualifiedtobuy", "Qualified", "open", 2, Decimal("0.30")),
    ("presentationscheduled", "Demo", "open", 3, Decimal("0.50")),
    ("decisionmakerboughtin", "Proposal", "open", 4, Decimal("0.70")),
    ("contractsent", "Negotiation", "open", 5, Decimal("0.85")),
    ("closedwon", "Closed won", "closed_won", 6, Decimal("1.00")),
    ("closedlost", "Closed lost", "closed_lost", 7, Decimal("0.00")),
)

_STAGE_BY_LABEL: dict[str, tuple[str, str]] = {
    "closed won": ("closedwon", "closed_won"),
    "closed lost": ("closedlost", "closed_lost"),
    "discovery": ("appointmentscheduled", "open"),
    "qualified": ("qualifiedtobuy", "open"),
    "demo": ("presentationscheduled", "open"),
    "proposal": ("decisionmakerboughtin", "open"),
    "negotiation": ("contractsent", "open"),
}


def _parse_dt(raw: Any) -> datetime | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=UTC)
    text = str(raw).strip()
    try:
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _parse_dec(raw: Any) -> Decimal | None:
    if raw is None or raw == "":
        return None
    try:
        return Decimal(str(raw).strip())
    except Exception:
        return None


def _snapshot_ts(day: date, tz) -> datetime:
    """Return a UTC timestamp whose workspace-local calendar date is exactly `day`."""
    return datetime(day.year, day.month, day.day, 18, 0, tzinfo=tz).astimezone(UTC)


def _to_snapshot_deal(
    team_id: UUID,
    snap_id: UUID,
    d: Mapping[str, Any],
    *,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    merged = dict(d)
    if overrides:
        merged.update(overrides)
    return {
        "team_id": team_id,
        "snapshot_id": snap_id,
        "hubspot_id": merged["hubspot_id"],
        "name": merged["name"],
        "dealname": merged["dealname"],
        "amount": merged["amount"],
        "calibrated_amount": merged["calibrated_amount"],
        "stage": merged["stage"],
        "dealstage": merged["dealstage"],
        "stage_label": merged["stage_label"],
        "stage_class": merged["stage_class"],
        "pipeline_id": merged["pipeline_id"],
        "dealtype": merged["dealtype"],
        "closedate": merged["closedate"],
        "createdate": merged["createdate"],
        "owner_email": merged["owner_email"],
        "primary_company_id": merged["primary_company_id"],
        "revenue_fields": merged["revenue_fields"],
        "is_seed": merged.get("is_seed", True),
        "is_fixture": merged.get("is_fixture", False),
    }


def _build_demo_deal_property_history(
    *,
    team_id: UUID,
    deals: list[dict[str, Any]],
    as_of_day: date,
    tz,
) -> list[dict[str, Any]]:
    """Synthesize deterministic stage progression & close-date slip history for FairHarbor Demo deals.

    Powers stage dwell and slip history signals in `sales_forecast` without
    altering any deal's current `amount`, `closedate`, `dealstage`, or bitemporal `snapshot_deals`.
    """
    open_stage_ids = [sid for sid, _slbl, scls, _ord, _prob in _STAGE_DEFINITIONS if scls == "open"]
    open_idx_by_id = {sid: idx for idx, sid in enumerate(open_stage_ids)}
    open_idx_by_label = {
        slbl.lower(): idx
        for idx, (_sid, slbl, scls, _ord, _prob) in enumerate(
            [s for s in _STAGE_DEFINITIONS if s[2] == "open"]
        )
    }

    rows: list[dict[str, Any]] = []
    for d in deals:
        hid = str(d.get("hubspot_id") or "")
        if not hid:
            continue
        cr_dt = d.get("createdate")
        cd_dt = d.get("closedate")
        cr_day = local_date(cr_dt, timezone_name="America/Chicago") if cr_dt else None
        cd_day = local_date(cd_dt, timezone_name="America/Chicago") if cd_dt else None
        if cr_day is None or cr_day > as_of_day:
            continue

        scls = str(d.get("stage_class") or "open")
        end_day = cd_day if (scls in {"closed_won", "closed_lost"} and cd_day is not None) else as_of_day
        end_day = max(cr_day, min(end_day, as_of_day))

        if scls == "closed_won":
            path = [*open_stage_ids, "closedwon"]
        elif scls == "closed_lost":
            # Deterministic realistic drop-off across open funnel stages (2 to 5 open stages visited).
            digits = sum(ord(ch) for ch in hid)
            stop_depth = 2 + (digits % 4)  # 2, 3, 4, or 5 open stages before Closed lost
            path = [*open_stage_ids[:stop_depth], "closedlost"]
        else:
            cur_sid = str(d.get("stage") or "").strip()
            cur_lbl = str(d.get("dealstage") or d.get("stage_label") or "").strip().lower()
            idx = open_idx_by_id.get(cur_sid)
            if idx is None:
                idx = open_idx_by_label.get(cur_lbl, 0)
            path = open_stage_ids[: idx + 1]

        span_days = max(0, (end_day - cr_day).days)
        n_steps = len(path)
        for step_idx, st_id in enumerate(path):
            if n_steps <= 1:
                step_day = cr_day
            elif step_idx == n_steps - 1 and scls in {"closed_won", "closed_lost"}:
                step_day = end_day
            else:
                # Leave dwell in current stage for open deals by stopping entry ~15% before as_of_day
                denom = (n_steps - 1) if scls in {"closed_won", "closed_lost"} else n_steps
                offset = int(round((span_days * step_idx) / max(1, denom)))
                step_day = min(end_day, cr_day + timedelta(days=offset))
            rows.append(
                {
                    "team_id": team_id,
                    "hubspot_id": hid,
                    "property_name": "dealstage",
                    "value": st_id,
                    "observed_at": datetime(
                        step_day.year, step_day.month, step_day.day, 10 + (step_idx % 8), 0, tzinfo=tz
                    ).astimezone(UTC),
                }
            )

        # Realistic close-date history for slipped demo deals (consistent with snapshot_deals overrides).
        if hid == "990005":
            for obs_day, c_val in (
                (cr_day, "2026-10-20"),
                (min(as_of_day, cr_day + timedelta(days=12)), "2027-01-15"),
                (date(2026, 11, 12), cd_day.isoformat() if cd_day else "2027-02-20"),
            ):
                rows.append(
                    {
                        "team_id": team_id,
                        "hubspot_id": hid,
                        "property_name": "closedate",
                        "value": c_val,
                        "observed_at": datetime(obs_day.year, obs_day.month, obs_day.day, 14, 0, tzinfo=tz).astimezone(UTC),
                    }
                )
        elif cd_day is not None:
            rows.append(
                {
                    "team_id": team_id,
                    "hubspot_id": hid,
                    "property_name": "closedate",
                    "value": cd_day.isoformat(),
                    "observed_at": datetime(cr_day.year, cr_day.month, cr_day.day, 10, 5, tzinfo=tz).astimezone(UTC),
                }
            )

    rows.sort(key=lambda r: (str(r["hubspot_id"]), r["observed_at"], str(r["property_name"])))
    return rows


def _build_demo_forecast_tables(
    *,
    team_id: UUID,
    tz,
    reps_by_email: Mapping[str, Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Build deterministic 3-layer FairHarbor demo forecast program, cycles, and submissions."""
    prog_id = uuid5(_DEMO_NS, "fc-prog-default")
    forecast_programs = [
        {
            "program_id": prog_id,
            "team_id": team_id,
            "slug": "default",
            "title": "FairHarbor Sales Forecast",
            "pipeline_id": _DEFAULT_PIPELINE_ID,
            "cadence": "weekly",
            "final_due_weekday": 2,
            "final_due_time_local": "17:00",
            "timezone": "America/Chicago",
            "default_layer_offset_hours": 24,
            "business_days_only": True,
            "primary_call_category": "most_likely",
            "categories": ["commit", "most_likely", "best_case"],
            "hubspot_category_map": {},
            "layer_schedules": [],
            "is_active": True,
        }
    ]

    def _nid(key: str) -> UUID:
        return uuid5(_DEMO_NS, f"fc-node-{key}")

    cro_id = _nid("all_sales")
    east_id = _nid("east_region")
    west_id = _nid("west_region")
    raw_nodes: list[tuple[str, UUID | None, int, str, str, str, str | None]] = [
        ("all_sales", None, 0, "Executive", "rollup", "CRO Rollup", "cro@fairharbor.example"),
        ("east_region", cro_id, 1, "Manager", "rollup", "East Region", "east.vp@fairharbor.example"),
        ("west_region", cro_id, 1, "Manager", "rollup", "West Region", "west.vp@fairharbor.example"),
        ("maya", east_id, 2, "AE", "rep", "Maya", "maya@fairharbor.example"),
        ("sam", east_id, 2, "AE", "rep", "Sam", "sam@fairharbor.example"),
        ("jo", east_id, 2, "AE", "rep", "Jo", "jo@fairharbor.example"),
        ("priya", west_id, 2, "AE", "rep", "Priya", "priya@fairharbor.example"),
        ("marcus", west_id, 2, "AE", "rep", "Marcus", "marcus@fairharbor.example"),
        ("elena", west_id, 2, "AE", "rep", "Elena", "elena@fairharbor.example"),
    ]
    nodes: list[dict[str, Any]] = []
    node_id_by_key: dict[str, UUID] = {}
    for nk, parent_id, depth, llabel, ntype, dname, email in raw_nodes:
        nid = _nid(nk)
        node_id_by_key[nk] = nid
        if email and email in reps_by_email:
            dname = str(reps_by_email[email].get("name") or dname)
        nodes.append(
            {
                "node_id": nid,
                "team_id": team_id,
                "program_id": prog_id,
                "node_key": nk,
                "parent_node_id": parent_id,
                "layer_depth": depth,
                "layer_label": llabel,
                "node_type": ntype,
                "display_name": dname,
                "owner_email": email,
                "segment_filter": None,
                "pipeline_id": None,
                "due_offset_hours": None,
                "claude_thread_url": None,
                "is_active": True,
                "effective_from": None,
                "effective_to": None,
            }
        )

    cyc_q3_id = uuid5(_DEMO_NS, "fc-cyc-2026-W42")
    cyc_w46_id = uuid5(_DEMO_NS, "fc-cyc-2026-W46")
    cyc_w47_id = uuid5(_DEMO_NS, "fc-cyc-2026-W47")
    cycles = [
        {
            "cycle_id": cyc_q3_id,
            "team_id": team_id,
            "program_id": prog_id,
            "fiscal_period": "FY27 Q3",
            "cycle_key": "2026-W42",
            "cycle_label": "Wk 11 · Oct 14",
            "cycle_week_index": 11,
            "final_due_at": datetime(2026, 10, 14, 17, 0, tzinfo=tz).astimezone(UTC),
            "status": "locked",
            "locked_at": datetime(2026, 10, 14, 17, 15, tzinfo=tz).astimezone(UTC),
            "locked_by": "cro@fairharbor.example",
            "closed_won_at_lock": Decimal("910000"),
            "metadata": {
                "snapshot": {
                    "closed_won_qtd": 910000.0,
                    "open_pipeline": 640000.0,
                    "quota": 1180000.0,
                    "coverage_ratio": 2.37,
                    "human_call": 1185000.0,
                    "worst_case": 1045000.0,
                    "best_case": 1320000.0,
                    "model_p50": 1162000.0,
                    "submitted_count": 9,
                    "total_count": 9,
                }
            },
        },
        {
            "cycle_id": cyc_w46_id,
            "team_id": team_id,
            "program_id": prog_id,
            "fiscal_period": "FY27 Q4",
            "cycle_key": "2026-W46",
            "cycle_label": "Wk 2 · Nov 11",
            "cycle_week_index": 2,
            "final_due_at": datetime(2026, 11, 11, 17, 0, tzinfo=tz).astimezone(UTC),
            "status": "locked",
            "locked_at": datetime(2026, 11, 11, 17, 20, tzinfo=tz).astimezone(UTC),
            "locked_by": "cro@fairharbor.example",
            "closed_won_at_lock": Decimal("185000"),
            "metadata": {
                "snapshot": {
                    "closed_won_qtd": 185000.0,
                    "open_pipeline": 1620000.0,
                    "quota": 750000.0,
                    "coverage_ratio": 2.87,
                    "human_call": 710000.0,
                    "worst_case": 595000.0,
                    "best_case": 875000.0,
                    "model_p50": 698000.0,
                    "submitted_count": 9,
                    "total_count": 9,
                }
            },
        },
        {
            "cycle_id": cyc_w47_id,
            "team_id": team_id,
            "program_id": prog_id,
            "fiscal_period": "FY27 Q4",
            "cycle_key": "2026-W47",
            "cycle_label": "Wk 3 · Nov 18",
            "cycle_week_index": 3,
            "final_due_at": datetime(2026, 11, 18, 17, 0, tzinfo=tz).astimezone(UTC),
            "status": "open",
            "locked_at": None,
            "locked_by": None,
            "closed_won_at_lock": None,
            "metadata": {},
        },
    ]

    submissions: list[dict[str, Any]] = []

    def _add_sub(
        cycle_id: UUID,
        cycle_tag: str,
        node_key: str,
        email: str,
        submitted_at: datetime,
        due_at: datetime,
        closed_won_qtd: int,
        commit: int,
        most_likely: int,
        best_case: int,
        *,
        source: str = "human_mcp",
        rationale: str = "",
        kids_commit: int | None = None,
        kids_ml: int | None = None,
        kids_bc: int | None = None,
        deal_verdicts: list[dict[str, Any]] | None = None,
        call_actions: list[dict[str, Any]] | None = None,
    ) -> None:
        submissions.append(
            {
                "submission_id": uuid5(_DEMO_NS, f"fc-sub-{cycle_tag}-{node_key}"),
                "team_id": team_id,
                "program_id": prog_id,
                "cycle_id": cycle_id,
                "node_id": node_id_by_key[node_key],
                "node_key": node_key,
                "version": 1,
                "is_current": True,
                "submitted_by": None,
                "submitted_by_email": email,
                "submitted_at": submitted_at,
                "due_at": due_at,
                "is_late": submitted_at > due_at,
                "closed_won_qtd": Decimal(closed_won_qtd),
                "commit_amount": Decimal(commit),
                "most_likely_amount": Decimal(most_likely),
                "best_case_amount": Decimal(best_case),
                "custom_categories": {},
                "children_rollup_commit": Decimal(kids_commit) if kids_commit is not None else None,
                "children_rollup_most_likely": Decimal(kids_ml) if kids_ml is not None else None,
                "children_rollup_best_case": Decimal(kids_bc) if kids_bc is not None else None,
                "source": source,
                "rationale": rationale,
                "deal_verdicts": list(deal_verdicts or ()),
                "call_actions": list(call_actions or ()),
                "field_insights": [],
            }
        )

    # 1) FY27 Q3 locked cycle (powers forecast_accuracy & trailing_accuracy_panel)
    q3_due = datetime(2026, 10, 14, 17, 0, tzinfo=tz).astimezone(UTC)
    q3_sub = datetime(2026, 10, 14, 15, 0, tzinfo=tz).astimezone(UTC)
    q3_rep_calls = [
        ("maya", "maya@fairharbor.example", 160000, 190000, 215000, 240000),
        ("sam", "sam@fairharbor.example", 145000, 175000, 198000, 220000),
        ("jo", "jo@fairharbor.example", 130000, 155000, 180000, 205000),
        ("priya", "priya@fairharbor.example", 165000, 195000, 225000, 250000),
        ("marcus", "marcus@fairharbor.example", 155000, 180000, 205000, 230000),
        ("elena", "elena@fairharbor.example", 155000, 170000, 195000, 215000),
    ]
    for nk, em, qtd, cm, ml, bc in q3_rep_calls:
        _add_sub(cyc_q3_id, "q3", nk, em, q3_sub, q3_due, qtd, cm, ml, bc)
    _add_sub(
        cyc_q3_id, "q3", "east_region", "east.vp@fairharbor.example", q3_sub, q3_due,
        435000, 510000, 580000, 650000,
        kids_commit=520000, kids_ml=593000, kids_bc=665000,
        rationale="Haircut East rollup -$13K pending procurement sign-off.",
    )
    _add_sub(
        cyc_q3_id, "q3", "west_region", "west.vp@fairharbor.example", q3_sub, q3_due,
        475000, 535000, 610000, 680000,
        kids_commit=545000, kids_ml=625000, kids_bc=695000,
        rationale="Trimmed West commit -$15K for legal redlines.",
    )
    _add_sub(
        cyc_q3_id, "q3", "all_sales", "cro@fairharbor.example", q3_sub, q3_due,
        910000, 1045000, 1185000, 1320000,
        kids_commit=1045000, kids_ml=1190000, kids_bc=1330000,
        rationale="Final Q3 board commit locked at $1.185M.",
    )

    # 2) FY27 Q4 prior week locked cycle (2026-W46 -> powers WoW waterfall)
    w46_due = datetime(2026, 11, 11, 17, 0, tzinfo=tz).astimezone(UTC)
    w46_sub = datetime(2026, 11, 11, 14, 30, tzinfo=tz).astimezone(UTC)
    w46_reps = [
        ("maya", "maya@fairharbor.example", 41000, 115000, 136000, 165000),
        ("sam", "sam@fairharbor.example", 38000, 102000, 120000, 148000),
        ("jo", "jo@fairharbor.example", 0, 82000, 108000, 135000),
        ("priya", "priya@fairharbor.example", 48000, 118000, 138000, 170000),
        ("marcus", "marcus@fairharbor.example", 32000, 96000, 116000, 142000),
        ("elena", "elena@fairharbor.example", 26000, 88000, 106000, 132000),
    ]
    for nk, em, qtd, cm, ml, bc in w46_reps:
        _add_sub(cyc_w46_id, "w46", nk, em, w46_sub, w46_due, qtd, cm, ml, bc)
    _add_sub(
        cyc_w46_id, "w46", "east_region", "east.vp@fairharbor.example", w46_sub, w46_due,
        79000, 295000, 355000, 440000,
        kids_commit=299000, kids_ml=364000, kids_bc=448000,
    )
    _add_sub(
        cyc_w46_id, "w46", "west_region", "west.vp@fairharbor.example", w46_sub, w46_due,
        106000, 300000, 358000, 440000,
        kids_commit=302000, kids_ml=360000, kids_bc=444000,
    )
    _add_sub(
        cyc_w46_id, "w46", "all_sales", "cro@fairharbor.example", w46_sub, w46_due,
        185000, 595000, 710000, 875000,
        kids_commit=595000, kids_ml=713000, kids_bc=880000,
    )

    # 3) FY27 Q4 current open cycle (2026-W47 -> live call command center & decisions ledger)
    w47_rep_due = datetime(2026, 11, 17, 17, 0, tzinfo=tz).astimezone(UTC)
    w47_mgr_due = datetime(2026, 11, 18, 17, 0, tzinfo=tz).astimezone(UTC)
    w47_sub = datetime(2026, 11, 17, 15, 0, tzinfo=tz).astimezone(UTC)
    w47_mgr_sub = datetime(2026, 11, 18, 11, 30, tzinfo=tz).astimezone(UTC)
    w47_reps = [
        ("maya", "maya@fairharbor.example", 61000, 128000, 148000, 178000,
         "Harborview Health security review cleared; mutual close plan locked for Dec 18."),
        ("sam", "sam@fairharbor.example", 52000, 108000, 126000, 154000,
         "Redwood Biotech technical sign-off scheduled; pricing proposal under CFO review."),
        ("jo", "jo@fairharbor.example", 0, 95000, 118000, 145000,
         "Beacon Financial redlines in final turn; executive sponsor aligned on Dec 28 signature."),
        ("priya", "priya@fairharbor.example", 68000, 132000, 152000, 182000,
         "Crestline Logistics upsized +$12K after multi-site module added."),
        ("marcus", "marcus@fairharbor.example", 48000, 104000, 122000, 150000,
         "Summit Insurance procurement review underway for Jan 20 close."),
        ("elena", "elena@fairharbor.example", 40000, 96000, 112000, 138000,
         "Mid-market expansion pipeline converting steadily; two renewals tracking to commit."),
    ]
    for nk, em, qtd, cm, ml, bc, rat in w47_reps:
        _add_sub(cyc_w47_id, "w47", nk, em, w47_sub, w47_rep_due, qtd, cm, ml, bc, rationale=rat)

    _add_sub(
        cyc_w47_id, "w47", "east_region", "east.vp@fairharbor.example", w47_mgr_sub, w47_mgr_due,
        113000, 326000, 384000, 470000,
        source="call_override",
        kids_commit=331000, kids_ml=392000, kids_bc=477000,
        rationale="Haircut East -$8K on Beacon Financial legal timing risk.",
        deal_verdicts=[
            {
                "hubspot_id": "990006",
                "category": "commit",
                "note": "Hold in commit with exec sponsor call required by Friday.",
            },
            {
                "hubspot_id": "990001",
                "category": "commit",
                "note": "Security sign-off complete; procurement paper in flight.",
            },
        ],
        call_actions=[
            {
                "id": "act_demo_beacon_gc",
                "deal_hubspot_id": "990006",
                "hubspot_id": "990006",
                "owner_email": "jo@fairharbor.example",
                "due_date": "2026-11-22",
                "status": "open",
                "action": "Confirm legal redline turnaround with Beacon General Counsel.",
            }
        ],
    )
    _add_sub(
        cyc_w47_id, "w47", "west_region", "west.vp@fairharbor.example", w47_mgr_sub, w47_mgr_due,
        156000, 328000, 382000, 465000,
        source="call_override",
        kids_commit=332000, kids_ml=386000, kids_bc=470000,
        rationale="Applied -$4K timing buffer on Summit Insurance procurement.",
        deal_verdicts=[
            {
                "hubspot_id": "990002",
                "category": "commit",
                "note": "Expanded scope verified by VP Operations.",
            }
        ],
        call_actions=[
            {
                "id": "act_demo_summit_roi",
                "deal_hubspot_id": "990004",
                "hubspot_id": "990004",
                "owner_email": "marcus@fairharbor.example",
                "due_date": "2026-11-25",
                "status": "open",
                "action": "Lock executive sponsor ROI review on Summit Insurance.",
            }
        ],
    )
    _add_sub(
        cyc_w47_id, "w47", "all_sales", "cro@fairharbor.example", w47_mgr_sub, w47_mgr_due,
        269000, 650000, 758000, 925000,
        source="call_override",
        kids_commit=654000, kids_ml=766000, kids_bc=935000,
        rationale="CRO call set at $758K (+$8K above plan) with -$8K contingency buffer.",
    )
    return forecast_programs, nodes, cycles, submissions


@lru_cache(maxsize=1)
def load_fairharbor_memory_tables() -> dict[str, Any]:
    """Load & normalize FairHarbor fixture JSON into Core v1 table rows once per process."""
    fixture_path = fairharbor_fixtures_dir() / "revenue_pulse_demo.json"
    raw = json.loads(fixture_path.read_text(encoding="utf-8"))
    team_id = DEMO_FAIRHARBOR_TEAM_ID
    observed_at = _parse_dt(raw.get("observed_at")) or datetime(2026, 11, 19, 20, 28, 57, tzinfo=UTC)
    as_of_str = str(raw.get("as_of") or "2026-11-18")
    as_of_day = date.fromisoformat(as_of_str)
    portal_id = str(raw.get("portal_id") or "999000001")
    tz = resolve_zone("America/Chicago")

    # Build deals, companies, and reps from the fixture JSON.
    deals: list[dict[str, Any]] = []
    companies_by_id: dict[str, dict[str, Any]] = {}
    reps_by_email: dict[str, dict[str, Any]] = {}

    for idx, item in enumerate(raw.get("deals", [])):
        rf = dict(item.get("revenue_fields") or {})
        amt = _parse_dec(rf.get("amount")) or Decimal("0")
        raw_stage = str(item.get("dealstage") or "Proposal").strip()
        stage_id, sclass = _STAGE_BY_LABEL.get(raw_stage.lower(), ("decisionmakerboughtin", "open"))
        owner_email = str(item.get("owner_email") or "").strip().lower() or None
        pipe_id = str(item.get("pipeline_id") or _DEFAULT_PIPELINE_ID)
        comp_id = rf.get("primary_company_id")
        close_dt = _parse_dt(item.get("closedate"))
        raw_create_dt = _parse_dt(item.get("createdate"))
        # Normalize HubSpot import timestamps (where createdate > closedate) into realistic
        # deterministic B2B sales cycles so demo Sales Trends, Plan Q+1 Forward Coverage,
        # Sales Forecast calibrate cleanly without touching raw §9 JSON.
        if raw_create_dt is None or (close_dt is not None and raw_create_dt > close_dt):
            cycle_days = 26 + ((int(str(item["hubspot_id"])[-4:]) + idx * 7) % 44)
            create_dt = (close_dt - timedelta(days=cycle_days)) if close_dt else (observed_at - timedelta(days=30))
        else:
            create_dt = raw_create_dt
        deal_name = str(item.get("dealname") or f"Deal {item.get('hubspot_id')}")
        company_name = deal_name.split("—")[0].strip() if "—" in deal_name else deal_name

        if comp_id and str(comp_id) not in companies_by_id:
            emp_raw = rf.get("company_size")
            try:
                emp_int = int(str(emp_raw)) if emp_raw not in (None, "") else None
            except ValueError:
                emp_int = None
            companies_by_id[str(comp_id)] = {
                "team_id": team_id,
                "hubspot_id": str(comp_id),
                "name": company_name,
                "domain": f"{company_name.lower().replace(' ', '')}.example",
                "industry": rf.get("company_industry"),
                "numberofemployees": emp_int,
                "annualrevenue": None,
                "city": "Austin",
                "state": "TX",
                "country": "US",
                "postal_code": "78701",
                "extra_properties": {},
            }

        if owner_email and owner_email not in reps_by_email:
            local = owner_email.split("@")[0].split("+")[-1].title()
            reps_by_email[owner_email] = {
                "team_id": team_id,
                "email": owner_email,
                "hubspot_owner_id": f"owner-{local.lower()}",
                "name": local,
                "is_active": True,
            }

        deals.append(
            {
                "team_id": team_id,
                "hubspot_id": str(item["hubspot_id"]),
                "name": deal_name,
                "dealname": deal_name,
                "amount": amt,
                "calibrated_amount": amt,
                "stage": stage_id,
                "dealstage": raw_stage,
                "stage_label": raw_stage,
                "stage_class": sclass,
                "pipeline_id": pipe_id,
                "closedate": close_dt,
                "createdate": create_dt,
                "owner_id": reps_by_email[owner_email]["hubspot_owner_id"] if owner_email else None,
                "owner_email": owner_email,
                "dealtype": rf.get("deal_type") or "New Business",
                "primary_company_id": str(comp_id) if comp_id else None,
                "company_name": company_name,
                "revenue_fields": rf,
                "is_seed": True,
                "is_fixture": False,
            }
        )

    # Synthetic active FY27 Q4 & FY28 Q1 open pipeline deals across all 6 reps so
    # Sales Analytics coverage/movement/Plan Q+1 and Sales Forecast
    # both showcase realistic books.
    open_templates = [
        ("990001", "Harborview Health — Enterprise", "decisionmakerboughtin", "Proposal", "145000", "2026-12-18", "2026-10-12", "maya@fairharbor.example", "HOSPITAL_HEALTH_CARE", "1200"),
        ("990002", "Crestline Logistics — Platform", "contractsent", "Negotiation", "162000", "2026-12-22", "2026-10-08", "priya@fairharbor.example", "LOGISTICS_AND_SUPPLY_CHAIN", "2500"),
        ("990003", "Redwood Biotech — Analytics", "presentationscheduled", "Demo", "134000", "2027-01-12", "2026-10-20", "sam@fairharbor.example", "BIOTECHNOLOGY", "750"),
        ("990004", "Summit Insurance — Multi-year", "decisionmakerboughtin", "Proposal", "158000", "2027-01-20", "2026-10-15", "marcus@fairharbor.example", "INSURANCE", "5000"),
        ("990005", "Alder Software — Expansion", "qualifiedtobuy", "Qualified", "94000", "2027-02-15", "2026-11-04", "elena@fairharbor.example", "COMPUTER_SOFTWARE", "400"),
        ("990006", "Beacon Financial — Platform", "contractsent", "Negotiation", "175000", "2026-12-28", "2026-10-02", "jo@fairharbor.example", "FINANCIAL_SERVICES", "1200"),
        ("990007", "Silverline Robotics — Pilot", "presentationscheduled", "Demo", "88000", "2027-03-10", "2026-11-09", "maya@fairharbor.example", "INDUSTRIAL_AUTOMATION", "750"),
        ("990008", "Northwind Energy — Enterprise", "qualifiedtobuy", "Qualified", "125000", "2027-03-22", "2026-11-12", "priya@fairharbor.example", "OIL_ENERGY", "5000"),
        ("990009", "Cascadia Cloud — Scale Tier", "decisionmakerboughtin", "Proposal", "128000", "2027-01-15", "2026-11-14", "elena@fairharbor.example", "COMPUTER_SOFTWARE", "850"),
        ("990010", "Meridian MedTech — Core Suite", "contractsent", "Negotiation", "118000", "2026-12-15", "2026-11-17", "maya@fairharbor.example", "MEDICAL_DEVICES", "1500"),
        ("990011", "Oakridge Capital — Governance", "presentationscheduled", "Demo", "112000", "2027-01-24", "2026-11-12", "sam@fairharbor.example", "FINANCIAL_SERVICES", "600"),
        ("990012", "Vanguard Freight — Operations", "decisionmakerboughtin", "Proposal", "105000", "2027-01-18", "2026-10-25", "jo@fairharbor.example", "LOGISTICS_AND_SUPPLY_CHAIN", "2200"),
        ("990013", "Keystone BioLabs — Enterprise", "qualifiedtobuy", "Qualified", "115000", "2027-01-26", "2026-11-03", "marcus@fairharbor.example", "BIOTECHNOLOGY", "1100"),
        ("990014", "Helios Grid — Fleet Analytics", "presentationscheduled", "Demo", "108000", "2027-01-28", "2026-11-06", "priya@fairharbor.example", "OIL_ENERGY", "3200"),
    ]
    for hid, dname, stg_id, stg_lbl, amt_s, cdate_s, crdate_s, owner, ind, size in open_templates:
        amt = Decimal(amt_s)
        close_dt = datetime.fromisoformat(f"{cdate_s}T12:00:00-06:00")
        create_dt = datetime.fromisoformat(f"{crdate_s}T10:00:00-06:00")
        deals.append(
            {
                "team_id": team_id,
                "hubspot_id": hid,
                "name": dname,
                "dealname": dname,
                "amount": amt,
                "calibrated_amount": amt,
                "stage": stg_id,
                "dealstage": stg_lbl,
                "stage_label": stg_lbl,
                "stage_class": "open",
                "pipeline_id": _DEFAULT_PIPELINE_ID,
                "closedate": close_dt,
                "createdate": create_dt,
                "owner_id": reps_by_email.get(owner, {}).get("hubspot_owner_id"),
                "owner_email": owner,
                "dealtype": "New Business",
                "primary_company_id": None,
                "company_name": dname.split("—")[0].strip(),
                "revenue_fields": {
                    "amount": amt_s,
                    "deal_type": "New Business",
                    "company_industry": ind,
                    "company_size": size,
                },
                "is_seed": True,
                "is_fixture": False,
            }
        )

    # Create exact bitemporal point-in-time demo snapshots covering:
    # - 2026-08-18: FY27 Q3 Day 18 (exact STLQ for coverage & ML backtest checkpoint)
    # - 2026-10-31: FY27 Q3 End (exact prior_end for STLQ conversion)
    # - 2026-11-01: FY27 Q4 Start (exact MTD & QTD start for pipeline_movement)
    # - 2026-11-11: FY27 Q4 Week-ago (exact 7d week start for pipeline_movement)
    # - 2026-11-16 & 2026-11-17: exact yesterday & day starts for pipeline_movement
    # - 2026-11-18: current as_of snapshot
    snap_dates: tuple[tuple[str, date, str], ...] = (
        ("snap-stlq", date(2026, 8, 18), "FairHarbor STLQ Demo Snapshot"),
        ("snap-q3-end", date(2026, 10, 31), "FairHarbor Prior Quarter End Demo Snapshot"),
        ("snap-q4-start", date(2026, 11, 1), "FairHarbor Q4 Start Demo Snapshot"),
        ("snap-week", date(2026, 11, 11), "FairHarbor Week-Ago Demo Snapshot"),
        ("snap-prev2", date(2026, 11, 16), "FairHarbor Two-Days-Ago Demo Snapshot"),
        ("snap-prev1", date(2026, 11, 17), "FairHarbor Yesterday Demo Snapshot"),
        ("snap-curr", as_of_day, "FairHarbor Current Demo Snapshot"),
    )
    snapshots: list[dict[str, Any]] = []
    snap_id_by_tag: dict[str, UUID] = {}
    for tag, sday, slabel in snap_dates:
        sid = uuid5(_DEMO_NS, tag)
        snap_id_by_tag[tag] = sid
        snapshots.append(
            {
                "team_id": team_id,
                "snapshot_id": sid,
                "taken_at": _snapshot_ts(sday, tz),
                "is_demo": True,
                "label": slabel,
            }
        )

    snapshot_deals: list[dict[str, Any]] = []
    for tag, sday, _slabel in snap_dates:
        sid = snap_id_by_tag[tag]
        for d in deals:
            hid = d["hubspot_id"]
            c_day = local_date(d["closedate"], timezone_name="America/Chicago") if d.get("closedate") else None
            cr_day = local_date(d["createdate"], timezone_name="America/Chicago") if d.get("createdate") else None

            # Exclude deals not yet created on snapshot day (so New inflow works naturally).
            if cr_day is not None and cr_day > sday:
                continue

            overrides: dict[str, Any] = {}
            # Any deal that closed AFTER sday was still open on sday (powers STLQ conversion,
            # ML backtest, and Closed won / Closed lost movement buckets honestly!).
            if d["stage_class"] in {"closed_won", "closed_lost"} and c_day is not None and c_day > sday:
                overrides = {
                    "stage": "decisionmakerboughtin",
                    "dealstage": "Proposal",
                    "stage_label": "Proposal",
                    "stage_class": "open",
                }
            # Realistic in-quarter amount upsizes, downsizings, and close-date slips across Q4 windows:
            if sday <= date(2026, 11, 11):
                if hid == "990002":
                    overrides["amount"] = Decimal("140000")
                    overrides["calibrated_amount"] = Decimal("140000")
                elif hid == "990003":
                    overrides["amount"] = Decimal("146000")
                    overrides["calibrated_amount"] = Decimal("146000")
                elif hid == "990005":
                    # Originally slated for FY27 Q4 before slipping to FY28 Q1
                    overrides["closedate"] = datetime.fromisoformat("2027-01-15T12:00:00-06:00")
            if sday <= date(2026, 11, 16) and hid == "990001":
                overrides["amount"] = Decimal("130000")
                overrides["calibrated_amount"] = Decimal("130000")
            if sday <= date(2026, 11, 17) and hid == "990009":
                overrides["amount"] = Decimal("115000")
                overrides["calibrated_amount"] = Decimal("115000")

            snapshot_deals.append(_to_snapshot_deal(team_id, sid, d, overrides=overrides))

    # Unified dimensional goals for FY27 Q3 (STLQ), FY27 Q4 (current), and FY28 Q1 (Plan Q+1).
    ver_id = uuid5(_DEMO_NS, "goal-v1")
    active_q = period_label(as_of_day, monthly=False, fy_start_month=2)
    goal_specs = [
        # Prior quarter FY27 Q3 targets (matching Q3 book $1.18M)
        ("team", "team", "FY27 Q3", Decimal("1180000")),
        ("rep", "maya@fairharbor.example", "FY27 Q3", Decimal("210000")),
        ("rep", "priya@fairharbor.example", "FY27 Q3", Decimal("205000")),
        ("rep", "sam@fairharbor.example", "FY27 Q3", Decimal("195000")),
        ("rep", "marcus@fairharbor.example", "FY27 Q3", Decimal("195000")),
        ("rep", "jo@fairharbor.example", "FY27 Q3", Decimal("190000")),
        ("rep", "elena@fairharbor.example", "FY27 Q3", Decimal("185000")),
        # Current quarter FY27 Q4 targets ($750k total)
        ("team", "team", active_q, Decimal("750000")),
        ("rep", "maya@fairharbor.example", active_q, Decimal("140000")),
        ("rep", "priya@fairharbor.example", active_q, Decimal("135000")),
        ("rep", "sam@fairharbor.example", active_q, Decimal("125000")),
        ("rep", "marcus@fairharbor.example", active_q, Decimal("120000")),
        ("rep", "jo@fairharbor.example", active_q, Decimal("115000")),
        ("rep", "elena@fairharbor.example", active_q, Decimal("115000")),
        # Next quarter FY28 Q1 target (powers dynamic Q+1 forward coverage / Plan Q+1)
        ("team", "team", "FY28 Q1", Decimal("825000")),
    ]
    goal_versions = [
        {
            "team_id": team_id,
            "version_id": ver_id,
            "version": 1,
            "source": "demo",
            "note": "FairHarbor synthetic demo goals",
            "confirmed_by": "demo@fairharbor.example",
            "confirmed_at": observed_at,
        }
    ]
    goal_version_rows: list[dict[str, Any]] = []
    goal_active: list[dict[str, Any]] = []
    snapshot_goal_rows: list[dict[str, Any]] = []
    all_snap_ids = [snap_id_by_tag[tag] for tag, _, _ in snap_dates]
    for dtype, dval, period, amt in goal_specs:
        rid = uuid5(_DEMO_NS, f"goal-row-{dtype}-{dval.lower()}-{period}")
        subj = "team" if dtype == "team" else dval
        row = {
            "team_id": team_id,
            "version_id": ver_id,
            "row_id": rid,
            "subject": subj,
            "period": period,
            "metric": "closed_won",
            "dimension_type": dtype,
            "dimension_key": "",
            "dimension_value": dval,
            "pipeline_id": None,
            "amount": amt,
            "source": "demo",
            "applied": True,
            "citation_note": "FairHarbor demo target",
        }
        goal_version_rows.append(row)
        goal_active.append(
            {
                "team_id": team_id,
                "period": period,
                "metric": "closed_won",
                "dimension_type": dtype,
                "dimension_key": "",
                "dimension_value_norm": dval.lower(),
                "pipeline_id_norm": "",
                "version_id": ver_id,
                "row_id": rid,
                "subject": subj,
                "updated_at": observed_at,
            }
        )
        for snap_id in all_snap_ids:
            snapshot_goal_rows.append(
                {
                    "team_id": team_id,
                    "snapshot_id": snap_id,
                    "version_id": ver_id,
                    "row_id": rid,
                    "subject": subj,
                    "period": period,
                    "metric": "closed_won",
                    "dimension_type": dtype,
                    "dimension_key": "",
                    "dimension_value": dval,
                    "pipeline_id": None,
                    "amount": amt,
                    "source": "demo",
                }
            )

    pipeline_stages = [
        {
            "team_id": team_id,
            "pipeline_id": _DEFAULT_PIPELINE_ID,
            "stage_id": sid,
            "pipeline_label": "FairHarbor Sales",
            "stage_label": slbl,
            "display_order": order,
            "probability": prob,
            "stage_class": scls,
            "is_default_pipeline": True,
        }
        for sid, slbl, scls, order, prob in _STAGE_DEFINITIONS
    ]

    fc_programs, fc_nodes, fc_cycles, fc_subs = _build_demo_forecast_tables(
        team_id=team_id,
        tz=tz,
        reps_by_email=reps_by_email,
    )
    deal_property_history = _build_demo_deal_property_history(
        team_id=team_id,
        deals=deals,
        as_of_day=as_of_day,
        tz=tz,
    )

    return {
        "workspaces": [
            {
                "team_id": team_id,
                "name": "FairHarbor Demo Workspace",
                "timezone": "America/Chicago",
                "permission_aware_sync": False,
                "metadata": {"demo": True},
            }
        ],
        "workspace_semantic_profile": [
            {
                "team_id": team_id,
                "fiscal_year_start_month": 2,
                "revenue_field": "amount",
                "currency_code": "USD",
                "default_pipeline_id": _DEFAULT_PIPELINE_ID,
                "excluded_deal_types": [],
                "excluded_stage_ids": [],
                "excluded_owner_emails": [],
                "dimension_mappings": {"industry": "company_industry", "segment": "deal_type"},
                "calibration_status": "owner_confirmed",
                "calibration_evidence": {"source": "fairharbor_demo"},
            }
        ],
        "workspace_rulebook_versions": [
            {
                "team_id": team_id,
                "version": 1,
                "profile": {
                    "fiscal_year_start_month": 2,
                    "revenue_field": "amount",
                    "close_date_field": None,
                    "currency_code": "USD",
                    "default_pipeline_id": _DEFAULT_PIPELINE_ID,
                    "excluded_deal_types": [],
                    "excluded_stage_ids": [],
                    "excluded_owner_emails": [],
                    "dimension_mappings": {"industry": "company_industry", "segment": "deal_type"},
                    "segments": {},
                    "calibration_status": "owner_confirmed",
                    "calibration_evidence": {"source": "fairharbor_demo"},
                },
                "shared_rules": [],
                "note": "FairHarbor synthetic demo rulebook",
                "created_by": "demo@fairharbor.example",
                "created_at": observed_at,
            }
        ],
        "workspace_field_catalog": [],
        "sync_state": [
            {"team_id": team_id, "key": "hubspot.portal_id", "value": portal_id},
            {"team_id": team_id, "key": "hubspot.pipeline_id", "value": _DEFAULT_PIPELINE_ID},
            {"team_id": team_id, "key": "hubspot.last_poll_at", "value": observed_at.isoformat()},
            {"team_id": team_id, "key": "hubspot.last_full_poll_at", "value": observed_at.isoformat()},
            {"team_id": team_id, "key": "hubspot.company_access", "value": "true"},
            {"team_id": team_id, "key": "hubspot.schema_fields", "value": json.dumps(raw.get("schema") or [])},
        ],
        "sync_cursors": [],
        "reps": list(reps_by_email.values()),
        "companies": list(companies_by_id.values()),
        "deals": deals,
        "deal_property_history": deal_property_history,
        "pipeline_stages": pipeline_stages,
        "snapshots": snapshots,
        "snapshot_deals": snapshot_deals,
        "snapshot_goal_rows": snapshot_goal_rows,
        "goal_versions": goal_versions,
        "goal_version_rows": goal_version_rows,
        "goal_active": goal_active,
        "hubspot_goal_targets": [],
        "products": [],
        "line_items": [],
        "quotes": [],
        "forecasts": [],
        "package_runs": [],
        "forecast_programs": fc_programs,
        "forecast_hierarchy_nodes": fc_nodes,
        "forecast_cycles": fc_cycles,
        "forecast_submissions": fc_subs,
        "forecast_notifications_ledger": [],
    }


class DemoMemoryReader:
    """In-memory read-only `Reader` implementation backed by FairHarbor demo fixtures."""

    def __init__(self, actor: ActorContext) -> None:
        self.conn = None
        self.actor = actor
        self.team_id = actor.team_id
        self.user_id = actor.actor_user_id
        self.actor_role = actor.actor_role
        self.actor_email = actor.actor_email
        self.row_scope = dict(actor.row_scope)
        self.permission_aware_sync = False
        self._tables = load_fairharbor_memory_tables()

    @property
    def forecast_programs(self) -> list[dict[str, Any]]:
        return list(self._tables.get("forecast_programs", []))

    @property
    def forecast_hierarchy_nodes(self) -> list[dict[str, Any]]:
        return list(self._tables.get("forecast_hierarchy_nodes", []))

    @property
    def forecast_cycles(self) -> list[dict[str, Any]]:
        return list(self._tables.get("forecast_cycles", []))

    @property
    def forecast_submissions(self) -> list[dict[str, Any]]:
        return list(self._tables.get("forecast_submissions", []))

    @contextmanager
    def rls_scope(self):
        yield

    @contextmanager
    def cached_reads(self):
        yield self

    def rows(self, table: str, snapshot_id: Any | None = None) -> list[dict[str, Any]]:
        data = list(self._tables.get(table, []))
        if snapshot_id is not None and table in {"snapshot_deals", "snapshot_goal_rows"}:
            sid = str(snapshot_id)
            return [r for r in data if str(r.get("snapshot_id")) == sid]
        return data

    def workspace(self) -> dict[str, Any] | None:
        ws = self._tables.get("workspaces") or []
        return dict(ws[0]) if ws else None

    def semantic_profile(self) -> dict[str, Any] | None:
        profs = self._tables.get("workspace_semantic_profile") or []
        return dict(profs[0]) if profs else None

    def rulebook_versions(self, *, limit: int = 20) -> list[dict[str, Any]]:
        rows = sorted(
            (dict(r) for r in self._tables.get("workspace_rulebook_versions", [])),
            key=lambda r: int(r.get("version") or 0),
            reverse=True,
        )
        return rows[: max(1, min(100, int(limit)))]

    def latest_rulebook_version(self, *, version: int | None = None) -> dict[str, Any] | None:
        rows = self.rulebook_versions(limit=100)
        if not rows:
            return None
        if version is not None:
            for r in rows:
                if int(r.get("version") or 0) == int(version):
                    return dict(r)
            return None
        return dict(rows[0])

    def sync_state_map(self) -> dict[str, str]:
        return {str(r["key"]): str(r["value"]) for r in self._tables.get("sync_state", [])}

    def sync_state(self) -> dict[str, str]:
        return self.sync_state_map()

    def deal_history(self, cutoff: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        del cutoff
        return [], []

    def has_deal_versions(self) -> bool:
        return False

    def live_tracking_since(self) -> Any:
        return None

    def earliest_deal_version_at(self, pipeline_id: str | None = None) -> Any:
        del pipeline_id
        return None

    def deal_versions_as_of(
        self,
        cutoff: Any,
        *,
        pipeline_id: str | None = None,
        include_deleted: bool = False,
    ) -> list[dict[str, Any]]:
        del cutoff, pipeline_id, include_deleted
        return []

    def deal_versions_created_at_map(self) -> dict[str, Any]:
        return {}

    def deal_created_at_map(self) -> dict[str, Any]:
        return {}

    def earliest_history_at(self, pipeline_id: str | None = None) -> Any:
        del pipeline_id
        return None

    def deal_history_meta(self) -> list[dict[str, Any]]:
        return []

    def deal_history_stream(
        self,
        properties: Any = None,
        property_names: Any = None,
    ) -> list[dict[str, Any]]:
        rows = list(self._tables.get("deal_property_history", []))
        selected = properties if properties is not None else property_names
        if selected:
            wanted = {str(p).strip().lower() for p in selected if str(p).strip()}
            rows = [r for r in rows if str(r.get("property_name") or "").strip().lower() in wanted]
        return rows


class DemoMemoryAuthProvider:
    """Zero-Auth, Zero-Docker `AuthScopeProvider` over in-memory FairHarbor fixtures."""

    provider_id = "demo_memory"

    def resolve_actor(
        self,
        *,
        headers: Mapping[str, str] | None = None,
        transport: Literal["stdio", "http"] = "stdio",
    ) -> ActorContext:
        del headers, transport
        return ActorContext(
            team_id=DEMO_FAIRHARBOR_TEAM_ID,
            actor_role="viewer",
            actor_email="demo@fairharbor.example",
            scopes=("packages:run",),
            row_scope={},
            permission_aware_sync=False,
            is_demo=True,
        )

    def check_capability(
        self,
        actor: ActorContext,
        level: CapabilityLevel,
    ) -> tuple[bool, str | None]:
        del actor
        if level == "run":
            return True, None
        return False, "Zero-Auth Demo MCP is strictly read-only."

    def check_package_access(
        self,
        reader: Any,
        actor: ActorContext,
        package_name: str,
        *,
        require_owner: bool = False,
    ) -> AccessDecision:
        del reader, package_name
        if require_owner:
            return AccessDecision(
                allowed=False,
                effective_role="viewer",
                effective_row_scope={},
                reason="Zero-Auth Demo MCP is strictly read-only.",
            )
        return AccessDecision(
            allowed=True,
            effective_role=actor.actor_role,
            effective_row_scope={},
        )

    @contextmanager
    def open_reader(self, actor: ActorContext):
        yield DemoMemoryReader(actor)

    @contextmanager
    def open_writer(self, actor: ActorContext):
        del actor
        raise QueryError("Zero-Auth Demo MCP is strictly read-only and does not permit writes.")
