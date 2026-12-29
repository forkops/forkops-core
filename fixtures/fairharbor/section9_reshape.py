"""Deterministic, preview-only reshape of the demo book. No persistence or HTTP writes."""

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

import psycopg
from packages.sales_analytics.engine.coverage import compute_coverage
from packages.sales_analytics.engine.pacing import TZ, chicago_date, compute_quarter, pct

from forkops_core.connectors.sync.snapshots import take_live_snapshot
from forkops_core.db.store import Store
from forkops_core.goals.service import capture_snapshot_goals, record_goal_version
from forkops_core.protocols.goals import GoalRow

JO_EMAIL = 'jo@fairharbor.example'
JO_CHANGE_ON = date(2026, 11, 18)
SNAPSHOT_DATES = (
    date(2026, 8, 4), date(2026, 8, 11),
    *(date(2026, 8, day) for day in range(12, 19)),
    date(2026, 10, 28), date(2026, 10, 31), date(2026, 11, 4), date(2026, 11, 11),
    *(date(2026, 11, day) for day in range(12, 19)),
)

def demo_timestamp(day: date, now: datetime, first_live: datetime | None = None) -> datetime | None:
    if day > chicago_date(now):
        return None
    taken = min(datetime.combine(day, time(6), TZ), now - timedelta(microseconds=1))
    if first_live is not None:
        taken = min(taken, first_live - timedelta(microseconds=1))
    return taken if chicago_date(taken) == day else None

def reconstruct_deals(current: list[dict], as_of: date, negotiation_id: str) -> list[dict]:
    createdates = [chicago_date(d['createdate']) for d in current if d.get('createdate')]
    usable = bool(createdates) and min(createdates) < JO_CHANGE_ON
    out = []
    for original in current:
        if usable and original.get('createdate') and chicago_date(original['createdate']) > as_of:
            continue
        deal = dict(original)
        deal.update(
            forecast_category=None,
            segment=None,
            forecast_category_captured=False,
            segment_captured=False,
        )
        if (
            deal.get('dealstage') in {'Closed won', 'Closed lost'}
            and deal.get('closedate')
            and chicago_date(deal['closedate']) > as_of
        ):
            deal.update(dealstage='Negotiation', dealstage_id=negotiation_id)
        out.append(deal)
    return out

def quotas_as_of(current: list[dict], as_of: date) -> list[dict]:
    rows = []
    for original in current:
        row = dict(original)
        if row['rep_email'] == JO_EMAIL and row['quarter'] == 'FY27 Q4' and as_of < JO_CHANGE_ON:
            row.update(amount=200_000, source='demo')
        rows.append(row)
    return rows


PORTAL = 999000001
PIPELINE = "999000100"
AS_OF = datetime(2026, 11, 18, 12, tzinfo=TZ)
MEMBERS = tuple(
    f"{name}@fairharbor.example"
    for name in ("maya", "sam", "jo", "priya", "marcus", "elena")
)
FIXTURES = {
    "Northwind": (MEMBERS[0], date(2026, 10, 14), 84000),
    "Globex": (MEMBERS[1], date(2026, 11, 3), 52000),
    "Initech": (MEMBERS[0], date(2026, 11, 9), 61000),
}
OPEN_STAGES = ("Discovery", "Demo", "Proposal", "Negotiation")


class PreviewError(Exception):
    """Safe diagnostics: no credentials, raw responses, or source values."""


@dataclass
class Book:
    deals: list[dict]
    quotas: list[dict]
    reps: list[dict]
    stages: dict[str, str]


