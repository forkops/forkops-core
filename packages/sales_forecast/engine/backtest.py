"""Honest leak-free bitemporal multi-quarter backtesting for sales_forecast@v1 (FR-PKG-503..506)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from forkops_core.db.sql_query import execute_query
from forkops_core.packages.engine_helpers import (
    filter_deal_for_engine,
    is_real_pg_connection,
    load_snapshots_and_deals,
    stage_class,
    to_date,
    to_float,
)
from forkops_core.time import (
    DEFAULT_FY_START_MONTH,
    period_bounds,
    period_label_for_unit,
    period_unit_for_label,
    prior_periods,
)

from .models import (
    compute_discrete_landing_distribution,
    estimate_create_and_close,
    extract_deal_history_signals,
    fit_stage_slip_calibrator,
)
from .steps import (
    STATISTICAL_STEPS,
    BoundSlot,
    ForecastCustomizations,
    RuleFieldClassification,
    SlotBacktestAudit,
    apply_amount_step,
    apply_create_and_close_step,
    apply_scope_step,
    apply_win_probability_step,
    audit_sql_slots_for_backtest,
    classify_rule_fields_for_backtest,
)

# Static creation-immutable & firmographic fields that can be safely joined onto point-in-time rows
# without introducing look-ahead leakage of mutable deal outcomes (dealstage, amount, closedate).
_SAFE_STATIC_JOIN_KEYS: tuple[str, ...] = (
    "createdate",
    "lead_source",
    "hs_analytics_source",
    "original_source",
    "primary_company_id",
    "company_name",
    "company_industry",
    "company_size",
    "company_city",
    "company_state",
    "company_country",
    "company_postal_code",
    "company_state_code",
    "company_country_code",
)


def _reconstruct_deals_from_history(
    deals: Sequence[Mapping[str, Any]],
    history_rows: Sequence[Mapping[str, Any]],
    *,
    stage_map: Mapping[str, str],
    checkpoint_date: date,
) -> list[dict[str, Any]]:
    """Reconstruct point-in-time deal states strictly from revisions <= checkpoint_date."""
    latest: dict[tuple[str, str], tuple[date, Any]] = {}
    for row in history_rows:
        hid = str(row.get("hubspot_id") or "")
        prop = str(row.get("property_name") or "").strip().lower()
        obs = to_date(row.get("observed_at"))
        if not hid or obs is None or obs > checkpoint_date:
            continue
        key = (hid, prop)
        if key not in latest or obs >= latest[key][0]:
            latest[key] = (obs, row.get("value"))

    reconstructed: list[dict[str, Any]] = []
    for d in deals:
        hid = str(d.get("hubspot_id") or "")
        created = to_date(d.get("createdate"))
        if created is None or created > checkpoint_date:
            continue
        if not any((hid, p) in latest for p in ("dealstage", "closedate", "amount")):
            continue
        st_raw = latest.get((hid, "dealstage"))
        cd_raw = latest.get((hid, "closedate"))
        amt_raw = latest.get((hid, "amount"))
        stage_val = stage_map.get(str(st_raw[1]).strip(), str(st_raw[1]).strip()) if st_raw else str(d.get("dealstage") or "Open")
        cdate_val = to_date(cd_raw[1]) if cd_raw else to_date(d.get("closedate"))
        amt_val = to_float(amt_raw[1]) if amt_raw else (to_float(d.get("amount")) or 0.0)
        reconstructed.append({
            **d,
            "dealstage": stage_val,
            "closedate": cdate_val.isoformat() if cdate_val else None,
            "amount": amt_val if amt_val is not None else 0.0,
        })
    return reconstructed


def _select_snapshot_for_checkpoint(
    snapshots: Sequence[Mapping[str, Any]],
    *,
    pq_start: date,
    checkpoint_date: date,
) -> Mapping[str, Any] | None:
    """Pick the closest snapshot on or before checkpoint_date within [pq_start, checkpoint_date]."""
    candidates: list[tuple[date, int, Mapping[str, Any]]] = []
    for snap in snapshots:
        snap_date = to_date(snap.get("taken_at"))
        if snap_date is None or snap_date < pq_start or snap_date > checkpoint_date:
            continue
        # Prefer live over demo on the same day
        live_pref = 0 if snap.get("is_demo") else 1
        candidates.append((snap_date, live_pref, snap))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[-1][2]


def _enrich_pit_deals_with_static_attributes(
    pit_deals: Sequence[Mapping[str, Any]],
    all_deals_by_id: Mapping[str, Mapping[str, Any]],
    *,
    include_custom_fields: bool = False,
) -> list[dict[str, Any]]:
    """Join creation-immutable & firmographic attributes onto point-in-time rows without leaking mutable state."""
    enriched: list[dict[str, Any]] = []
    for d in pit_deals:
        row = dict(d)
        hid = str(row.get("hubspot_id") or "").strip()
        src = all_deals_by_id.get(hid)
        if src is not None:
            for k in _SAFE_STATIC_JOIN_KEYS:
                if row.get(k) in (None, "") and src.get(k) not in (None, ""):
                    row[k] = src[k]
            if include_custom_fields:
                src_cf = src.get("custom_fields")
                if isinstance(src_cf, Mapping) and src_cf:
                    cur_cf = dict(row["custom_fields"]) if isinstance(row.get("custom_fields"), Mapping) else {}
                    for ck, cv in src_cf.items():
                        cur_cf.setdefault(ck, cv)
                    row["custom_fields"] = cur_cf
        enriched.append(row)
    return enriched


def _execute_pit_slot_at_checkpoint(
    reader,
    *,
    slot: BoundSlot,
    cp_date: date,
    row_scope: Mapping[str, str] | None,
    slot_executor: Callable[[BoundSlot, date], Sequence[Mapping[str, Any]]] | None = None,
) -> tuple[Mapping[str, Any], ...]:
    """Execute a point-in-time SQL slot (`v_deals_as_of` / `v_deal_timeline`) at `cp_date`."""
    if slot_executor is not None:
        return tuple(dict(r) for r in (slot_executor(slot, cp_date) or ()) if isinstance(r, Mapping))

    conn = getattr(reader, "conn", None)
    if slot.sql and is_real_pg_connection(conn):
        try:
            # Prefer M2 sql-migrations `as_of_date=` kwarg on execute_query when available
            res = execute_query(
                reader,
                name=slot.query_ref or slot.slot_name,
                sql_text=slot.sql,
                row_scope=row_scope,
                as_of_date=cp_date,
            )
            if res.error is None:
                return tuple(dict(r) for r in res.rows)
        except TypeError:
            # Fallback before `0009` branch merges `as_of_date=` into execute_query
            try:
                with conn.transaction():
                    conn.execute(
                        "SELECT set_config('forkops.as_of_date', %s, true)",
                        (cp_date.isoformat(),),
                    )
                    res = execute_query(
                        reader,
                        name=slot.query_ref or slot.slot_name,
                        sql_text=slot.sql,
                        row_scope=row_scope,
                    )
                if res.error is None:
                    return tuple(dict(r) for r in res.rows)
            except Exception:
                pass
        except Exception:
            pass

    return slot.rows


def _load_pit_deals_via_v_deals_as_of(
    reader,
    *,
    cp_date: date,
    row_scope: Mapping[str, str] | None,
) -> list[dict[str, Any]]:
    """Query `forkops_query.v_deals_as_of` directly when available on Postgres 16+ (0009 migration)."""
    conn = getattr(reader, "conn", None)
    if not is_real_pg_connection(conn):
        return []
    sql_text = (
        "SELECT hubspot_id, dealname, pipeline_id, dealstage_id, dealstage, "
        "effective_amount AS amount, closedate, createdate, owner_id, owner_email, "
        "owner_name, dealtype, forecast_category, segment, original_source, "
        "primary_company_id, company_name, company_industry, company_size, "
        "company_state_code, company_country_code, revenue_fields "
        "FROM forkops_query.v_deals_as_of"
    )
    try:
        res = execute_query(
            reader,
            name="backtest_v_deals_as_of",
            sql_text=sql_text,
            row_scope=row_scope,
            as_of_date=cp_date,
        )
        if res.error is None and res.rows:
            return [dict(r) for r in res.rows]
    except Exception:
        return []
    return []


def build_backtest_status(backtest_res: Mapping[str, Any]) -> dict[str, Any]:
    """Build the canonical `diagnostics.backtest_status` object (locked M2 contract for @ui-m2)."""
    return {
        "status": str(backtest_res.get("status") or "cannot_compute"),
        "basis": backtest_res.get("basis"),
        "period_unit": str(backtest_res.get("period_unit") or "quarter"),
        "quarters_evaluated": int(backtest_res.get("quarters_evaluated") or 0),
        "periods_evaluated": int(backtest_res.get("quarters_evaluated") or 0),
        "mape_pct": backtest_res.get("mape_pct"),
        "signed_bias_pct": backtest_res.get("signed_bias_pct"),
        "hit_rate_pct": backtest_res.get("hit_rate_pct"),
        "uses_static_deal_attributes": bool(backtest_res.get("uses_static_deal_attributes", False)),
        "static_fields": list(backtest_res.get("static_fields") or ()),
        "approximate_field_not_snapshotted": bool(backtest_res.get("approximate_field_not_snapshotted", False)),
        "un_snapshotted_fields": list(backtest_res.get("un_snapshotted_fields") or ()),
        "live_sql_slots": list(backtest_res.get("live_sql_slots") or ()),
        "point_in_time_sql_slots": list(backtest_res.get("point_in_time_sql_slots") or ()),
        "explanation": backtest_res.get("explanation"),
        "suggested_prompt": backtest_res.get("suggested_prompt"),
    }


def compute_model_backtest(
    reader,
    *,
    all_deals: Sequence[Mapping[str, Any]],
    history_rows: Sequence[Mapping[str, Any]],
    stage_map: Mapping[str, str],
    current_fq: str,
    as_of_date: date,
    fy_start_month: int = DEFAULT_FY_START_MONTH,
    selected_pipeline: str | None = None,
    config: Mapping[str, Any],
    row_scope: Mapping[str, str] | None = None,
    allowed_deal_ids: frozenset[str] | None = None,
    backtest_quarters: int = 4,
    lookback_days: int = 365,
    stage_prior_strength: float = 5.0,
    slip_prior_strength: float = 5.0,
    min_stage_sample: int = 3,
    past_due_factor: float = 0.70,
    stagnation_multiplier: float = 2.0,
    stagnation_penalty: float = 0.80,
    include_create_and_close: bool = False,
    customizations: ForecastCustomizations | None = None,
    companies_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    slot_executor: Callable[[BoundSlot, date], Sequence[Mapping[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Evaluate prior completed periods (quarters or months) at equivalent day-of-period checkpoints without look-ahead leakage."""
    unit = period_unit_for_label(current_fq)
    unit_noun = "month" if unit == "month" else "quarter"
    field_cls: RuleFieldClassification = (
        classify_rule_fields_for_backtest(customizations.rules)
        if customizations is not None
        else RuleFieldClassification((), (), ())
    )
    slot_audit: SlotBacktestAudit = (
        audit_sql_slots_for_backtest(customizations)
        if customizations is not None
        else SlotBacktestAudit((), (), False, None, None)
    )

    common_meta: dict[str, Any] = {
        "period_unit": unit,
        "uses_static_deal_attributes": field_cls.uses_static_deal_attributes,
        "static_fields": list(field_cls.static_fields),
        "approximate_field_not_snapshotted": field_cls.approximate_field_not_snapshotted,
        "un_snapshotted_fields": list(field_cls.un_snapshotted_fields),
        "live_sql_slots": list(slot_audit.live_sql_slots),
        "point_in_time_sql_slots": list(slot_audit.point_in_time_sql_slots),
    }

    if backtest_quarters <= 0:
        return {
            "status": "disabled",
            "basis": None,
            "rows": [],
            "mape_pct": None,
            "signed_bias_pct": None,
            "hit_rate_pct": None,
            "quarters_evaluated": 0,
            "explanation": None,
            "suggested_prompt": None,
            **common_meta,
        }

    # FR-PKG-506 / AC-PKG-4: SQL Slot AST gate fails closed when any statistical slot queries live `v_deals`!
    if slot_audit.blocked:
        return {
            "status": "backtest_unavailable_live_sql_slot",
            "basis": "live_sql_slot_blocked",
            "rows": [],
            "mape_pct": None,
            "signed_bias_pct": None,
            "hit_rate_pct": None,
            "quarters_evaluated": 0,
            "explanation": slot_audit.explanation,
            "suggested_prompt": slot_audit.suggested_prompt,
            **common_meta,
        }

    q_start, _ = period_bounds(current_fq, fy_start_month=fy_start_month)
    day_of_quarter = max(1, (as_of_date - q_start).days + 1)
    prior_qs = prior_periods(current_fq, backtest_quarters, fy_start_month=fy_start_month)
    if not prior_qs:
        return {
            "status": "cannot_compute",
            "basis": None,
            "rows": [],
            "mape_pct": None,
            "signed_bias_pct": None,
            "hit_rate_pct": None,
            "quarters_evaluated": 0,
            "explanation": None,
            "suggested_prompt": None,
            **common_meta,
        }

    has_stat_cust = bool(customizations is not None and customizations.has_statistical_customizations)
    all_deals_by_id = {
        str(d.get("hubspot_id") or "").strip(): d
        for d in all_deals
        if str(d.get("hubspot_id") or "").strip()
    }

    # Actual final bookings per completed period (quarter or month) from current scoped deals
    actual_by_q: dict[str, float] = defaultdict(float)
    for d in all_deals:
        if stage_class(d.get("dealstage")) != "closed_won":
            continue
        cdate = to_date(d.get("closedate"))
        if cdate is None:
            continue
        actual_by_q[period_label_for_unit(cdate, unit=unit, fy_start_month=fy_start_month)] += to_float(d.get("amount")) or 0.0

    snapshots, stub_snapshot_deals = load_snapshots_and_deals(reader)

    rows: list[dict[str, Any]] = []
    abs_errors: list[float] = []
    signed_errors: list[float] = []
    hits = 0
    bases_used: list[str] = []

    for pq_label, pq_start, pq_end in prior_qs:
        cp_date = min(pq_start + timedelta(days=day_of_quarter - 1), pq_end)
        basis = ""
        pit_deals: list[dict[str, Any]] = []

        snap = _select_snapshot_for_checkpoint(snapshots, pq_start=pq_start, checkpoint_date=cp_date)
        raw_sid = (snap.get("snapshot_id") if snap.get("snapshot_id") is not None else snap.get("id")) if snap is not None else None
        if snap is not None and raw_sid is not None:
            sid_key = str(raw_sid)
            raw_sdeals = stub_snapshot_deals.get(sid_key)
            if raw_sdeals is None and isinstance(raw_sid, int):
                raw_sdeals = stub_snapshot_deals.get(raw_sid)
            if raw_sdeals is None:
                try:
                    raw_sdeals = list(reader.rows("snapshot_deals", snapshot_id=raw_sid))
                except Exception:
                    raw_sdeals = []
            pit_deals = [
                dict(d)
                for d in raw_sdeals
                if filter_deal_for_engine(
                    d,
                    selected_pipeline=selected_pipeline,
                    config=config,
                    row_scope=row_scope,
                    allowed_deal_ids=allowed_deal_ids,
                )
            ]
            basis = "snapshot"
        elif hasattr(reader, "has_deal_versions") and reader.has_deal_versions():
            cp_cutoff = datetime.combine(cp_date, time.max, tzinfo=UTC)
            raw_vdeals = reader.deal_versions_as_of(cp_cutoff, include_deleted=False)
            pit_deals = [
                {
                    **dict(d),
                    "amount": (
                        d["calibrated_amount"]
                        if d.get("calibrated_amount") is not None
                        else d.get("amount")
                    ),
                }
                for d in raw_vdeals
                if filter_deal_for_engine(
                    d,
                    selected_pipeline=selected_pipeline,
                    config=config,
                    row_scope=row_scope,
                    allowed_deal_ids=allowed_deal_ids,
                )
            ]
            basis = "deal_timeline"
        if not pit_deals:
            v_as_of_rows = _load_pit_deals_via_v_deals_as_of(reader, cp_date=cp_date, row_scope=row_scope)
            if v_as_of_rows:
                pit_deals = [
                    dict(d)
                    for d in v_as_of_rows
                    if filter_deal_for_engine(
                        d,
                        selected_pipeline=selected_pipeline,
                        config=config,
                        row_scope=row_scope,
                        allowed_deal_ids=allowed_deal_ids,
                    )
                ]
                basis = "v_deals_as_of"
        if not pit_deals and history_rows:
            pit_deals = _reconstruct_deals_from_history(
                all_deals,
                history_rows,
                stage_map=stage_map,
                checkpoint_date=cp_date,
            )
            basis = "reconstructed_history"

        if not pit_deals:
            continue

        # Training set strictly closed BEFORE cp_date within lookback window (zero look-ahead leakage!)
        train_closed = [
            d
            for d in all_deals
            if stage_class(d.get("dealstage")) in ("closed_won", "closed_lost")
            and (cdate := to_date(d.get("closedate"))) is not None
            and cdate < cp_date
            and (cp_date - cdate).days <= lookback_days
        ]
        if len(train_closed) < 5:
            continue

        pit_signals = extract_deal_history_signals(
            list(all_deals),
            history_rows,
            stage_map=stage_map,
            as_of_date=cp_date,
            fy_start_month=fy_start_month,
            period_unit=unit,
        )
        cal = fit_stage_slip_calibrator(
            train_closed,
            pit_signals,
            stage_prior_strength=stage_prior_strength,
            slip_prior_strength=slip_prior_strength,
            min_stage_sample=min_stage_sample,
        )

        # Safely attach creation-immutable / firmographic attributes (and approximate custom fields if needed)
        eval_deals = _enrich_pit_deals_with_static_attributes(
            pit_deals,
            all_deals_by_id,
            include_custom_fields=bool(field_cls.uses_static_deal_attributes or field_cls.approximate_field_not_snapshotted),
        )

        cp_cust: ForecastCustomizations | None = None
        if has_stat_cust and customizations is not None:
            cp_slots: dict[str, BoundSlot] = {}
            for sname, slot in customizations.slots.items():
                if sname not in STATISTICAL_STEPS:
                    continue
                pit_rows = _execute_pit_slot_at_checkpoint(
                    reader,
                    slot=slot,
                    cp_date=cp_date,
                    row_scope=row_scope,
                    slot_executor=slot_executor,
                )
                cp_slots[sname] = BoundSlot(
                    slot_name=slot.slot_name,
                    step=slot.step,
                    query_ref=slot.query_ref,
                    sql=slot.sql,
                    rows=pit_rows,
                    summary=slot.summary,
                    supports_point_in_time=slot.supports_point_in_time,
                    views_referenced=slot.views_referenced,
                    is_legacy=slot.is_legacy,
                    allowed_ids_override=None if (slot.sql or slot_executor is not None) else slot.allowed_ids_override,
                )
                if slot.sql or slot_executor is not None:
                    basis = "v_deals_as_of" if "v_deals_as_of" in (slot.views_referenced or ()) or (slot.sql and "v_deals_as_of" in slot.sql.lower()) else basis
            cp_cust = ForecastCustomizations(
                rules=customizations.rules,
                slots=cp_slots,
                overrides_rulebook=customizations.overrides_rulebook,
                is_owner=customizations.is_owner,
            )

            # Step 1 (`scope`) at checkpoint cp_date
            scope_res = apply_scope_step(
                raw_tenant_deals=eval_deals,
                baseline_deals=eval_deals,
                customizations=cp_cust,
                companies_by_id=companies_by_id,
                row_scope=row_scope,
                selected_pipeline=selected_pipeline,
                history_signals=pit_signals,
                as_of_date=cp_date,
            )
            eval_deals = scope_res.scoped_deals

            # Step 2 (`amount`) at checkpoint cp_date
            amt_res = apply_amount_step(
                eval_deals,
                customizations=cp_cust,
                companies_by_id=companies_by_id,
                history_signals=pit_signals,
                as_of_date=cp_date,
                q_end=pq_end,
                current_quarter_only=True,
            )
            eval_deals = amt_res.deals

        eval_deals_by_id = {
            str(d.get("hubspot_id") or "").strip(): d
            for d in eval_deals
            if str(d.get("hubspot_id") or "").strip()
        }

        qtd_won_pit = 0.0
        scored_open_pit: list[dict[str, Any]] = []
        for d in eval_deals:
            sc = stage_class(d.get("dealstage"))
            cdate = to_date(d.get("closedate"))
            amt = to_float(d.get("amount")) or 0.0
            if sc == "closed_won":
                if cdate is not None and pq_start <= cdate <= pq_end:
                    qtd_won_pit += amt
            elif sc == "open":
                if cdate is not None and cdate > pq_end:
                    continue
                hid = str(d.get("hubspot_id") or "")
                scount = pit_signals.slip_counts.get(hid, 0)
                dwell = pit_signals.days_in_stage.get(hid)
                st_key = str(d.get("dealstage") or "Open").strip().lower()
                st_med = pit_signals.stage_won_dwell_medians.get(st_key)
                past_due = cdate is not None and cdate < cp_date
                prob, _, is_stalled = cal.estimate_deal_probability(
                    d,
                    slip_count=scount,
                    days_in_stage=dwell,
                    stage_won_median=st_med,
                    past_due=past_due,
                    win_rate_mult=1.0,
                    slip_discount_pct=0.0,
                    past_due_factor=past_due_factor,
                    stagnation_multiplier=stagnation_multiplier,
                    stagnation_penalty=stagnation_penalty,
                )
                scored_open_pit.append({
                    "hubspot_id": hid,
                    "amount": amt,
                    "prob": prob,
                    "slip_count": scount,
                    "days_in_stage": dwell,
                    "past_due": past_due,
                    "is_stalled": is_stalled,
                })

        # Step 5 (`win_probability`) at checkpoint cp_date
        if cp_cust is not None and (cp_cust.slot_for_step("win_probability") is not None or cp_cust.rules_for_step("win_probability")):
            wp_res = apply_win_probability_step(
                scored_open_pit,
                deals_by_id=eval_deals_by_id,
                customizations=cp_cust,
                companies_by_id=companies_by_id,
            )
            for item in scored_open_pit:
                hid = item["hubspot_id"]
                if hid in wp_res.probs_by_id:
                    item["prob"] = float(wp_res.probs_by_id[hid])

        weighted_open_pit = sum(item["amount"] * item["prob"] for item in scored_open_pit)
        open_terms_pit = [(item["amount"], item["prob"]) for item in scored_open_pit]

        # Step 6 (`create_and_close`) at checkpoint cp_date when explicitly enabled or customized
        cc_est_pit = 0.0
        has_cc_cust = bool(
            cp_cust is not None
            and (cp_cust.slot_for_step("create_and_close") is not None or cp_cust.rules_for_step("create_and_close"))
        )
        if include_create_and_close or has_cc_cust:
            base_cc_pit, base_cc_note = estimate_create_and_close(
                train_closed,
                current_fq=pq_label,
                as_of_date=cp_date,
                fy_start_month=fy_start_month,
                p25_won_cycle_days=pit_signals.overall_won_cycle_p25,
                include_create_and_close=True,
                win_rate_mult=1.0,
                slip_discount_pct=0.0,
            )
            if cp_cust is not None and has_cc_cust:
                total_days_pq = max(1, (pq_end - pq_start).days + 1)
                cc_step = apply_create_and_close_step(
                    base_cc_pit,
                    base_note=base_cc_note,
                    period_key=pq_label,
                    context={
                        "day_of_quarter": (cp_date - pq_start).days + 1,
                        "remaining_days": max(0, (pq_end - cp_date).days),
                        "total_days_in_quarter": total_days_pq,
                        "closed_won_qtd": qtd_won_pit,
                        "open_pipeline": sum(item["amount"] for item in scored_open_pit),
                        "open_deal_count": len(scored_open_pit),
                        "pipeline_id": selected_pipeline,
                    },
                    customizations=cp_cust,
                )
                cc_est_pit = float(cc_step.final_cc_est)
            else:
                cc_est_pit = base_cc_pit

        pit_dist = compute_discrete_landing_distribution(qtd_won_pit, open_terms_pit, cc_est=cc_est_pit)
        p50 = round(qtd_won_pit + weighted_open_pit + cc_est_pit, 2)
        p10 = round(pit_dist["p10"] + cc_est_pit, 2)
        p90 = round(pit_dist["p90"] + cc_est_pit, 2)
        actual = round(actual_by_q.get(pq_label, 0.0), 2)

        error_pct: float | None = None
        if actual > 0:
            error_pct = round(((p50 - actual) / actual) * 100.0, 1)
            signed_errors.append(error_pct)
            abs_errors.append(abs(error_pct))
        in_band = p10 <= actual <= p90
        if in_band:
            hits += 1

        bases_used.append(basis)
        rows.append({
            "quarter": pq_label,
            "checkpoint_day": (cp_date - pq_start).days + 1,
            "actual_bookings": actual,
            "predicted_p50": p50,
            "predicted_p10": p10,
            "predicted_p90": p90,
            "error_pct": error_pct,
            "in_band": "yes" if in_band else "no",
            "basis": basis,
        })

    if not rows:
        return {
            "status": "cannot_compute",
            "basis": None,
            "rows": [],
            "mape_pct": None,
            "signed_bias_pct": None,
            "hit_rate_pct": None,
            "quarters_evaluated": 0,
            "explanation": None,
            "suggested_prompt": None,
            **common_meta,
        }

    mape = round(sum(abs_errors) / len(abs_errors), 1) if abs_errors else None
    bias = round(sum(signed_errors) / len(signed_errors), 1) if signed_errors else None
    hit_rate = round((hits / len(rows)) * 100.0, 1)
    primary_basis = bases_used[0] if bases_used else None

    explanation: str | None = None
    if field_cls.approximate_field_not_snapshotted:
        explanation = (
            f"Approximate backtest: custom rule field(s) ({', '.join(field_cls.un_snapshotted_fields)}) "
            "are mutable properties not historically snapshotted; latest values were used as an approximation."
        )
    elif field_cls.uses_static_deal_attributes:
        explanation = (
            f"Evaluated across {len(rows)} prior {unit_noun}(s) using point-in-time deal history joined with "
            f"creation-immutable/firmographic attribute(s) ({', '.join(field_cls.static_fields)})."
        )
    elif slot_audit.point_in_time_sql_slots:
        explanation = (
            f"Evaluated across {len(rows)} prior {unit_noun}(s) with point-in-time SQL slot(s) "
            f"({', '.join(slot_audit.point_in_time_sql_slots)}) via forkops.as_of_date."
        )

    return {
        "status": "ok",
        "basis": primary_basis,
        "rows": rows,
        "mape_pct": mape,
        "signed_bias_pct": bias,
        "hit_rate_pct": hit_rate,
        "quarters_evaluated": len(rows),
        "explanation": explanation,
        "suggested_prompt": None,
        **common_meta,
    }
