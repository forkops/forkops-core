"""Point-in-time deal history indexing and reconstruction for forecast_call@v1."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from forkops_core.packages.engine_helpers import stage_class, to_date

ZERO = Decimal("0")


def _dec(val: Any) -> Decimal:
    if val is None or isinstance(val, bool):
        return ZERO
    if isinstance(val, Decimal):
        return val if val.is_finite() else ZERO
    try:
        d = Decimal(str(val).strip())
        return d if d.is_finite() else ZERO
    except (InvalidOperation, ValueError, TypeError):
        return ZERO


def _index_history_by_deal(
    history_rows: Sequence[Mapping[str, Any]],
    stage_map: Mapping[str, str],
) -> dict[str, dict[str, list[tuple[date, str]]]]:
    indexed: dict[str, dict[str, list[tuple[date, str]]]] = defaultdict(lambda: defaultdict(list))
    for row in history_rows:
        hid = str(row.get("hubspot_id") or "").strip()
        if not hid:
            continue
        obs = to_date(row.get("observed_at"))
        if obs is None:
            continue
        prop = str(row.get("property_name") or "").strip().lower()
        raw_val = str(row.get("value") or "").strip()
        if not raw_val:
            continue
        if prop == "dealstage":
            raw_val = stage_map.get(raw_val, raw_val)
        if prop in {"dealstage", "closedate", "amount"}:
            indexed[hid][prop].append((obs, raw_val))
    for props in indexed.values():
        for rev_list in props.values():
            rev_list.sort(key=lambda x: x[0])
    return indexed


def _value_as_of(revs: Sequence[tuple[date, str]], anchor: date) -> str | None:
    chosen: str | None = None
    for obs, val in revs:
        if obs <= anchor:
            chosen = val
        else:
            break
    return chosen


def _deal_state_as_of(
    deal: Mapping[str, Any],
    deal_hist: Mapping[str, list[tuple[date, str]]],
    anchor: date,
) -> tuple[bool, str, date | None, Decimal]:
    """Return (exists, stage_class_str, close_date, amount) as of `anchor` without look-ahead."""
    created = to_date(deal.get("createdate"))
    if created is not None and created > anchor:
        return False, "uncreated", None, ZERO

    cur_stage = str(deal.get("dealstage") or "Open")
    cur_sc = stage_class(cur_stage)
    cur_cd = to_date(deal.get("closedate"))
    cur_amt = _dec(deal.get("amount"))

    st_val = _value_as_of(deal_hist.get("dealstage", ()), anchor)
    if st_val is not None:
        sc = stage_class(st_val)
    else:
        if cur_sc in {"closed_won", "closed_lost"} and cur_cd is not None and cur_cd > anchor:
            sc = "open"
        else:
            sc = cur_sc

    cd_val = _value_as_of(deal_hist.get("closedate", ()), anchor)
    cd = to_date(cd_val) if cd_val is not None else cur_cd

    amt_val = _value_as_of(deal_hist.get("amount", ()), anchor)
    amt = _dec(amt_val) if amt_val is not None else cur_amt

    return True, sc, cd, amt