def serial(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    raise TypeError("Unsupported preview value")


def fixture_name(deal):
    return (deal.get("dealname") or "").split(" — ", 1)[0]


def validate(book):
    ids = [d["hubspot_id"] for d in book.deals]
    if not ids or len(ids) != len(set(ids)):
        raise PreviewError("Preview requires a nonempty book with unique deal IDs")
    if any(
        d.get("pipeline_id") != PIPELINE or not d.get("is_seed") for d in book.deals
    ):
        raise PreviewError(
            "Every preview deal must be tagged forkops_seed in the demo pipeline"
        )
    if any(d.get("owner_email") not in MEMBERS for d in book.deals):
        raise PreviewError("Every demo deal must match one of the six demo owners")
    if any(
        book.stages.get(d.get("dealstage_id")) != d.get("dealstage") for d in book.deals
    ):
        raise PreviewError("Every source deal must have a recognized demo stage")
    if any(
        not Decimal(d["amount"]).is_finite() or Decimal(d["amount"]) < 0
        for d in book.deals
    ):
        raise PreviewError("Preview requires finite nonnegative source amounts")
    labels = list(book.stages.values())
    if any(labels.count(s) != 1 for s in (*OPEN_STAGES, "Closed won", "Closed lost")):
        raise PreviewError("Demo pipeline stages are missing or ambiguous")
    owners = {r["email"]: r for r in book.reps if r.get("hubspot_owner_id")}
    if not set(MEMBERS) <= owners.keys():
        raise PreviewError("The six demo owners must exist before previewing")
    fixed = [d for d in book.deals if d.get("is_fixture")]
    if len(fixed) != 3 or {fixture_name(d) for d in fixed} != FIXTURES.keys():
        raise PreviewError("Expected exactly the three protected section-9 fixtures")
    for d in fixed:
        email, day, amount = FIXTURES[fixture_name(d)]
        if (
            d["owner_email"] != email
            or d["amount"] != amount
            or not d.get("closedate")
            or chicago_date(d["closedate"]) != day
            or d["dealstage"] != "Closed won"
        ):
            raise PreviewError(
                "A protected fixture differs from section 9; refusing to plan"
            )
    quotas = {}
    for row in book.quotas:
        key = (row["rep_email"], row["quarter"])
        if key in quotas:
            raise PreviewError("Duplicate quota rows are not supported")
        quotas[key] = Decimal(row["amount"])
    for email in MEMBERS:
        for quarter in ("FY27 Q3", "FY27 Q4"):
            amount = quotas.get((email, quarter))
            if (
                amount is None
                or not amount.is_finite()
                or amount <= 0
                or amount != int(amount)
            ):
                raise PreviewError(
                    "Each demo owner needs a positive whole-dollar quota in both quarters"
                )
    if (
        sum(quotas[e, "FY27 Q4"] for e in MEMBERS) != 1250000
        or [quotas[e, "FY27 Q4"] for e in MEMBERS[:3]] != [250000, 220000, 180000]
        or quotas[MEMBERS[2], "FY27 Q3"] != 190000
    ):
        raise PreviewError(
            "Current quota sheet differs from the section-9 fixture contract"
        )
    if any(email not in MEMBERS and email in owners for email, _ in quotas):
        raise PreviewError(
            "Unexpected matched quota owner outside the six-person demo team"
        )
    return quotas


def split_amount(total, count):
    """Exact whole-dollar allocation; never alter a computed metric after the fact."""
    if total != int(total) or total < count:
        raise PreviewError(
            "Insufficient positive whole-dollar amount for the proposed cohort"
        )
    base, remainder = divmod(int(total), count)
    return [Decimal(base + (i < remainder)) for i in range(count)]


def reshape(book):
    quotas = validate(book)
    result = deepcopy(book)
    stages = {label: id for id, label in book.stages.items()}
    for email in MEMBERS:
        candidates = sorted(
            (
                d
                for d in result.deals
                if d["owner_email"] == email and not d["is_fixture"]
            ),
            key=lambda d: d["hubspot_id"],
        )
        q3, q4 = quotas[email, "FY27 Q3"], quotas[email, "FY27 Q4"]
        fixtures = [
            d for d in result.deals if d["owner_email"] == email and d["is_fixture"]
        ]
        fixed3 = sum(
            d["amount"]
            for d in fixtures
            if chicago_date(d["closedate"]) < date(2026, 11, 1)
        )
        fixed4 = sum(
            d["amount"]
            for d in fixtures
            if chicago_date(d["closedate"]) >= date(2026, 11, 1)
        )
        early3 = Decimal(int(q3 / 10))
        remaining3 = q3 - early3
        won4 = max(Decimal(int(q4 / 5)), fixed4)
        # Leave room to illustrate future-quarter pipeline as well.
        required = 16 + (2 if won4 > fixed4 else 0)
        if len(candidates) <= required:
            raise PreviewError(
                "Each owner needs enough existing non-fixture seed deals for all cohorts"
            )
        cursor = 0

        def assign(count, total, stage, day, spacing=1, _candidates=candidates):
            nonlocal cursor
            for i, amount in enumerate(split_amount(total, count)):
                d = _candidates[cursor]
                label = OPEN_STAGES[i % len(OPEN_STAGES)] if stage == "open" else stage
                d.update(
                    amount=amount,
                    dealstage=label,
                    dealstage_id=stages[label],
                    closedate=datetime.combine(
                        day + timedelta(days=i * spacing), datetime.min.time(), TZ
                    )
                    + timedelta(hours=12),
                )
                cursor += 1

        assign(1, early3, "Closed won", date(2026, 8, 10))
        assign(3, remaining3 - fixed3, "Closed won", date(2026, 9, 10), 15)
        assign(6, 2 * remaining3, "Closed lost", date(2026, 9, 15), 7)
        if won4 > fixed4:
            assign(2, won4 - fixed4, "Closed won", date(2026, 11, 12), 3)
        assign(6, 3 * (q4 - won4), "open", date(2026, 11, 25), 12)
        for i, d in enumerate(candidates[cursor:]):
            label = OPEN_STAGES[i % len(OPEN_STAGES)]
            d.update(
                amount=Decimal(15000 + (i % 6) * 5000),
                dealstage=label,
                dealstage_id=stages[label],
                closedate=datetime(2027, 2 + i % 3, 10 + i % 15, 12, tzinfo=TZ),
            )
    return result


def modeled_metrics(book):
    negotiation = next(
        id for id, label in book.stages.items() if label == "Negotiation"
    )
    rows, _, _, _, _ = compute_coverage(
        now_deals=book.deals,
        stlq_deals=reconstruct_deals(book.deals, date(2026, 8, 18), negotiation),
        final_deals=reconstruct_deals(book.deals, date(2026, 10, 31), negotiation),
        now_quotas=book.quotas,
        stlq_quotas=book.quotas,
        reps={r["email"]: r for r in book.reps},
        quarter="FY27 Q4",
        prior_quarter="FY27 Q3",
    )
    return next(r for r in rows if r.rep == "team").model_dump()


def check_pacing(book):
    negotiation = next(
        id for id, label in book.stages.items() if label == "Negotiation"
    )
    out = {}
    for day, team_percent in ((date(2026, 11, 18), 17.4), (date(2026, 11, 17), 16.9)):
        stamp = datetime.combine(day, datetime.min.time(), TZ) + timedelta(hours=12)
        rows = compute_quarter(
            reconstruct_deals(book.deals, day, negotiation),
            quotas_as_of(book.quotas, day),
            book.reps,
            quarter="FY27 Q4",
            as_of=stamp,
            dataset="fixture",
        )
        amounts = {r["result_key"]: pct(r["attainment"]) for r in rows}
        if [amounts.get(e) for e in (*MEMBERS[:3], "team")] != [
            24.4,
            23.6,
            0.0,
            team_percent,
        ]:
            raise PreviewError("Proposed book would change section-9 fixture pacing")
        out[day.isoformat()] = {e: amounts[e] for e in (*MEMBERS[:3], "team")}
    return out


def properties(deal):
    return {
        "amount": str(deal["amount"]),
        "dealstage": deal["dealstage_id"],
        "closedate": deal["closedate"].astimezone(UTC).isoformat()
        if deal.get("closedate")
        else None,
    }


@dataclass
class Preview:
    proposed: Book
    report: dict
    changes: list[dict]


def source_content(book, *, written_ids=()):
    """Exclude retrieval times and lastmodified on our own written rows only."""
    return {
        "deals": [
            {
                k: v
                for k, v in d.items()
                if k != "synced_at"
                and not (k == "lastmodified" and d["hubspot_id"] in written_ids)
            }
            for d in sorted(book.deals, key=lambda d: d["hubspot_id"])
        ],
        "quotas": [
            {k: v for k, v in q.items() if k != "observed_at"}
            for q in sorted(book.quotas, key=lambda q: (q["rep_email"], q["quarter"]))
        ],
        "reps": sorted(book.reps, key=lambda r: r["email"]),
        "stages": book.stages,
    }


def source_fingerprint(book):
    return hashlib.sha256(
        json.dumps(source_content(book), sort_keys=True, default=serial).encode()
    ).hexdigest()


def preview(book, *, team_id, observed_at):
    proposed = reshape(book)
    current, after = modeled_metrics(book), modeled_metrics(proposed)
    ratios = (
        after["coverage"],
        after["stlq_coverage"],
        after["stlq_final_attainment"],
        after["stlq_conversion"],
    )
    if any(value is None for value in ratios) or not (
        abs(ratios[0] - 3) < 1e-9
        and 2 <= ratios[1] <= 4
        and 0.95 <= ratios[2] <= 1.05
        and 0.2 <= ratios[3] <= 0.4
    ):
        raise PreviewError(
            "Proposed book cannot meet the target bands with the existing history reconstruction"
        )
    before_by_id = {d["hubspot_id"]: d for d in book.deals}
    changes = []
    for d in sorted(proposed.deals, key=lambda d: d["hubspot_id"]):
        old = before_by_id[d["hubspot_id"]]
        if old == d:
            continue
        if old["is_fixture"]:
            raise PreviewError("Protected fixtures cannot change")
        changed = {key for key in old.keys() | d.keys() if old.get(key) != d.get(key)}
        if not changed <= {"amount", "closedate", "dealstage", "dealstage_id"}:
            raise PreviewError("Only amount, close date and stage can be proposed")
        changes.append(
            {"id": d["hubspot_id"], "before": properties(old), "after": properties(d)}
        )
    return Preview(
        proposed,
        {
            "mode": "preview_only",
            "applied": False,
            "source_writes": 0,
            "team_id": str(team_id),
            "portal_id": PORTAL,
            "pipeline_id": PIPELINE,
            "as_of": AS_OF.date().isoformat(),
            "observed_at": observed_at.isoformat(),
            "source_fingerprint": source_fingerprint(book),
            "source_deals": len(book.deals),
            "proposed_changes": len(changes),
            "protected_fixtures": 3,
            "current_book_with_modeled_history": current,
            "proposed_book_with_modeled_history": after,
            "fixture_attainment_pct": check_pacing(proposed),
            "history_note": "Prior snapshots are reconstructed in memory as seeded demo history, not historical CRM pulls.",
            "completion_note": "Not applied. Live reshape, history reseed and official post-apply numbers remain outstanding.",
        },
        changes,
    )


def build_reshape_book() -> Book:
    """Build deterministic pre-reshape book for ForkOps 07 §9 acceptance tests."""
    q3 = [230000, 200000, 190000, 210000, 180000, 170000]
    q4 = [250000, 220000, 180000, 230000, 190000, 180000]
    names = [
        "Maya Chen",
        "Sam Ortiz",
        "Jo Patel",
        "Priya Raman",
        "Marcus Bell",
        "Elena Rossi",
    ]
    reps = [
        {"email": e, "hubspot_owner_id": str(i), "name": names[i]}
        for i, e in enumerate(MEMBERS)
    ]
    quotas = [
        {"rep_email": email, "quarter": quarter, "amount": amount, "source": "demo"}
        for i, email in enumerate(MEMBERS)
        for quarter, amount in (("FY27 Q3", q3[i]), ("FY27 Q4", q4[i]))
    ]
    quotas.append({
        "rep_email": "unmatched@fairharbor.example",
        "quarter": "FY27 Q4",
        "amount": 100000,
        "source": "demo",
    })
    stages = {
        str(i): label
        for i, label in enumerate((*OPEN_STAGES, "Closed won", "Closed lost"))
    }
    deals: list[dict] = []
    for name, (email, day, amt) in FIXTURES.items():
        deals.append({
            "hubspot_id": name.lower(),
            "dealname": name + " — Platform",
            "amount": Decimal(amt),
            "owner_id": str(MEMBERS.index(email)),
            "owner_email": email,
            "closedate": datetime.combine(day, datetime.min.time(), TZ).replace(hour=12),
            "pipeline_id": PIPELINE,
            "dealstage": "Closed won",
            "dealstage_id": "4",
            "is_fixture": True,
            "is_seed": True,
            "createdate": AS_OF,
            "synced_at": AS_OF,
        })
    for i, email in enumerate(MEMBERS):
        for n in range(24):
            deals.append({
                "hubspot_id": f"synthetic-{i}-{n:02}",
                "dealname": f"Synthetic deal {i}/{n}",
                "amount": Decimal(90000),
                "owner_id": str(i),
                "owner_email": email,
                "closedate": datetime(2026, 12, 20, 12, tzinfo=TZ),
                "pipeline_id": PIPELINE,
                "dealstage": "Negotiation",
                "dealstage_id": "3",
                "is_fixture": False,
                "is_seed": True,
                "createdate": AS_OF,
                "synced_at": AS_OF,
            })
    return Book(deals, quotas, reps, stages)


def _write_demo_snapshot(
    conn: psycopg.Connection,
    team_id: UUID,
    *,
    taken_at: datetime,
    deals: list[dict],
) -> UUID:
    snap_date = chicago_date(taken_at)
    row = conn.execute(
        """
        INSERT INTO public.snapshots (
          team_id, taken_at, snapshot_date, is_demo, label, definition_version, fiscal_year_start_month
        ) VALUES (%s, %s, %s, true, 'demo history', 'revenue_pulse@v1', 2)
        RETURNING snapshot_id
        """,
        (team_id, taken_at, snap_date),
    ).fetchone()
    assert row is not None
    snapshot_id = row["snapshot_id"] if isinstance(row, dict) else row[0]

    for d in deals:
        conn.execute(
            """
            INSERT INTO public.snapshot_deals (
              team_id, snapshot_id, hubspot_id, dealname, amount, calibrated_amount,
              owner_email, closedate, createdate, pipeline_id, dealtype,
              dealstage, dealstage_id, forecast_category, segment,
              forecast_category_captured, segment_captured,
              primary_company_id, revenue_fields
            ) VALUES (
              %s, %s, %s, %s, %s, %s,
              %s, %s, %s, %s, %s,
              %s, %s, %s, %s,
              %s, %s,
              %s, '{}'::jsonb
            )
            """,
            (
                team_id,
                snapshot_id,
                d["hubspot_id"],
                d.get("dealname"),
                d.get("amount"),
                d.get("amount"),
                (d.get("owner_email") or "").lower() or None,
                d.get("closedate"),
                d.get("createdate"),
                d.get("pipeline_id"),
                d.get("dealtype"),
                d.get("dealstage"),
                d.get("dealstage_id"),
                d.get("forecast_category"),
                d.get("segment"),
                bool(d.get("forecast_category_captured", False)),
                bool(d.get("segment_captured", False)),
                d.get("primary_company_id"),
            ),
        )

    capture_snapshot_goals(conn, team_id, snapshot_id)
    return snapshot_id


def seed_section9_workspace(
    conn: psycopg.Connection,
    team_id: UUID,
    *,
    book: Book | None = None,
    observed_at: datetime = AS_OF,
) -> dict:
    """Seed a disposable Postgres 16+ workspace with the exact ForkOps 07 §9 post-reshape dataset.

    Uses ONLY canonical Core v1 tables (unified goal_versions + snapshot_goal_rows + snapshot_deals v2).
    """
    source_book = book or build_reshape_book()
    plan = preview(source_book, team_id=team_id, observed_at=observed_at)

    store = Store(conn, team_id)
    store.ensure_workspace(name="FairHarbor §9 Fixture", timezone="America/Chicago")
    conn.execute(
        """
        INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month, default_pipeline_id)
        VALUES (%s, 2, %s)
        ON CONFLICT (team_id) DO UPDATE SET
          fiscal_year_start_month = EXCLUDED.fiscal_year_start_month,
          default_pipeline_id = EXCLUDED.default_pipeline_id
        """,
        (team_id, PIPELINE),
    )
    store.upsert_many(
        "reps",
        ("email",),
        [
            {
                "email": rep["email"].strip().lower(),
                "hubspot_owner_id": rep.get("hubspot_owner_id"),
                "name": rep.get("name"),
            }
            for rep in plan.proposed.reps
        ],
    )
    store.upsert_many(
        "pipeline_stages",
        ("pipeline_id", "stage_id"),
        [
            {
                "pipeline_id": PIPELINE,
                "pipeline_label": "ForkOps Demo",
                "stage_id": sid,
                "stage_label": label,
                "display_order": int(sid),
                "stage_class": (
                    "closed_won"
                    if label == "Closed won"
                    else ("closed_lost" if label == "Closed lost" else "open")
                ),
                "is_default_pipeline": True,
            }
            for sid, label in plan.proposed.stages.items()
        ],
    )
    store.upsert_many(
        "deals",
        ("hubspot_id",),
        [
            {
                "hubspot_id": d["hubspot_id"],
                "dealname": d.get("dealname"),
                "amount": d.get("amount"),
                "owner_id": d.get("owner_id"),
                "owner_email": (d.get("owner_email") or "").lower() or None,
                "closedate": d.get("closedate"),
                "createdate": d.get("createdate"),
                "pipeline_id": d.get("pipeline_id"),
                "dealstage": d.get("dealstage"),
                "dealstage_id": d.get("dealstage_id"),
                "is_fixture": bool(d.get("is_fixture", False)),
                "is_seed": bool(d.get("is_seed", False)),
                "synced_at": observed_at,
            }
            for d in plan.proposed.deals
        ],
    )

    store.set_state("hubspot.portal_id", str(PORTAL), observed_at)
    store.set_state("hubspot.pipeline_id", PIPELINE, observed_at)
    store.set_state("hubspot.last_poll_at", observed_at.isoformat(), observed_at)
    store.set_state("goals.last_updated_at", observed_at.isoformat(), observed_at)

    # Goal Version 1 (prior to 2026-11-18: Jo FY27 Q4 = $200,000) -> freeze into pre-Nov-18 demo snapshots
    v1_rows = [
        GoalRow(
            period=q["quarter"],
            metric="closed_won",
            dimension_type="rep",
            dimension_value=q["rep_email"],
            amount=Decimal(str(q["amount"])),
            source="demo",
        )
        for q in quotas_as_of(plan.proposed.quotas, date(2026, 11, 17))
    ]
    record_goal_version(
        conn,
        team_id,
        v1_rows,
        source="demo",
        actor_email="fixture@forkops.local",
        note="ForkOps 07 §9 pre-edit demo goals (Jo $200k)",
        confirmed_at=datetime(2026, 8, 4, 6, tzinfo=TZ),
    )

    demo_ids: list[UUID] = []
    for day in SNAPSHOT_DATES:
        if day >= JO_CHANGE_ON:
            continue
        taken = demo_timestamp(day, observed_at, None)
        if taken is None:
            continue
        snap_deals = reconstruct_deals(plan.proposed.deals, day, negotiation_id="3")
        demo_ids.append(_write_demo_snapshot(conn, team_id, taken_at=taken, deals=snap_deals))

    # Goal Version 2 (2026-11-18: Jo FY27 Q4 revised $200,000 -> $180,000) -> live + Nov-18 demo snapshots
    v2_rows = [
        GoalRow(
            period=q["quarter"],
            metric="closed_won",
            dimension_type="rep",
            dimension_value=q["rep_email"],
            amount=Decimal(str(q["amount"])),
            source="demo",
        )
        for q in plan.proposed.quotas
    ]
    record_goal_version(
        conn,
        team_id,
        v2_rows,
        source="demo",
        actor_email="fixture@forkops.local",
        note="ForkOps 07 §9 post-reshape demo goals (Jo $180k)",
        confirmed_at=observed_at,
    )

    live_snap_id = take_live_snapshot(
        store,
        now=lambda: observed_at,
        label="live",
        definition_version="revenue_pulse@v1",
    )

    for day in SNAPSHOT_DATES:
        if day < JO_CHANGE_ON:
            continue
        first_live = observed_at if day == chicago_date(observed_at) else None
        taken = demo_timestamp(day, observed_at, first_live)
        if taken is None:
            continue
        snap_deals = reconstruct_deals(plan.proposed.deals, day, negotiation_id="3")
        demo_ids.append(_write_demo_snapshot(conn, team_id, taken_at=taken, deals=snap_deals))

    return {
        "team_id": team_id,
        "live_snapshot_id": live_snap_id,
        "demo_snapshot_ids": demo_ids,
        "plan": plan,
    }
