"""Pure point-in-time deal reconstruction. No current mutable property fallbacks."""

from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation

from forkops_core.time import active_workspace_zone

PROPERTIES = ("dealstage", "amount", "closedate", "hubspot_owner_id", "pipeline")
LABEL = "reconstructed from HubSpot history"


def instant(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime.combine(value, time.min, active_workspace_zone())
    try:
        if str(value).isdigit():
            return datetime.fromtimestamp(int(value) / 1000, UTC)
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        return None


def cutoff_for(value):
    return instant(value) if isinstance(value, datetime) else datetime.combine(value, time.max, active_workspace_zone())


def disclosure(evaluated, truncated, missing):
    note = "Reconstructed from HubSpot history. "
    if truncated:
        note += f"{len(truncated)} of {len(evaluated)} evaluated deals have unknown earlier values due to HubSpot's 20-edit history cap. "
    if missing:
        note += f"{len(missing)} deals without a creation date are excluded. "
    note += "Deleted deals are not included."
    return {"basis": "reconstructed", "evaluated_deals": len(evaluated),
            "truncated_deals": len(truncated), "truncated_deal_count": len(truncated),
            "excluded_missing_createdate": len(missing), "note": note}


def reconstruct_deals_as_of(*, deals, history, metadata, reps, stage_map, pipeline_id, as_of):
    """Inputs are a single tenant's synced deals and stored history.

    The database adapter may supply only the latest stored revision <= T for
    each property. Metadata describes the latest HubSpot response, not the
    accumulated store, so it is consulted only after looking for a revision.
    """
    cutoff = cutoff_for(as_of)
    meta = {(str(m["hubspot_id"]), m["property_name"]): m for m in metadata}
    latest = {}
    for revision in history:
        key = (str(revision["hubspot_id"]), revision["property_name"])
        stamp = instant(revision["observed_at"])
        if stamp <= cutoff and (key not in latest or stamp > instant(latest[key]["observed_at"])):
            latest[key] = revision
    owners = {str(id): r["email"].lower() for r in reps
              for id in [r.get("hubspot_owner_id"), *(r.get("hubspot_owner_ids") or [])] if id}
    reconstructed, evaluated, truncated, missing, warnings = [], set(), set(), set(), set()
    for deal in sorted(deals, key=lambda d: str(d["hubspot_id"])):
        id = str(deal["hubspot_id"])
        created = next((instant(meta[id, p].get("deal_created_at")) for p in PROPERTIES
                        if (id, p) in meta and meta[id, p].get("deal_created_at")), None)
        if created is None:
            missing.add(id)
            continue
        if created > cutoff:
            continue
        evaluated.add(id)
        values, unknown, revisions = {}, [], {}
        for prop in PROPERTIES:
            revision = latest.get((id, prop))
            values[prop] = revision["value"] if revision else None
            revisions[prop] = instant(revision["observed_at"]).isoformat() if revision else None
            m = meta.get((id, prop), {})
            oldest = instant(m.get("oldest_observed_at"))
            if revision is None and m.get("hit_revision_cap") and oldest and oldest > cutoff:
                unknown.append(prop)
                truncated.add(id)
        if (
            values["pipeline"] is None
            and (id, "pipeline") not in latest
            and "pipeline" not in unknown
            and deal.get("pipeline_id")
        ):
            values["pipeline"] = str(deal["pipeline_id"])
        if values["pipeline"] != pipeline_id:
            continue
        stage_id = values["dealstage"] or None
        stage = stage_map.get(stage_id)
        if stage_id and stage is None:
            warnings.add(f"Unmapped or archived stage {stage_id}: treated as non-closed open pipeline.")
            # Even a raw ID literally named 'Closed won' must remain non-closed.
            stage = f"Unmapped stage · {stage_id}"
        amount = None
        if values["amount"] not in (None, ""):
            try:
                amount = Decimal(values["amount"])
                if not amount.is_finite():
                    raise InvalidOperation
            except InvalidOperation:
                warnings.add("Invalid historical amounts are excluded from amount sums.")
                amount = None
        closed = instant(values["closedate"])
        if values["closedate"] and closed is None:
            warnings.add("Invalid historical close dates are excluded from period sums.")
        reconstructed.append({"hubspot_id": id, "dealname": deal.get("dealname"),
                              "createdate": created, "amount": amount,
                              "closedate": closed.astimezone(active_workspace_zone()) if closed else None,
                              "dealstage_id": stage_id, "dealstage": stage,
                              "pipeline_id": values["pipeline"], "owner_id": values["hubspot_owner_id"],
                              "owner_email": owners.get(values["hubspot_owner_id"]),
                              "source_basis": "reconstructed", "property_observed_at": revisions,
                              "truncated_properties": unknown})
    return {"deals": reconstructed, "history_disclosure": disclosure(evaluated, truncated, missing),
            "warnings": sorted(warnings), "evaluated_ids": evaluated,
            "truncated_ids": truncated, "missing_createdate_ids": missing}
