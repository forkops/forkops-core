"""Presentation of governed results. All labels/geometry are made on the server.

This module never queries sources or calculates a business metric. It selects
already-computed rows, formats them, and prepares chart primitives and evidence.
The App only creates DOM elements, compares sort keys and opens embedded details.
"""

import re
from collections.abc import Mapping
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from math import ceil, floor, log10

from forkops_core.mcp.sync_refresh import format_relative_time, format_updated_stamp
from forkops_core.packages.official import import_official_engine
from forkops_core.packages.theme import COLOR_OVERRIDE_FIELDS, STATUS_COLORS, resolve_theme
from forkops_core.time import DEFAULT_TIMEZONE
from forkops_core.time import canonicalize_timezone as validate_timezone

from . import insight_recommendations
from .pacing_charts import label_positions, pacing_bounds, pacing_ticks, pacing_window
from .pulse_template import METRICS, data_contract, default_html, sanitize_template

fmt = import_official_engine("sales_analytics", "formatters")
_rp_compute = import_official_engine("sales_analytics", "compute")
day = _rp_compute.day
to_decimal = _rp_compute.decimal
shift_quarter = _rp_compute.shift_quarter
parse_instant = import_official_engine("sales_analytics", "history").instant
_rp_overview = import_official_engine("sales_analytics", "overview")
DEFAULT_COVERAGE_THRESHOLDS = _rp_overview.DEFAULT_COVERAGE_THRESHOLDS
coverage_status_for = _rp_overview.coverage_status_for
is_material_coverage = _rp_overview.is_material_coverage
named_movement_buckets = _rp_overview.named_movement_buckets
verdict_for = _rp_overview.verdict_for
format_updated_label = format_updated_stamp

INK, MUTED, GHOST, GRID, ACCENT, ADVERSE = "#18231d", "#68716c", "#cbd1cd", "#e8ece8", "#587a28", "#b44a3a"
POSITIVE, CAUTION, TARGET = STATUS_COLORS["positive"], STATUS_COLORS["caution"], STATUS_COLORS["target"]
STATUS_LABELS = {"on_track": "On track", "watch": "Watch", "at_risk": "Off track"}
STATUS_TONES = {"on_track": "positive", "watch": "caution", "at_risk": "adverse"}
MOVEMENT_DISPLAY_LABELS = {
    "start_open": "Start open",
    "new": "New",
    "pulled_in": "Pulled in",
    "upsized": "Upsized",
    "closed_won": "Closed won",
    "slipped": "Slipped out",
    "closed_lost": "Closed lost",
    "downsized": "Downsized",
    "end_open": "End open",
}
MOVEMENT_GOOD_BUCKETS = frozenset({"new", "pulled_in", "upsized", "closed_won"})
MOVEMENT_ORDER = ("new", "pulled_in", "upsized", "closed_won", "slipped", "closed_lost", "downsized")
MOVEMENT_PRESET_WINDOWS = ("day", "yesterday", "week", "mtd", "qtd")
LABELS = {"pacing": "Pacing", "pipeline_movement": "What moved", "coverage": "Coverage", "sales_trends": "Sales cycle & deal size",
          "where_we_win": "Where we win", "win_rate_by_rep": "Win rate by rep", "median_deal_size": "Median deal size"}
DIMENSIONS = {"deal_size_band": "Deal size", "company_industry": "Industry", "company_size": "Company size",
              "deal_type": "Deal type", "owner": "Sales rep", "original_source": "Acquisition source",
              "use_case": "Use case", "sales_motion": "Sales motion"}


def _currency_of(result) -> str | None:
    if not isinstance(result, dict):
        return None
    sp = result.get("semantic_profile")
    return sp.get("currency_code") if isinstance(sp, dict) else None


def display(value, unit="number", *, currency_code=None):
    if value is None:
        return "Unavailable"
    if isinstance(value, str):
        return value
    if unit == "money":
        sym = fmt.currency_symbol(currency_code)
        return f"{sym}{value:,.0f}"
    if unit == "signed_money":
        sym = fmt.currency_symbol(currency_code)
        if value > 0:
            return f"+{sym}{value:,.0f}"
        if value < 0:
            return f"-{sym}{abs(value):,.0f}"
        return f"{sym}0"
    if unit == "percent":
        return f"{value:.1f}%"
    if unit == "multiple":
        return f"{value:.1f}x"
    if unit == "days":
        return f"{value:,.1f} days"
    return f"{value:,}"


def cell(value, unit="number", *, currency_code=None):
    return {"value": value, "display": display(value, unit, currency_code=currency_code)}


def primitive(kind, *, text=None, tooltip=None, row=None, series=None, legend=None, **attrs):
    return {"kind": kind, "attrs": attrs, **({"text": str(text)} if text is not None else {}),
            **({"tooltip": tooltip} if tooltip else {}), **({"row": row} if row is not None else {}),
            **({"series": series} if series else {}), **({"legend": legend} if legend else {})}


def legend_toggle(series, label, x, y, width, height=22):
    """Transparent hit target over a chart legend key to hide/show a series."""
    return {**primitive("rect", x=round(x, 2), y=y, width=round(width, 2), height=height,
                        fill="white", opacity=0, legend=series),
            "toggle_series": series, "toggle_label": str(label)}


def row_band(row, tooltip, width, y, height):
    return {**primitive("rect", x=0, y=y, width=width, height=height, fill="white", opacity=0,
                        tooltip=tooltip, row=str(row) if row is not None else None),
            "interaction": "row", "highlight": [primitive("rect", x=0, y=y, width=width, height=height, fill=GRID)]}


def scrub_band(row, tooltip, x, left, right, top, bottom, points):
    """Hit strip and exact active-point coordinates, entirely server-supplied."""
    highlight = [primitive("line", x1=x, x2=x, y1=top, y2=bottom, stroke=GHOST, **{"stroke-width": 1})]
    for point in points:
        y, color = point[0], point[1]
        series = point[2] if len(point) > 2 else None
        highlight.append(primitive("circle", cx=x, cy=y, r=5, fill="white", stroke=color,
                                   series=series, **{"stroke-width": 2}))
    anchor_y = points[0][0] if points else top
    left_r, right_r = round(left, 1), round(right, 1)
    return {**primitive("rect", x=left_r, y=top, width=round(max(0.0, right_r - left_r), 1), height=bottom-top,
                        fill="white", opacity=0, tooltip=tooltip, row=str(row)),
            "interaction": "scrub", "highlight": highlight,
            "anchor": {"x": x-5, "y": anchor_y-5, "width": 10, "height": 10}}


def column_band(row, tooltip, x, width, top, height, anchor_x, anchor_y):
    """Full-column hover wash behind the waterfall bar, anchored above the mark."""
    return {**primitive("rect", x=x, y=top, width=width, height=height, fill="white", opacity=0,
                        tooltip=tooltip, row=str(row) if row is not None else None),
            "interaction": "column",
            "highlight": [primitive("rect", x=x + 2, y=top, width=max(0, width - 4), height=height, fill=GRID)],
            "anchor": {"x": anchor_x - 5, "y": anchor_y - 5, "width": 10, "height": 10}}


def caption(text, x, y, *, fill=MUTED, size=12, anchor="start", series=None, legend=None):
    return primitive("text", text=text, x=x, y=y, fill=fill, series=series, legend=legend,
                     **{"font-size": size, "text-anchor": anchor})


def axis_label(value, unit, *, currency_code=None):
    if unit == "money":
        sym = fmt.currency_symbol(currency_code)
        if abs(value) >= 1_000_000:
            return f"{sym}{value / 1_000_000:g}M"
        if abs(value) >= 1000:
            return f"{sym}{value / 1000:g}k"
        return f"{sym}{value:g}"
    return f"{value:g}{'%' if unit == 'percent' else 'x' if unit == 'multiple' else ''}"


def _short_period(period):
    parts = str(period or "").split()
    if len(parts) == 2 and parts[0].startswith("FY"):
        return parts[1]
    return str(period or "")


def _short_day_month(iso_day):
    return date.fromisoformat(iso_day).strftime("%d %b").lstrip("0")


def _short_date_range(start_iso, end_iso):
    s = date.fromisoformat(start_iso)
    e = date.fromisoformat(end_iso)
    if s.year == e.year:
        return f"{_short_day_month(start_iso)} – {_short_day_month(end_iso)}"
    return f"{_short_date(start_iso)} – {_short_date(end_iso)}"


def _ensure_period(text):
    clean = " ".join(str(text or "").replace("—", "-").split()).strip()
    if not clean:
        return ""
    return clean if clean[-1] in ".!?" else clean + "."


def _callout_line(result, *, history_starts_date=None, history_syncing=False):
    """High-bar unprompted line under headline; empty for normal fresh live or demo data."""
    parts = []
    if history_starts_date:
        parts.append(f"History starts {_short_day_month(history_starts_date)}")
    if history_syncing:
        parts.append("Syncing deal history")
    if result and (result.get("freshness") or {}).get("stale"):
        parts.append("Stale data")
    return " · ".join(parts)


def _source_summary(source_basis, is_demo=False):
    if source_basis == "reconstructed":
        return "HubSpot · reconstructed from history" + (" (demo)" if is_demo else "")
    if source_basis == "demo history":
        return "HubSpot · demo history"
    if source_basis == "live_mirror":
        return "HubSpot · synced data" + (" (demo)" if is_demo else "")
    if source_basis == "live":
        return "HubSpot · live snapshots" + (" (demo)" if is_demo else "")
    return "HubSpot · read-only" + (" (demo)" if is_demo else "")


def _meta_block(result, data, *, lineage, source=None, period=None, caveats=None):
    as_of = _short_date(result["as_of"])
    updated = _updated_label(result)
    as_of_text = f"{as_of} · {updated}" if updated else as_of
    pipeline_name = ("Pipeline " if result["pipeline_label"].isdigit() else "") + result["pipeline_label"]
    cleaned = []
    seen = set()
    for item in caveats or []:
        if isinstance(item, str):
            trimmed = item.strip()
            if trimmed and trimmed not in seen:
                seen.add(trimmed)
                cleaned.append(trimmed)
    return {
        "source": source or _source_summary(data.get("source_basis"), result.get("is_demo", False)),
        "as_of": as_of_text,
        "pipeline": f"{pipeline_name} · {period}" if period else pipeline_name,
        "n": f"n={data['deal_count']:,}",
        "lineage": lineage,
        "caveats": cleaned,
    }


def axis_top(values, minimum=1):
    """Round chart geometry only; never change a governed metric value."""
    peak = max([minimum, *values])
    magnitude = 10 ** floor(log10(peak))
    return ceil(peak / magnitude * 2) * magnitude / 2


def group_label(value):
    return value.replace('_', ' ').title() if '_' in value or (value.isupper() and len(value) > 4) else value


def text_label(value, length=23):
    return value if len(value) <= length else value[:length-1] + "…"


def close_date(value):
    if not value:
        return "—"
    if isinstance(value, str):
        value = date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value)
    return day(value).isoformat()


def detail_rows(records, owner_labels=None):
    # Explicit allowlist: never serialize arbitrary source properties or credentials.
    return [
        {
            "id": str(d.get("hubspot_id", "")),
            "name": d.get("name") or d.get("dealname") or str(d.get("hubspot_id", "")),
            "amount": display(d.get("amount"), "money"),
            "stage": d.get("dealstage") or "—",
            "closed": close_date(d.get("closedate")),
            "owner": (owner_labels or {}).get(d.get("owner_email"), d.get("owner_email")) or "Unassigned",
            **({"url": d["url"]} if isinstance(d.get("url"), str) and d["url"].startswith("https://app.hubspot.com/") else {}),
        }
        for d in records
    ]


def evidence(data, row, owner_labels=None):
    if isinstance(data["lineage"], list):
        ids = {str(v) for v in row.get("deal_ids", [])}
        return [{"title": "Current synced deals · close-date cutoff " + data["as_of"],
                 "records": detail_rows([d for d in data["lineage"] if str(d["hubspot_id"]) in ids], owner_labels)}]
    lineage = data["lineage"] if row.get("rep") == "team" else data.get("lineage_by_rep", {}).get(row.get("rep"), {})
    groups = []

    def visit(value, path):
        if isinstance(value, dict):
            if isinstance(value.get("deals"), list):
                groups.append({"title": path.replace("_", " ") + (f" · reconstructed from HubSpot history · {value['observed_at']}" if value.get("source_basis") == "reconstructed" else f" · synced HubSpot data · {value['observed_at']}" if value.get("source_basis") == "live_mirror" else f" · snapshot {value['snapshot_id']}" if value.get("snapshot_id") else ""),
                               "records": detail_rows(value["deals"], owner_labels)})
            for key, child in value.items():
                if key != "deals" and isinstance(child, dict):
                    visit(child, f"{path} / {key}" if path else key)
    visit(lineage, "Source evidence")
    return groups


def table(data, columns, rows, owner_labels=None):
    return {"columns": [{"key": key, "label": label} for key, label, _ in columns],
            "rows": [{"id": str(i), "cells": {key: cell((owner_labels or {}).get(row.get(key), row.get(key))
                      if key == "value" and row.get("dimension") == "owner" else row.get(key), unit) for key, _, unit in columns},
                      "evidence": evidence(data, row, owner_labels)} for i, row in enumerate(rows)]}


def bars(rows, *, key, unit, label, paired=None, marker=None):
    values = [r[k] for r in rows for k in [key, *([paired] if paired else [])] if r.get(k) is not None]
    lo = min([0, *values])
    hi = axis_top(values + ([marker] if marker is not None else []), 100 if unit == "percent" else 1)
    def scale(value):
        return 110 + (value - lo) / (hi - lo) * 220
    shown = rows[:7]
    shapes = [caption(axis_label(lo, unit), 110, 12, size=13), caption(axis_label(hi, unit), 330, 12, size=13, anchor="end")]
    for i, row in enumerate(shown):
        y = 29 + i * 31
        name = str(row[label])
        tips = []
        shapes.append(caption(text_label(name, 14), 0, y + 10, fill=INK, size=13))
        for j, field in enumerate([key, *([paired] if paired else [])]):
            value = row.get(field)
            tip = f"{name} · {'Prior: ' if j else ''}{display(value, unit)}"
            tips.append(tip)
            if value is not None:
                shapes.append(primitive("rect", x=min(scale(0), scale(value)), y=y+j*9,
                    width=abs(scale(value)-scale(0)), height=6, rx=2,
                    fill=GHOST if j else ACCENT if row.get("rep") == "team" or (label == "value" and i == 0) else MUTED))
            shapes.append(caption(display(value, unit), 398, y+6+j*12, fill=MUTED if j else INK, size=10 if paired else 13, anchor="end"))
        if marker is not None:
            shapes.append(primitive("line", x1=scale(marker), y1=y-4, x2=scale(marker), y2=y+13, stroke=INK,
                                    **{"stroke-width": 1, "stroke-dasharray": "3 3"}))
        shapes.append(row_band(i, "\n".join(tips), 400, y-6, 30))
    return {"width": 400, "height": max(75, 33+len(shown)*31), "shapes": shapes,
            "note": (f"Top {len(shown)} of {len(rows)} rows · " if len(rows) > len(shown) else "")
                    + (f"Dashed marker: {display(marker, unit)} of period elapsed" if marker is not None else "Light bars: same time last period" if paired else "Select a bar to inspect its source deals")}


def coverage_delta(value):
    return "Unavailable" if value is None else f"{value:+.1f}x" if value else "0.0x"


def _coverage_chart_caveats(rows, comparison):
    eligible = [row for row in rows if row['rep'] == 'team'
                or row.get('coverage') is not None or row.get('comparison_coverage') is not None]
    shown = eligible[:16]
    caveats = [f"Solid bars: now · ghost bars: {comparison} · hairline: team coverage. {comparison} conv: original open cohort won by period end."]
    if len(shown) < len(eligible):
        caveats.append(f"First {len(shown)} of {len(eligible)} comparable rows shown.")
    if len(eligible) < len(rows):
        caveats.append(f"{len(rows) - len(eligible)} rows have unavailable coverage; all rows and reasons appear in Deals.")
    return caveats


def coverage_chart(rows, comparison, *, hide_comparison=False):
    """Two server-laid-out versions of the same rows; CSS selects the viewport."""
    eligible = [(i, row) for i, row in enumerate(rows) if row['rep'] == 'team'
                or row.get('coverage') is not None or (not hide_comparison and row.get('comparison_coverage') is not None)]
    shown = eligible[:16]
    team = next((r for r in rows if r["rep"] == "team"), {})
    fields = ("coverage",) if hide_comparison else ("coverage", "comparison_coverage")
    values = [r[k] for _, r in shown for k in fields if r.get(k) is not None]
    hi = axis_top(values, 1)

    def layout(narrow=False):
        width, left, span, step = (360, 0, 208, 48 if hide_comparison else 61) if narrow else (1200, 154, 740, 28 if hide_comparison else 30)
        delta_x, conv_x = (285, 360) if narrow else (1036, 1196)
        bottom = 50 + len(shown) * step
        def x(value):
            return left + max(0, value) / hi * span
        shapes = [caption("0x", left, 34, size=11), caption(axis_label(hi, "multiple"), left+span, 34, size=11, anchor="end"),
                  caption(f"Δ {comparison}" if narrow else f"vs. {comparison}", delta_x, 16, size=11, anchor="end"),
                  caption("Conv %" if narrow else f"{comparison} conv", conv_x, 16, size=11, anchor="end")]
        if not hide_comparison:
            lx = 0 if narrow else left
            shapes += [
                primitive("rect", x=lx, y=9, width=10, height=6, rx=1, fill=MUTED),
                caption("Now", lx + 14, 15, fill=MUTED, size=10),
                primitive("rect", x=lx + 46, y=10, width=10, height=5, rx=1, fill=GHOST),
                caption(comparison, lx + 60, 15, fill=MUTED, size=10),
            ]
        if team.get("coverage") is not None:
            baseline = x(team["coverage"])
            shapes += [primitive("line", x1=baseline, x2=baseline, y1=40, y2=bottom-10, stroke=GHOST, **{"stroke-width": 1}),
                       caption(f"Team {display(team['coverage'], 'multiple')}", baseline, 16, size=10, anchor="middle")]
        for i, (row_id, row) in enumerate(shown):
            y = 48 + i * step
            is_team = row["rep"] == "team"
            name = "Team portfolio" if is_team else str(row["name"])
            label = caption(name, 0, y + (10 if narrow else 16), fill=INK, size=13 if is_team else 12)
            tips = [name]
            shapes.append(label)
            for j, field in enumerate(fields):
                value = row.get(field)
                bar_y = y + (18 if narrow else (5 if hide_comparison else 0)) + j*11
                reason = row.get("reasons", {}).get(field)
                tip = f"{name} · {comparison if j else 'Now'}: {display(value, 'multiple')}" + (f" · {reason}" if reason else "")
                tips.append(tip)
                if value is not None:
                    shapes.append(primitive("rect", x=left, y=bar_y, width=x(value)-left, height=5 if j else 8,
                                            fill=GHOST if j else ACCENT if is_team else MUTED))
                val_text = display(value, "multiple") if value is not None else "—"
                value_label = caption(val_text, x(value)+6 if value is not None else left+6,
                                      bar_y+8, fill=MUTED if j or value is None else INK, size=10 if j else 12)
                shapes.append(value_label)
            if hide_comparison:
                tips.append(f"{comparison}: unavailable")
            for field, raw_text, column in (("coverage_delta", "Unavailable" if hide_comparison else coverage_delta(row.get("coverage_delta")), delta_x),
                                            ("comparison_conversion", display(row.get("comparison_conversion_pct"), "percent"), conv_x)):
                shown_text = "—" if raw_text == "Unavailable" else raw_text
                label = caption(shown_text, column, y+(26 if narrow and hide_comparison else 34 if narrow else 16),
                                fill=MUTED if shown_text == "—" else INK, size=12, anchor="end")
                tips.append(f"{comparison} delta: {raw_text}" if field == "coverage_delta" else f"{comparison} conversion: {raw_text}")
                if row.get("reasons", {}).get(field):
                    tips.append(row["reasons"][field])
                shapes.append(label)
            shapes.append(row_band(row_id, "\n".join(tips), width, y-3, step-1))
            if is_team:
                shapes.append(primitive("line", x1=0, x2=width, y1=y+step-4, y2=y+step-4, stroke=GHOST, **{"stroke-width": 1}))
        return {"width": width, "height": bottom, "shapes": shapes}
    chart = layout()
    chart["narrow"] = layout(True)
    return chart


def coverage_stats(data, team, comparison):
    """Format existing metrics and cohort lineage amounts, without new math."""
    converted = data.get("lineage", {}).get("comparison_converted", {}).get("amount")
    hist_start = data.get("history_starts_date")
    delta_detail = (
        f"{comparison} unavailable · History starts {_short_day_month(hist_start)}"
        if hist_start
        else f"{coverage_delta(team.get('coverage_delta'))} vs. {comparison}" + (f" · {team['reasons']['coverage_delta']}" if team.get('reasons', {}).get('coverage_delta') else "")
    )
    specs = [
        ("coverage", "coverage", "multiple", "Coverage",
         f"{display(team.get('open_pipeline'), 'money')} open / {display(team.get('remaining_quota'), 'money')} remaining",
         delta_detail),
        ("comparison_conversion", "comparison_conversion_pct", "percent", f"{comparison} conv",
         f"{display(converted, 'money')} won of {display(team.get('comparison_open_pipeline'), 'money')} {comparison} open",
         "Original cohort amounts · by period end"),
        ("implied_attainment", "implied_attainment_pct", "percent", "Implied",
         f"{display(team.get('closed_won_to_date'), 'money')} won + {display(team.get('open_pipeline'), 'money')} open × {display(team.get('comparison_conversion_pct'), 'percent')}",
         f"{display(team.get('implied_closed_won'), 'money')} implied / {display(team.get('quota'), 'money')} goal"),
    ]
    out = []
    for status, field, unit, label, context, detail in specs:
        cannot = team.get("metric_status", {}).get(status) == "cannot_compute"
        reason = team.get("reasons", {}).get(status)
        raw_val = None if cannot else team.get(field)
        shown_val = "—" if raw_val is None else display(raw_val, unit)
        ctx = reason or context
        det = "" if reason else detail
        tip_lines = [f"{label}: {display(raw_val, unit)}", ctx]
        if det:
            tip_lines.append(det)
        if hist_start and status != "coverage":
            tip_lines.append(f"History starts {_short_day_month(hist_start)}")
        out.append({
            "label": label,
            "value": shown_val,
            "context": ctx,
            "detail": det,
            "tooltip": "\n".join(line for line in tip_lines if line),
        })
    return out


def _coverage_headline(data, team, comparison, state):
    p = _short_period(data.get("period", ""))
    if state == "no_goals":
        return "Add goals to unlock coverage."
    if state == "no_closed_deals":
        return "No closed deals in this window."
    if team.get("coverage") is None:
        return f"{p} coverage unavailable."
    if team.get("comparison_coverage") is None or data.get("history_starts_date"):
        return f"{p} coverage at {display(team['coverage'], 'multiple')}; {comparison} unavailable."
    raw = data.get("headline", "")
    if ", flat vs " in raw:
        return f"{p} coverage at {display(team['coverage'], 'multiple')}, flat vs {comparison}."
    direction = "up" if ", up vs " in raw else "down"
    return f"{p} coverage at {display(team['coverage'], 'multiple')}, {direction} vs {display(team['comparison_coverage'], 'multiple')} {comparison}."


def trend_chart(data, key, title, unit):
    """Design-system vertical bars matching reference/overview-after.html.

    ViewBox 660x230: ghost bars for prior closed quarters, ink bar + value label
    for last closed quarter, diagonally hatched bar + 'qtd' label for current QTD,
    and dotted prior-4Q baseline rule.
    """
    rows = data["rows"]
    comparison = data.get("trends", {}).get(key, {})
    baseline = comparison.get("baseline")
    is_low_sample = baseline is None and bool(comparison.get("low_sample"))
    eff_baseline = baseline if baseline is not None else (comparison.get("low_sample_baseline") if is_low_sample else None)
    values = [float(r[key]) for r in rows if r[key] is not None]
    hi = axis_top(values + ([float(eff_baseline)] if eff_baseline is not None else []))
    width, height = 660, 230
    left, right, top, bottom = 48, 660, 40, 200
    plot_h = bottom - top

    def ty(val):
        return round(bottom - (float(val) / hi) * plot_h, 1)

    def tick_label(val):
        if unit == "money":
            return fmt.axis_money(val)
        if unit == "days":
            return f"{int(round(val))}d"
        return axis_label(val, unit)

    shapes = []
    for tick in (0, hi / 2, hi):
        y = ty(tick)
        shapes.append(primitive("line", x1=left, x2=right, y1=y, y2=y, **{"class": "base" if tick == 0 else "grid"}))
        shapes.append(caption(tick_label(tick), left - 10, round(y + 4, 1), anchor="end"))

    n = max(1, len(rows))
    step = (right - left) / n
    bar_w = min(31.2, max(16.0, round(step * 0.46, 1)))
    r_top = 2.0

    last_closed_idx = len(rows) - 2 if len(rows) >= 2 and rows[-1].get("quarter_to_date") else len(rows) - 1
    for i, row in enumerate(rows):
        cx = round(left + step * i + step / 2, 1)
        x0 = round(cx - bar_w / 2, 1)
        value = row[key]
        is_qtd = bool(row.get("quarter_to_date"))
        is_subject = i == last_closed_idx
        sample = row["cycle_sample_count" if key == "median_cycle_days" else "amount_sample_count"]
        formatted_val = fmt.money(value) if unit == "money" else fmt.days_text(value) if unit == "days" else display(value, unit)
        tip = f"{row['quarter']}{' QTD' if is_qtd else ''} · {title}: {formatted_val} · n={sample}"
        band_left = round(left + step * i, 1)
        band_right = round(left + step * (i + 1), 1)

        lbl_attrs = {"x": cx, "y": 222, "text-anchor": "middle"}
        if is_subject:
            lbl_attrs["class"] = "t-ink"
        shapes.append(primitive("text", text=row["quarter"], **lbl_attrs))

        if value is None:
            shapes.append(scrub_band(i, tip, cx, band_left, band_right, top, bottom, []))
            continue

        y = ty(value)
        bar_h = max(r_top + 1, round(bottom - y, 1))
        top_y = round(bottom - bar_h, 1)
        # Rounded top corners, flat bottom (matches overview-after.html <path>).
        path_d = (
            f"M{x0},{bottom:.1f} V{round(top_y + r_top, 1)} "
            f"a2,2 0 0 1 2,-2 H{round(x0 + bar_w - r_top, 1)} "
            f"a2,2 0 0 1 2,2 V{bottom:.1f} Z"
        )
        cls = "bar-partial" if is_qtd else ("bar-ink" if is_subject else "bar")
        shapes.append(primitive("path", d=path_d, **{"class": cls}))
        if is_subject:
            shapes.append(primitive("text", text=formatted_val, x=cx, y=max(14, round(top_y - 8, 1)), **{"class": "t-ink", "text-anchor": "middle"}))
        elif is_qtd:
            shapes.append(caption("qtd", cx, max(14, round(top_y - 8, 1)), anchor="middle"))
        if 2 <= sample < 5:
            tip += f" · Low sample (n={sample})"
        elif sample < 2:
            tip += " · Fewer than 2 deals"
        color = INK if is_subject else MUTED
        shapes.append(scrub_band(i, tip, cx, band_left, band_right, top, bottom, [(top_y, color)]))

    # Prior baseline rule spanning the quarters preceding last_closed_idx
    if eff_baseline is not None and last_closed_idx >= 1:
        by = ty(eff_baseline)
        b_start = max(0, last_closed_idx - 4)
        b_end = last_closed_idx - 1
        bx1 = round(left + step * b_start + step * 0.1, 1)
        bx2 = round(left + step * (b_end + 1) - step * 0.1, 1)
        bm = round((bx1 + bx2) / 2, 1)
        base_disp = fmt.money(eff_baseline) if unit == "money" else fmt.days_text(eff_baseline) if unit == "days" else display(eff_baseline, unit)
        base_title = (
            f"prior {int(comparison.get('low_sample_quarters') or 1)}Q avg (low sample)"
            if is_low_sample
            else "prior 4Q avg"
        )
        shapes.append(primitive("line", x1=bx1, x2=bx2, y1=by, y2=by, **{"class": "ref"}))
        shapes.append(caption(base_title, bm, max(14, round(by - 20, 1)), anchor="middle"))
        shapes.append(caption(base_disp, bm, max(26, round(by - 6, 1)), anchor="middle"))

    last = rows[last_closed_idx] if rows else {}
    change = comparison.get("change_pct")
    low_change = comparison.get("low_sample_change_pct") if is_low_sample else None
    low_q = int(comparison.get("low_sample_quarters") or 1)
    low_n = int(comparison.get("low_sample_n") or last.get("cycle_sample_count" if key == "median_cycle_days" else "amount_sample_count") or 0)
    last_disp = fmt.money(last.get(key)) if unit == "money" else fmt.days_text(last.get(key)) if unit == "days" else display(last.get(key), unit)
    if change is not None:
        comp_str = f"{fmt.pct(change, signed=True)} vs prior 4Q"
    elif low_change is not None:
        comp_str = f"{fmt.pct(low_change, signed=True)} vs prior {low_q}Q · Low sample (n={low_n})"
    elif 2 <= low_n < 5:
        comp_str = f"Low sample (n={low_n})"
    else:
        comp_str = "Insufficient comparison history"
    if baseline is not None:
        note_str = f"Dotted rule: prior 4Q average {fmt.money(baseline) if unit == 'money' else fmt.days_text(baseline) if unit == 'days' else display(baseline, unit)}"
    elif eff_baseline is not None:
        note_str = f"Dotted rule: prior {low_q}Q average {fmt.money(eff_baseline) if unit == 'money' else fmt.days_text(eff_baseline) if unit == 'days' else display(eff_baseline, unit)} (low sample, n={low_n})"
    else:
        note_str = "Gaps indicate unavailable data"
    return {
        "width": width,
        "height": height,
        "svg_class": "fo-chart",
        "hatch": True,
        "shapes": shapes,
        "title": title,
        "value": last_disp,
        "period": last.get("quarter", ""),
        "empty": "No usable values in this window." if not values else None,
        "comparison": comp_str,
        "note": note_str,
    }


def _win_display_name(dimension, raw_value, owner_labels):
    if str(raw_value) == "(missing)":
        return "(missing)"
    if dimension == "owner":
        return owner_labels.get(raw_value, raw_value)
    if dimension == "deal_size_band":
        return fmt.deal_size_label(str(raw_value))
    return group_label(str(raw_value))


def _headline_name(raw, limit=24):
    """Readable segment name for headlines & taglines — replaces 'And' with '&' and trims cleanly at word boundaries."""
    text = " ".join(str(raw or "").split()).replace(" And ", " & ")
    if len(text) <= limit:
        return text
    words = text.split()
    out = []
    for word in words:
        cand = " ".join([*out, word])
        if len(cand) <= limit:
            out.append(word)
        else:
            break
    if out and out[-1].lower() in {"&", "and", "of", "in", "for", "to"}:
        out.pop()
    return " ".join(out) if out else text_label(text, limit)


def _fit_headline(candidates):
    """Return the first candidate headline within the 12-word ForkOps editorial cap."""
    for raw in candidates:
        if not raw:
            continue
        cleaned = " ".join(str(raw).replace("—", "-").split()).strip()
        if cleaned and len(cleaned.split()) <= 12:
            return cleaned if cleaned[-1] in ".!?" else cleaned + "."
    fallback = " ".join(str(candidates[-1] or "").replace("—", "-").split())
    words = fallback.split()[:12]
    out = " ".join(words).rstrip(".,;:")
    return (out + ".") if out else ""


def _spark_points(values, *, width=48, height=16, pad=2):
    pts = [(idx, float(v)) for idx, v in enumerate(values or []) if v is not None]
    if len(pts) < 2:
        return None, None
    total_slots = max(1, len(values) - 1)
    ys = [v for _, v in pts]
    lo, hi = min(ys), max(ys)
    coords = []
    for idx, val in pts:
        px = round(pad + idx / total_slots * (width - 2 * pad), 1)
        py = round(height / 2, 1) if hi == lo else round((height - pad) - (val - lo) / (hi - lo) * (height - 2 * pad), 1)
        coords.append(f"{px},{py}")
    diff = pts[-1][1] - pts[0][1]
    verdict = "good" if diff >= 5.0 else "bad" if diff <= -5.0 else None
    return " ".join(coords), verdict


def _avg_deal_text(row):
    avg = to_decimal(row.get("average_deal_size"))
    return fmt.money(avg) if avg is not None else "—"


def _cycle_text(row):
    cyc = to_decimal(row.get("median_cycle_days"))
    return fmt.days_text(cyc) if cyc is not None else "—"


ALIGNMENT_META = {
    "sweet_spot": ("Sweet spot", "good"),
    "under_fed": ("Under-fed", "moderate"),
    "over_indexed": ("Over-indexed", "bad"),
    "aligned": ("Aligned", None),
    "insufficient_sample": ("n<5", None),
}


def _effective_win_rate(row, *, by_dollars=False):
    """Return (win_rate_pct_decimal, is_low_sample). Canonical >=5 first; low-sample 2..4 second."""
    if not isinstance(row, Mapping):
        return None, False
    key = "dollar_win_rate_pct" if by_dollars else "win_rate_pct"
    low_key = "low_sample_dollar_win_rate_pct" if by_dollars else "low_sample_win_rate_pct"
    wr = to_decimal(row.get(key))
    if wr is not None:
        return wr, False
    low = to_decimal(row.get(low_key))
    if low is not None:
        return low, True
    return None, False


def _build_win_lenses(data, indexed, shown, dimension, title, owner_labels, *, base_headline, base_support, base_chart, card_provenance, currency_sym="$"):
    traj = data.get("trajectory") if isinstance(data.get("trajectory"), dict) else {}
    short_base = str(traj.get("short_base") or "prior 2q")
    rec_lbl = str(traj.get("recent_label") or "Recent")
    pri_lbl = str(traj.get("prior_label") or "Prior")
    q_specs = traj.get("quarters") if isinstance(traj.get("quarters"), list) else []
    overall_obj = data.get("overall") or {}
    overall_wr, overall_wr_low = _effective_win_rate(overall_obj)
    overall_dwr, overall_dwr_low = _effective_win_rate(overall_obj, by_dollars=True)
    overall_won_amt = to_decimal(overall_obj.get("won_amount"))
    overall_won_cnt = int(overall_obj.get("won_count") or 0)
    overall_closed_amt = to_decimal(overall_obj.get("closed_amount"))
    open_pipe = data.get("open_pipeline") if isinstance(data.get("open_pipeline"), dict) else {}
    open_total_amt = to_decimal(open_pipe.get("open_amount"))
    open_total_cnt = int(open_pipe.get("open_count") or 0)
    open_missing = int(open_pipe.get("missing_amount_count") or 0)

    non_missing = [(i, r) for i, r in indexed if r["value"] != "(missing)"]
    width = 660
    bar_left = 84 if dimension in ORDINAL_DIMENSIONS else 152
    bar_max_w = 390.0 if dimension in ORDINAL_DIMENSIONS else 340.0
    delta_col_x = 584
    step = 32
    top_pad = 32

    def _row_cnt_share(r):
        sh = to_decimal(r.get("share_of_won_count_pct"))
        if sh is not None:
            return sh
        if overall_won_cnt > 0 and r.get("won_count") is not None:
            return Decimal(int(r["won_count"])) / Decimal(overall_won_cnt) * Decimal(100)
        return None

    def _open_cnt_share(r):
        sh = to_decimal(r.get("open_count_share_pct"))
        if sh is not None:
            return sh
        if open_total_cnt > 0 and r.get("open_count") is not None:
            return Decimal(int(r["open_count"])) / Decimal(open_total_cnt) * Decimal(100)
        return None

    # --- 1. WIN RATE & MOMENTUM LENS (Deals vs $ win rate) ---
    def _build_momentum_unit(by_dollars):
        wr_key = "dollar_win_rate_pct" if by_dollars else "win_rate_pct"
        delta_key = "dollar_win_rate_delta_pts" if by_dollars else "win_rate_delta_pts"
        mat_key = "dollar_win_rate_delta_material" if by_dollars else "win_rate_delta_material"
        rec_key = "recent_dollar_win_rate_pct" if by_dollars else "recent_win_rate_pct"
        pri_key = "prior_dollar_win_rate_pct" if by_dollars else "prior_win_rate_pct"
        ov_rate, ov_low = (overall_dwr, overall_dwr_low) if by_dollars else (overall_wr, overall_wr_low)
        rate_noun = f"{currency_sym} win rate" if by_dollars else "conversion"

        if by_dollars:
            unit_indexed = sorted(
                indexed,
                key=lambda item: (
                    item[1].get("dollar_win_rate_pct") is None,
                    item[1].get("low_sample_dollar_win_rate_pct") is None,
                    -(float(to_decimal(item[1].get("dollar_win_rate_pct")) or to_decimal(item[1].get("low_sample_dollar_win_rate_pct")) or 0)),
                    -(float(to_decimal(item[1].get("closed_amount")) or 0)),
                    item[1]["value"],
                ),
            )
            unit_shown = (
                sorted(unit_indexed, key=lambda item: _band_order(item[1]["value"]))
                if dimension in ORDINAL_DIMENSIONS and len(unit_indexed) <= 7
                else unit_indexed[:7]
            )
            unit_non_missing = [(i, r) for i, r in unit_indexed if r["value"] != "(missing)"]
        else:
            unit_indexed = indexed
            unit_shown = shown
            unit_non_missing = non_missing

        best = next((r for _, r in unit_non_missing if r.get(wr_key) is not None), None)
        risers = sorted(
            [r for _, r in unit_non_missing if r.get(mat_key) and (to_decimal(r.get(delta_key)) or 0) > 0],
            key=lambda r: -(to_decimal(r[delta_key]) or Decimal(0)),
        )
        slippers = sorted(
            [r for _, r in unit_non_missing if r.get(mat_key) and (to_decimal(r.get(delta_key)) or 0) < 0],
            key=lambda r: (to_decimal(r[delta_key]) or Decimal(0)),
        )
        riser = risers[0] if risers else None
        slipper = slippers[0] if slippers else None

        rev_sorted_all = sorted(
            [(i, r) for i, r in unit_non_missing if (to_decimal(r.get("won_amount")) or Decimal(0)) > 0],
            key=lambda item: (-(to_decimal(item[1].get("won_amount")) or Decimal(0)), item[1]["value"]),
        )
        biggest_rev = rev_sorted_all[0][1] if rev_sorted_all else None

        if by_dollars and best is None and ov_rate is None:
            mom_headline = _fit_headline([f"Dollar win rate needs priced closed deals for {title.lower()}."])
            mom_support = "Add deal amounts to closed-won and closed-lost deals to compare dollar-weighted conversion."
        else:
            mom_headline = base_headline if not by_dollars else _fit_headline([f"Too few priced deals to compare {title.lower()} by {currency_sym}."])
            mom_support = base_support if not by_dollars else "Dollar win rates require 5+ priced closed deals per group."

        if best is not None:
            b_raw = _win_display_name(dimension, best["value"], owner_labels)
            b_name = _headline_name(b_raw, 24)
            b_full = _headline_name(b_raw, 36)
            b_wr = fmt.pct(best[wr_key])
            b_delta = to_decimal(best.get(delta_key))
            b_amt = to_decimal(best.get("won_amount"))
            b_share = (
                to_decimal(best.get("share_of_won_pct"))
                if best.get("share_of_won_pct") is not None
                else ((b_amt / overall_won_amt) * Decimal(100) if (overall_won_amt and overall_won_amt > 0 and b_amt is not None) else None)
            )
            ov_txt = f" vs {fmt.pct(ov_rate)} overall" if ov_rate is not None else ""
            gap_note = ""
            if by_dollars and best.get("win_rate_pct") is not None:
                d_vs_c = to_decimal(best[wr_key]) - to_decimal(best["win_rate_pct"])
                if abs(d_vs_c) >= Decimal("4"):
                    gap_note = f" (vs {fmt.pct(best['win_rate_pct'])} by deal count)"

            if best.get(mat_key) and b_delta is not None and b_delta > 0:
                mom_headline = _fit_headline([
                    f"{b_name} is pulling away at {b_wr} {currency_sym + ' ' if by_dollars else ''}win rate.",
                    f"{b_name} leads and surged {fmt.pts(b_delta)}.",
                ])
                if b_share is not None and b_share >= Decimal("15"):
                    mom_support = f"Up {fmt.pts(b_delta)} vs {short_base}{gap_note} while driving {fmt.pct(b_share)} of won revenue; clearest repeatable edge to scale."
                elif b_share is not None:
                    mom_support = f"Up {fmt.pts(b_delta)} vs {short_base}{gap_note} on {fmt.pct(b_share)} of won revenue; strong traction worth testing higher pipeline volume."
                else:
                    mom_support = f"Up {fmt.pts(b_delta)} vs {short_base}{ov_txt}{gap_note}, widening its {rate_noun} lead."
            elif best.get(mat_key) and b_delta is not None and b_delta < 0:
                mom_headline = _fit_headline([
                    f"{b_name} still leads at {b_wr}, but momentum faded.",
                    f"{b_name} leads at {b_wr} despite a {fmt.pts(b_delta)} slide.",
                ])
                if b_share is not None:
                    mom_support = f"Down {fmt.pts(b_delta)} vs {short_base}{gap_note} across {fmt.pct(b_share)} of won revenue; inspect recent losses before the lead narrows."
                else:
                    mom_support = f"Down {fmt.pts(b_delta)} vs {short_base}{ov_txt}{gap_note}; inspect recent deal losses before conversion erodes further."
            elif riser is not None and slipper is not None and riser is not best and slipper is not best:
                r_raw = _win_display_name(dimension, riser["value"], owner_labels)
                s_raw = _win_display_name(dimension, slipper["value"], owner_labels)
                r_name, s_name = _headline_name(r_raw, 16), _headline_name(s_raw, 16)
                s_full = _headline_name(s_raw, 30)
                mom_headline = _fit_headline([
                    f"{r_name} surged {fmt.pts(riser[delta_key])} while {s_name} slid {fmt.pts(slipper[delta_key])}.",
                    f"{'Dollar conversion' if by_dollars else 'Conversion'} is diverging: {r_name} surged, {s_name} slid.",
                ])
                if b_share is not None and b_share < Decimal("15"):
                    mom_support = f"{b_full} leads {rate_noun} ({b_wr}{gap_note}) on just {fmt.pct(b_share)} of revenue; {s_full}’s slide is the main drag to inspect."
                else:
                    mom_support = f"{b_full} holds the top {rate_noun} ({b_wr}{ov_txt}{gap_note}), while {s_full}’s decline is dragging recent performance."
            elif riser is not None and riser is not best:
                r_raw = _win_display_name(dimension, riser["value"], owner_labels)
                r_name, r_full = _headline_name(r_raw, 18), _headline_name(r_raw, 30)
                mom_headline = _fit_headline([
                    f"{r_name} is breaking out, up {fmt.pts(riser[delta_key])} vs {short_base}.",
                    f"{r_name} surged {fmt.pts(riser[delta_key])} vs {short_base}.",
                ])
                if b_share is not None and b_share < Decimal("15"):
                    mom_support = f"{b_full} still converts highest ({b_wr}{gap_note}) on {fmt.pct(b_share)} of revenue, while {r_full} shows the sharpest recent lift."
                else:
                    rec_wr = riser.get(rec_key)
                    rec_bit = f" ({fmt.pct(rec_wr)} in {rec_lbl})" if rec_wr is not None else ""
                    mom_support = f"{b_full} leads overall ({b_wr}{ov_txt}{gap_note}), while {r_full}’s gain{rec_bit} signals strengthening conversion."
            elif slipper is not None and slipper is not best:
                s_raw = _win_display_name(dimension, slipper["value"], owner_labels)
                s_name, s_full = _headline_name(s_raw, 18), _headline_name(s_raw, 30)
                mom_headline = _fit_headline([
                    f"{s_name} fell {fmt.pts(slipper[delta_key])}, dragging recent {rate_noun}.",
                    f"{s_name} dropped {fmt.pts(slipper[delta_key])} vs {short_base}.",
                ])
                mom_support = f"{b_full} still converts best ({b_wr}{ov_txt}{gap_note}), while {s_full}’s decline warrants a close-loss review."
            elif biggest_rev is not None and biggest_rev is not best and b_share is not None and b_share < Decimal("15") and biggest_rev.get(wr_key) is not None:
                rev_full = _headline_name(_win_display_name(dimension, biggest_rev["value"], owner_labels), 30)
                rev_share = (to_decimal(biggest_rev["won_amount"]) / overall_won_amt * Decimal(100)) if (overall_won_amt and overall_won_amt > 0) else None
                rev_sh_txt = fmt.pct(rev_share) if rev_share is not None else "the largest share"
                mom_headline = _fit_headline([
                    f"Highest {rate_noun} isn’t where most revenue closes.",
                    f"{b_name} converts best, but revenue sits elsewhere.",
                ])
                mom_support = f"{b_full} wins {b_wr}{gap_note} on just {fmt.pct(b_share)} of revenue, while {rev_full} drives {rev_sh_txt} at {fmt.pct(biggest_rev[wr_key])}."
            else:
                mom_headline = _fit_headline([
                    f"{b_name} leads {rate_noun} at {b_wr}{ov_txt}.",
                    f"{b_name} leads {rate_noun} at {b_wr}.",
                ])
                if biggest_rev is best and b_share is not None:
                    mom_support = f"Also your top revenue driver ({fmt.pct(b_share)} of won dollars){gap_note} with steady conversion; a durable core segment."
                elif b_share is not None:
                    mom_support = f"Accounts for {fmt.pct(b_share)} of won revenue{gap_note} with no material shifts vs {short_base}."
                else:
                    mom_support = f"Conversion held steady{gap_note} across {overall_obj.get('closed_count', 0):,} closed deals vs {short_base}."

        overall_closed_cnt = int(overall_obj.get("closed_count") or 0)
        ov_delta = to_decimal(traj.get(delta_key))
        ov_mat = bool(traj.get(mat_key))
        ov_rec = traj.get(rec_key)
        ov_pri = traj.get(pri_key)
        ov_n = (
            int(overall_obj.get("closed_amount_sample_count") or overall_obj.get("closed_count") or 0)
            if by_dollars
            else overall_closed_cnt
        )
        chart_empty = (
            f"No priced closed deals to compute {currency_sym} win rate."
            if (by_dollars and best is None and ov_rate is None and not any(_effective_win_rate(r, by_dollars=True)[0] is not None for _, r in unit_shown))
            else ("No groups in this breakdown." if not unit_indexed else None)
        )
        has_total_bar = bool(unit_shown and chart_empty is None and overall_closed_cnt > 0)

        seg_bottom = top_pad + len(unit_shown) * step
        bottom = max(74, seg_bottom)
        mom_shapes = []
        has_any_prior = any(r.get(pri_key) is not None and r.get(rec_key) is not None for _, r in unit_shown)
        if unit_shown:
            mom_shapes.append(caption(f"Δ {short_base}", delta_col_x, 12, anchor="end"))
            mom_shapes.append(caption(f"closed {currency_sym}" if by_dollars else "closed", width, 12, anchor="end"))
        for position, (index, row) in enumerate(unit_shown):
            y = top_pad + position * step
            name = _win_display_name(dimension, row["value"], owner_labels)
            value, val_is_low = _effective_win_rate(row, by_dollars=by_dollars)
            wr_delta = to_decimal(row.get(delta_key))
            wr_mat = bool(row.get(mat_key))
            n_sample = int(row.get("closed_amount_sample_count") or row.get("closed_count") or 0) if by_dollars else int(row.get("closed_count") or 0)
            low_suffix = f" · Low sample (n={n_sample})" if val_is_low else ""
            if by_dollars:
                c_wr_txt = f" ({fmt.pct(row['win_rate_pct'])} of deals)" if row.get("win_rate_pct") is not None else ""
                tip_lines = [
                    name,
                    f"{fmt.pct(value)} {currency_sym} win rate · {fmt.money(row.get('won_amount'))} won / {fmt.money(row.get('closed_amount'))} closed{c_wr_txt}{low_suffix}",
                ]
            else:
                d_wr_txt = f" ({fmt.pct(row['dollar_win_rate_pct'])} of {currency_sym})" if row.get("dollar_win_rate_pct") is not None else ""
                tip_lines = [
                    name,
                    f"{fmt.pct(value)} win rate · {row['won_count']} won / {row['closed_count']} closed{d_wr_txt}{low_suffix}",
                ]
            if row.get(rec_key) is not None or row.get(pri_key) is not None:
                rec_txt = fmt.pct(row.get(rec_key)) if row.get(rec_key) is not None else "n<5"
                pri_txt = fmt.pct(row.get(pri_key)) if row.get(pri_key) is not None else "n<5"
                d_txt = f" ({fmt.pts(wr_delta)})" if wr_delta is not None else ""
                tip_lines.append(f"{rec_lbl}: {rec_txt} · {pri_lbl}: {pri_txt}{d_txt}")
            mom_shapes.append(primitive("text", text=text_label(name, 14 if dimension in ORDINAL_DIMENSIONS else 21), x=0, y=y + 12, **{"class": "t-ink"}))
            is_best = best is not None and row is best
            px = None
            if row.get(pri_key) is not None and row.get(rec_key) is not None:
                px = round(bar_left + min(100.0, float(row[pri_key])) / 100.0 * bar_max_w, 1)
            val_txt = f"{fmt.pct(value)} (n={n_sample})" if val_is_low else fmt.pct(value)
            if value is not None and value > 0:
                bw = round(min(100.0, float(value)) / 100.0 * bar_max_w, 1)
                bar_end = bar_left + bw
                mom_shapes.append(primitive("rect", x=bar_left, y=y, width=bw, height=16, rx=2, **{"class": "bar-ink" if is_best else "bar"}))
                label_x = round(px + 7, 1) if (px is not None and bar_end - 2 <= px <= bar_end + 50) else round(bar_end + 7, 1)
                mom_shapes.append(primitive("text", text=val_txt, x=label_x, y=y + 12, **({"fill": "var(--muted)"} if val_is_low else {"class": "t-ink"})))
            elif value is not None:
                label_x = round(px + 7, 1) if (px is not None and bar_left - 2 <= px <= bar_left + 44) else bar_left + 4
                zero_txt = f"0.0% (n={n_sample})" if val_is_low else "0.0%"
                mom_shapes.append(primitive("text", text=zero_txt, x=label_x, y=y + 12, **({"fill": "var(--muted)"} if val_is_low else {"class": "t-ink"})))
            else:
                mom_shapes.append(caption("n<2" if n_sample < 2 else "n<5", bar_left + 4, y + 12))
            if px is not None:
                mom_shapes.append(primitive("line", x1=px, x2=px, y1=y - 2, y2=y + 18, **{"class": "zero-tick"}))
            if wr_delta is not None:
                d_cls = ("t-good" if wr_delta > 0 else "t-bad") if wr_mat else None
                mom_shapes.append(primitive("text", text=fmt.pts(wr_delta), x=delta_col_x, y=y + 12,
                                            **({"class": d_cls, "text-anchor": "end"} if d_cls else {"fill": "var(--muted)", "text-anchor": "end"})))
            else:
                mom_shapes.append(caption("n<5", delta_col_x, y + 12, anchor="end"))
            right_txt = fmt.money(row.get("closed_amount")) if by_dollars else f"{row['closed_count']}"
            mom_shapes.append(caption(right_txt, width, y + 12, anchor="end"))
            mom_shapes.append(row_band(index, "\n".join(tip_lines), width, y - 6, step - 2))

        sep_y = seg_bottom - 2
        if has_total_bar:
            total_y = seg_bottom + 8
            bottom = max(74, total_y + step)
            mom_shapes.append(primitive("line", x1=0, x2=width, y1=sep_y, y2=sep_y, stroke="var(--ink)", **{"stroke-width": 1}))
            mom_shapes.append(primitive("text", text="Total", x=0, y=total_y + 12, **{"class": "t-ink"}))
            tot_px = None
            if ov_pri is not None and ov_rec is not None:
                tot_px = round(bar_left + min(100.0, float(ov_pri)) / 100.0 * bar_max_w, 1)
                has_any_prior = True
            ov_val_txt = f"{fmt.pct(ov_rate)} (n={ov_n})" if ov_low else fmt.pct(ov_rate)
            if ov_rate is not None and ov_rate > 0:
                tot_bw = round(min(100.0, float(ov_rate)) / 100.0 * bar_max_w, 1)
                tot_bar_end = bar_left + tot_bw
                mom_shapes.append(primitive("rect", x=bar_left, y=total_y, width=tot_bw, height=16, rx=2, fill="var(--muted)"))
                tot_label_x = round(tot_px + 7, 1) if (tot_px is not None and tot_bar_end - 2 <= tot_px <= tot_bar_end + 50) else round(tot_bar_end + 7, 1)
                mom_shapes.append(primitive("text", text=ov_val_txt, x=tot_label_x, y=total_y + 12, **({"fill": "var(--muted)"} if ov_low else {"class": "t-ink"})))
            elif ov_rate is not None:
                tot_label_x = round(tot_px + 7, 1) if (tot_px is not None and bar_left - 2 <= tot_px <= bar_left + 44) else bar_left + 4
                tot_zero_txt = f"0.0% (n={ov_n})" if ov_low else "0.0%"
                mom_shapes.append(primitive("text", text=tot_zero_txt, x=tot_label_x, y=total_y + 12, **({"fill": "var(--muted)"} if ov_low else {"class": "t-ink"})))
            else:
                mom_shapes.append(caption("n<2" if ov_n < 2 else "n<5", bar_left + 4, total_y + 12))
            if tot_px is not None:
                mom_shapes.append(primitive("line", x1=tot_px, x2=tot_px, y1=total_y - 2, y2=total_y + 18, **{"class": "zero-tick"}))
            if ov_delta is not None:
                od_cls = ("t-good" if ov_delta > 0 else "t-bad") if ov_mat else None
                mom_shapes.append(primitive("text", text=fmt.pts(ov_delta), x=delta_col_x, y=total_y + 12,
                                            **({"class": od_cls, "text-anchor": "end"} if od_cls else {"fill": "var(--muted)", "text-anchor": "end"})))
            else:
                mom_shapes.append(caption("n<5", delta_col_x, total_y + 12, anchor="end"))
            tot_right_txt = fmt.money(overall_closed_amt) if by_dollars else f"{overall_closed_cnt}"
            mom_shapes.append(primitive("text", text=tot_right_txt, x=width, y=total_y + 12, **{"class": "t-ink", "text-anchor": "end"}))
            ov_low_suffix = f" · Low sample (n={ov_n})" if ov_low else ""
            if by_dollars:
                c_wr_txt = f" ({fmt.pct(overall_wr)} of deals)" if overall_wr is not None else ""
                tot_tip_lines = [
                    "Total",
                    f"{fmt.pct(ov_rate) if ov_rate is not None else 'n<5'} {currency_sym} win rate · {fmt.money(overall_won_amt)} won / {fmt.money(overall_closed_amt)} closed{c_wr_txt}{ov_low_suffix}",
                ]
            else:
                d_wr_txt = f" ({fmt.pct(overall_dwr)} of {currency_sym})" if overall_dwr is not None else ""
                tot_tip_lines = [
                    "Total",
                    f"{fmt.pct(ov_rate) if ov_rate is not None else 'n<5'} win rate · {overall_won_cnt} won / {overall_closed_cnt} closed{d_wr_txt}{ov_low_suffix}",
                ]
            if ov_rec is not None or ov_pri is not None:
                rec_txt = fmt.pct(ov_rec) if ov_rec is not None else "n<5"
                pri_txt = fmt.pct(ov_pri) if ov_pri is not None else "n<5"
                d_txt = f" ({fmt.pts(ov_delta)})" if ov_delta is not None else ""
                tot_tip_lines.append(f"{rec_lbl}: {rec_txt} · {pri_lbl}: {pri_txt}{d_txt}")
            mom_shapes.append(row_band(None, "\n".join(tot_tip_lines), width, total_y - 6, step - 2))

        if ov_rate is not None and unit_shown:
            ox = round(bar_left + min(100.0, float(ov_rate)) / 100.0 * bar_max_w, 1)
            ref_y2 = (sep_y - 2) if has_total_bar else (bottom - 2)
            mom_shapes.append(primitive("line", x1=ox, x2=ox, y1=18, y2=ref_y2, **{"class": "ref"}))
            unit_tag = f" {currency_sym}" if by_dollars else ""
            ov_lbl = f"overall {fmt.pct(ov_rate)}{unit_tag} (low sample)" if ov_low else f"overall {fmt.pct(ov_rate)}{unit_tag}"
            mom_shapes.append(caption(ov_lbl, ox, 12, anchor="middle"))

        mom_note = (
            f"Dollar-weighted win rate (won {currency_sym} ÷ closed {currency_sym}). Rates require 5+ priced closed deals."
            if by_dollars
            else (base_chart.get("note") or "")
        )
        if has_any_prior:
            mom_note = f"Tick mark: {pri_lbl} {'dollar ' if by_dollars else ''}win rate. " + mom_note

        mom_rows_data = unit_shown if dimension in ORDINAL_DIMENSIONS else unit_indexed[:10]
        mom_sc_rows = []
        for idx, r in mom_rows_data:
            r_name = _win_display_name(dimension, r["value"], owner_labels)
            wr_v, wr_is_low = _effective_win_rate(r, by_dollars=by_dollars)
            wr_d = to_decimal(r.get(delta_key))
            wr_m = bool(r.get(mat_key))
            q_list = r.get("quarterly") or []
            q_tip = " · ".join(
                f"{q['quarter']}{' QTD' if q.get('quarter_to_date') else ''}: {fmt.pct(q[wr_key]) if q.get(wr_key) is not None else 'n<5'}"
                for q in q_list
            ) if q_list else ""
            n_sc = int(r.get("closed_amount_sample_count") or r.get("closed_count") or 0) if by_dollars else int(r.get("closed_count") or 0)
            if by_dollars:
                w_amt = to_decimal(r.get("won_amount"))
                c_amt = to_decimal(r.get("closed_amount"))
                vol_cell = (
                    {"text": fmt.money(w_amt), "sub": f"/ {fmt.money(c_amt)}", "kind": "plain"}
                    if (w_amt is not None and c_amt is not None)
                    else {"text": fmt.money(w_amt) if w_amt is not None else "—", "kind": "plain"}
                )
            else:
                w_amt = to_decimal(r.get("won_amount"))
                sh_pct = to_decimal(r.get("share_of_won_pct"))
                vol_cell = (
                    {"text": fmt.money(w_amt), "sub": f"({fmt.pct(sh_pct)})", "kind": "plain"}
                    if (w_amt is not None and sh_pct is not None)
                    else {"text": fmt.money(w_amt) if w_amt is not None else "—", "kind": "plain"}
                )
            wr_cell = (
                {"text": fmt.pct(wr_v), "kind": "plain"}
                if (wr_v is not None and not wr_is_low)
                else (
                    {"text": f"{fmt.pct(wr_v)} (n={n_sc})", "kind": "cc", "tooltip": f"Low sample (n={n_sc}); canonical rates require 5+ closed deals"}
                    if wr_v is not None
                    else {"text": "n<2" if n_sc < 2 else "n<5", "kind": "cc"}
                )
            )
            delta_tip = f"{rec_lbl}: {fmt.pct(r.get(rec_key))} vs {pri_lbl}: {fmt.pct(r.get(pri_key))}"
            if q_tip:
                delta_tip = f"{delta_tip}\n{q_tip}"
            mom_sc_rows.append({
                "row_id": str(idx),
                "open_ids": [str(oid) for oid in (r.get("open_deal_ids") or [])],
                "name": r_name,
                "cells": [
                    wr_cell,
                    (
                        {"text": fmt.pts(wr_d), "kind": "delta", "verdict": ("good" if wr_d > 0 else "bad") if wr_m else None,
                         "tooltip": delta_tip}
                        if wr_d is not None
                        else {"text": "n<5", "kind": "cc", "tooltip": "Requires 5+ closed deals in both windows"}
                    ),
                    vol_cell,
                    {"text": _avg_deal_text(r), "kind": "plain"},
                    {"text": _cycle_text(r), "kind": "plain"},
                ],
            })
        mom_sc_group_count = len(mom_sc_rows)
        if mom_sc_rows and overall_closed_cnt > 0:
            tot_wr_cell = (
                {"text": fmt.pct(ov_rate), "kind": "plain"}
                if (ov_rate is not None and not ov_low)
                else (
                    {"text": f"{fmt.pct(ov_rate)} (n={ov_n})", "kind": "cc", "tooltip": f"Low sample (n={ov_n}); canonical rates require 5+ closed deals"}
                    if ov_rate is not None
                    else {"text": "n<2" if ov_n < 2 else "n<5", "kind": "cc"}
                )
            )
            ov_q_tip = " · ".join(
                f"{q['quarter']}{' QTD' if q.get('quarter_to_date') else ''}: {fmt.pct(q[wr_key]) if q.get(wr_key) is not None else 'n<5'}"
                for q in q_specs
            ) if q_specs else ""
            tot_delta_tip = f"{rec_lbl}: {fmt.pct(ov_rec)} vs {pri_lbl}: {fmt.pct(ov_pri)}"
            if ov_q_tip:
                tot_delta_tip = f"{tot_delta_tip}\n{ov_q_tip}"
            tot_delta_cell = (
                {"text": fmt.pts(ov_delta), "kind": "delta", "verdict": ("good" if ov_delta > 0 else "bad") if ov_mat else None,
                 "tooltip": tot_delta_tip}
                if ov_delta is not None
                else {"text": "n<5", "kind": "cc", "tooltip": "Requires 5+ closed deals in both windows"}
            )
            if by_dollars:
                tot_vol_cell = (
                    {"text": fmt.money(overall_won_amt), "sub": f"/ {fmt.money(overall_closed_amt)}", "kind": "plain"}
                    if (overall_won_amt is not None and overall_closed_amt is not None)
                    else {"text": fmt.money(overall_won_amt) if overall_won_amt is not None else "—", "kind": "plain"}
                )
            else:
                tot_vol_cell = (
                    {"text": fmt.money(overall_won_amt), "sub": "(100.0%)" if overall_won_amt > 0 else "(0.0%)", "kind": "plain"}
                    if overall_won_amt is not None
                    else {"text": "—", "kind": "plain"}
                )
            mom_sc_rows.append({
                "row_id": None,
                "is_total": True,
                "name": "Total",
                "cells": [
                    tot_wr_cell,
                    tot_delta_cell,
                    tot_vol_cell,
                    {"text": _avg_deal_text(overall_obj), "kind": "plain"},
                    {"text": _cycle_text(overall_obj), "kind": "plain"},
                ],
            })

        prov_prefix = f"Won {currency_sym} ÷ closed {currency_sym} · " if by_dollars else ""
        if by_dollars and overall_closed_amt is not None:
            prov_text = f"{prov_prefix}{pri_lbl} vs {rec_lbl} · {fmt.money(overall_closed_amt)} closed"
        else:
            prov_text = f"{prov_prefix}{pri_lbl} vs {rec_lbl} · {card_provenance}"
        return {
            "label": currency_sym if by_dollars else "Deals",
            "headline": mom_headline,
            "support": mom_support,
            "provenance": prov_text,
            "charts": [{
                "width": width,
                "height": bottom + 8,
                "svg_class": "fo-chart",
                "shapes": mom_shapes,
                "note": mom_note,
                "empty": chart_empty,
            }],
            "scorecard": {
                "columns": [
                    {"label": title.lower(), "numeric": False},
                    {"label": f"{currency_sym} win rate" if by_dollars else "win rate", "numeric": True},
                    {"label": f"vs {short_base}", "numeric": True},
                    {"label": f"won / closed {currency_sym}" if by_dollars else "won", "numeric": True},
                    {"label": "avg deal", "numeric": True},
                    {"label": "median cycle", "numeric": True},
                ],
                "rows": mom_sc_rows,
                **({"note": f"Showing top {mom_sc_group_count} of {len(unit_indexed)} groups."} if len(unit_indexed) > mom_sc_group_count else {}),
            },
        }

    mom_deals = _build_momentum_unit(False)
    mom_dollars = _build_momentum_unit(True)
    momentum_lens = {
        "id": "momentum",
        "label": "win rate & momentum",
        "default_unit": "deals",
        "units": {"dollars": mom_dollars, "deals": mom_deals},
        **{k: mom_deals[k] for k in ("headline", "support", "provenance", "charts", "scorecard")},
    }

    # --- 2. QUARTERLY MIX LENS (100% stacked bars: $ revenue share vs Deal win-count share) ---
    def _build_mix_unit(by_dollars):
        shift_key = "mix_shift_pts" if by_dollars else "count_mix_shift_pts"
        shift_mat_key = "mix_shift_material" if by_dollars else "count_mix_shift_material"
        rec_sh_key = "recent_share_pct" if by_dollars else "recent_count_share_pct"
        pri_sh_key = "prior_share_pct" if by_dollars else "prior_count_share_pct"
        q_sh_key = "share_pct" if by_dollars else "count_share_pct"

        def _row_metric(r):
            return (to_decimal(r.get("won_amount")) or Decimal(0)) if by_dollars else Decimal(int(r.get("won_count") or 0))

        def _row_share(r):
            return to_decimal(r.get("share_of_won_pct")) if by_dollars else _row_cnt_share(r)

        def _q_total(q):
            return (to_decimal(q.get("won_amount")) or Decimal(0)) if by_dollars else Decimal(int(q.get("won_count") or 0))

        def _q_seg_stats(row_obj, qi):
            q_arr = row_obj.get("quarterly") or []
            qr = q_arr[qi] if qi < len(q_arr) else None
            if not qr:
                return 0.0, Decimal(0)
            if by_dollars:
                if qr.get("share_pct") is None:
                    return 0.0, Decimal(0)
                return max(0.0, float(qr["share_pct"])), (to_decimal(qr.get("won_amount")) or Decimal(0))
            cnt_v = Decimal(int(qr.get("won_count") or 0))
            if qr.get("count_share_pct") is not None:
                return max(0.0, float(qr["count_share_pct"])), cnt_v
            qt = _q_total(q_specs[qi]) if qi < len(q_specs) else Decimal(0)
            pct_v = float(cnt_v / qt * Decimal(100)) if qt > 0 else 0.0
            return max(0.0, pct_v), cnt_v

        def _fmt_vol(val, *, exact=False):
            if by_dollars:
                return fmt.money(val, exact=exact)
            n = int(round(float(val)))
            return f"{n:,} {'win' if n == 1 else 'wins'}"

        unit_sorted = (
            sorted(indexed, key=lambda item: _band_order(item[1]["value"]))
            if dimension in ORDINAL_DIMENSIONS and len(indexed) <= 7
            else sorted(indexed, key=lambda item: (item[1]["value"] == "(missing)", -_row_metric(item[1]), -int(item[1].get("won_count") or 0), item[1]["value"]))
        )
        leaders = sorted(
            [(i, r) for i, r in indexed if r["value"] != "(missing)" and _row_metric(r) > 0],
            key=lambda item: (-_row_metric(item[1]), item[1]["value"]),
        )
        top_seg = leaders[0][1] if leaders else None
        gainers = sorted(
            [r for _, r in non_missing if r.get(shift_mat_key) and (to_decimal(r.get(shift_key)) or 0) > 0],
            key=lambda r: -(to_decimal(r[shift_key]) or Decimal(0)),
        )
        losers = sorted(
            [r for _, r in non_missing if r.get(shift_mat_key) and (to_decimal(r.get(shift_key)) or 0) < 0],
            key=lambda r: (to_decimal(r[shift_key]) or Decimal(0)),
        )
        gainer = gainers[0] if gainers else None
        loser = losers[0] if losers else None

        overall_tot = overall_won_amt if by_dollars else Decimal(overall_won_cnt)
        top2_pct = None
        if len(leaders) >= 2 and overall_tot and overall_tot > 0:
            top2_pct = (_row_metric(leaders[0][1]) + _row_metric(leaders[1][1])) / overall_tot * Decimal(100)

        mix_noun = "revenue" if by_dollars else "won deals"
        mix_subj = "Revenue mix" if by_dollars else "Win volume"
        conc_read = ""
        if top2_pct is not None:
            if top2_pct >= Decimal("50"):
                conc_read = f"top 2 carry {fmt.pct(top2_pct)} of {mix_noun} (high concentration)"
            elif top2_pct <= Decimal("25"):
                conc_read = f"top 2 hold just {fmt.pct(top2_pct)} (broadly diversified mix)"
            else:
                conc_read = f"top 2 drive {fmt.pct(top2_pct)} of {mix_noun}"

        if gainer is not None:
            g_raw = _win_display_name(dimension, gainer["value"], owner_labels)
            g_name, g_full = _headline_name(g_raw, 24), _headline_name(g_raw, 34)
            mix_headline = _fit_headline([
                f"{mix_subj} is rotating into {g_name} ({fmt.pts(gainer[shift_key])}).",
                f"{mix_subj} shifted to {g_name} ({fmt.pts(gainer[shift_key])}).",
            ])
            if loser is not None:
                l_full = _headline_name(_win_display_name(dimension, loser["value"], owner_labels), 34)
                mix_support = f"Gaining share as {l_full} slipped {fmt.pts(loser[shift_key])} vs {short_base}" + (f"; {conc_read}." if conc_read else ".")
            else:
                g_sh_v = _row_share(gainer)
                g_sh = fmt.pct(g_sh_v) if g_sh_v is not None else "more"
                mix_support = f"{g_full} now drives {g_sh} of {mix_noun}" + (f"; {conc_read}." if conc_read else ".")
        elif top_seg is not None and _row_share(top_seg) is not None:
            t_sh = _row_share(top_seg)
            t_raw = _win_display_name(dimension, top_seg["value"], owner_labels)
            t_name, t_full = _headline_name(t_raw, 24), _headline_name(t_raw, 34)
            if loser is not None and loser is not top_seg:
                l_raw = _win_display_name(dimension, loser["value"], owner_labels)
                l_name, l_full = _headline_name(l_raw, 16), _headline_name(l_raw, 30)
                mix_headline = _fit_headline([
                    f"{t_name} leads {mix_noun} ({fmt.pct(t_sh)}) as {l_name} lost share.",
                    f"{t_name} leads at {fmt.pct(t_sh)}; {l_name} slipped.",
                ])
                mix_support = f"{l_full} dropped {fmt.pts(loser[shift_key])} vs {short_base}" + (f"; {conc_read}." if conc_read else ".")
            else:
                if top2_pct is not None and top2_pct >= Decimal("50"):
                    mix_headline = _fit_headline([
                        f"{'Revenue' if by_dollars else 'Win volume'} stays concentrated in {t_name} ({fmt.pct(t_sh)}).",
                        f"{t_name} drives {fmt.pct(t_sh)} of {mix_noun}.",
                    ])
                else:
                    mix_headline = _fit_headline([
                        f"{'Won revenue' if by_dollars else 'Win volume'} stays broadly spread; {t_name} leads at {fmt.pct(t_sh)}.",
                        f"{t_name} leads a spread mix ({fmt.pct(t_sh)}).",
                    ])
                avg_txt = f" averaging {fmt.money(top_seg['average_deal_size'])}" if top_seg.get("average_deal_size") is not None else ""
                mix_support = (
                    f"{t_full} closed {top_seg['won_count']} {'win' if top_seg['won_count'] == 1 else 'wins'}{avg_txt}"
                    + (f"; {conc_read} with steady share vs {short_base}." if conc_read else f" with no material mix shift vs {short_base}.")
                )
        else:
            mix_headline = "No won deal amounts to compare revenue mix." if by_dollars else "No closed-won deals to compare volume mix."
            mix_support = ""

        pop_qs = [qi for qi, q in enumerate(q_specs) if _q_total(q) > 0]
        if len(pop_qs) >= 2 and leaders:
            has_miss_vol = any(r["value"] == "(missing)" and _row_metric(r) > 0 for _, r in indexed)
            if dimension in ORDINAL_DIMENSIONS and len(leaders) <= 5 and not has_miss_vol:
                named_segs = sorted(leaders, key=lambda item: _band_order(item[1]["value"]), reverse=True)
                need_other = any(sum(_q_seg_stats(r, qi)[0] for _, r in named_segs) < 99.4 for qi in pop_qs)
                if need_other and len(named_segs) > 4:
                    named_segs = named_segs[:4]
            elif len(leaders) <= 5 and not has_miss_vol:
                named_segs = leaders
                need_other = any(sum(_q_seg_stats(r, qi)[0] for _, r in named_segs) < 99.4 for qi in pop_qs)
                if need_other and len(named_segs) > 4:
                    named_segs = leaders[:4]
            else:
                named_segs = leaders[:4]
                need_other = any(sum(_q_seg_stats(r, qi)[0] for _, r in named_segs) < 99.4 for qi in pop_qs)

            named_styles = [
                ({"class": "bar-ink"}, {"class": "t-surface"}),
                ({"class": "heat-4"}, {"class": "t-surface"}),
                ({"class": "heat-3"}, {"class": "t-surface"}),
                ({"class": "heat-1"}, {"class": "t-ink"}),
                ({"fill": "var(--grid)", "stroke": "var(--line)", "stroke-width": 1}, {"fill": "var(--muted)"}),
            ]
            other_style = ({"fill": "var(--grid)", "stroke": "var(--line)", "stroke-width": 1}, {"fill": "var(--muted)"})

            legend_entries = []
            for idx_s, (_, r) in enumerate(named_segs):
                raw_lbl = _win_display_name(dimension, r["value"], owner_labels)
                legend_entries.append((_headline_name(raw_lbl, 24), raw_lbl, named_styles[idx_s][0], named_styles[idx_s][1], r))
            if need_other:
                legend_entries.append(("Other", "Other", other_style[0], other_style[1], None))

            left_x, right_x = 44, 648
            mix_shapes = []
            lx, ly = left_x, 6
            for short_lbl, _, swatch_attrs, _, _ in legend_entries:
                item_w = 14 + ceil(len(short_lbl) * 6.5) + 16
                if lx > left_x and lx + item_w > right_x:
                    lx = left_x
                    ly += 18
                mix_shapes.append(primitive("rect", x=lx, y=ly, width=10, height=10, rx=2, **swatch_attrs))
                mix_shapes.append(primitive("text", text=short_lbl, x=lx + 15, y=ly + 9, **{"class": "t-ink", "font-size": 11}))
                lx += item_w

            top_y = ly + 40
            plot_h = 168.0
            bot_y = top_y + plot_h
            chart_h = int(bot_y + 28)

            def sy(pct_val):
                return round(bot_y - (float(pct_val) / 100.0) * plot_h, 1)

            for tick in (0, 50, 100):
                ty = sy(tick)
                mix_shapes.append(primitive("line", x1=left_x, x2=right_x, y1=ty, y2=ty, **{"class": "base" if tick == 0 else "grid"}))
                mix_shapes.append(caption(f"{tick}%", left_x - 8, round(ty + 4, 1), anchor="end"))

            first_pop = pop_qs[0]
            shown_qs = [(qi, q_specs[qi]) for qi in range(first_pop, len(q_specs))]
            q_count = len(shown_qs)
            slot_w = (right_x - left_x) / max(1, q_count)
            bar_w = round(min(84.0, slot_w * 0.52), 1)

            for slot_idx, (qi, q) in enumerate(shown_qs):
                cx = round(left_x + (slot_idx + 0.5) * slot_w, 1)
                bx = round(cx - bar_w / 2.0, 1)
                q_tot = _q_total(q)
                q_lbl = f"{q['quarter']} QTD" if q.get("quarter_to_date") else q["quarter"]
                mix_shapes.append(caption(q_lbl, cx, round(bot_y + 18, 1), anchor="middle"))

                q_hdr = f"{q_lbl} · {fmt.money(q_tot)} won" if by_dollars else f"{q_lbl} · {_fmt_vol(q_tot)}"
                q_lines = [q_hdr]
                if q_tot > 0:
                    mix_shapes.append(caption(_fmt_vol(q_tot), cx, round(top_y - 8, 1), anchor="middle", size=11))
                    slices = []
                    sum_pct, sum_val = 0.0, Decimal(0)
                    for short_lbl, full_lbl, rect_attrs, txt_attrs, row_obj in legend_entries:
                        if row_obj is not None:
                            pct_v, val_v = _q_seg_stats(row_obj, qi)
                            sum_pct += pct_v
                            sum_val += val_v
                        else:
                            pct_v = max(0.0, 100.0 - sum_pct)
                            val_v = max(Decimal(0), q_tot - sum_val)
                        if pct_v > 0.05:
                            slices.append((short_lbl, full_lbl, rect_attrs, txt_attrs, pct_v, val_v))

                    tot_pct = sum(s[4] for s in slices) or 100.0
                    cum_pct = 0.0
                    for s_idx, (_, full_lbl, rect_attrs, txt_attrs, pct_v, val_v) in enumerate(slices):
                        norm_pct = (pct_v / tot_pct) * 100.0
                        is_top_slice = s_idx == len(slices) - 1
                        seg_bot = sy(cum_pct)
                        next_cum = 100.0 if is_top_slice else min(100.0, cum_pct + norm_pct)
                        seg_top = sy(next_cum)
                        gap = 1.0 if not is_top_slice else 0.0
                        raw_h = seg_bot - seg_top - gap
                        seg_h = round(max(1.0, raw_h), 1)
                        rect_y = round(seg_top + (gap if raw_h >= 1.0 else 0.0), 1)
                        mix_shapes.append(primitive("rect", x=bx, y=rect_y, width=bar_w, height=seg_h, rx=1, **rect_attrs))
                        if seg_h >= 18.0:
                            mix_shapes.append(primitive(
                                "text", text=f"{pct_v:.0f}%", x=cx, y=round(rect_y + seg_h / 2.0 + 4.0, 1),
                                **{**txt_attrs, "text-anchor": "middle", "font-size": 11},
                            ))
                        cum_pct = next_cum
                        q_lines.append(f"{full_lbl}: {fmt.pct(pct_v)} ({_fmt_vol(val_v)})")
                else:
                    mix_shapes.append(caption(_fmt_vol(0), cx, round(top_y - 8, 1), anchor="middle", size=11))
                    q_lines.append("No closed-won deals in this quarter.")

                c_left = round(left_x + slot_idx * slot_w, 1)
                mix_shapes.append(column_band(None, "\n".join(q_lines), c_left, round(slot_w, 1), top_y - 4, round(plot_h + 8, 1), cx, round(top_y + 14, 1)))

            basis_word = "won revenue" if by_dollars else "won deals"
            mix_note = (
                f"100% share of quarterly {basis_word} across top {len(named_segs)} {title.lower()} groups plus Other."
                if need_other
                else f"100% share of quarterly {basis_word} by {title.lower()}."
            )
            if first_pop > 0:
                mix_note += f" History starts {q_specs[first_pop]['quarter']}."
            mix_chart = {"width": width, "height": chart_h, "svg_class": "fo-chart", "shapes": mix_shapes, "note": mix_note, "empty": None}
        else:
            shown_mix = unit_sorted[:7]
            m_bot = max(72, top_pad + len(shown_mix) * step)
            mix_shapes = []
            for pos, (index, r) in enumerate(shown_mix):
                y = top_pad + pos * step
                r_name = _win_display_name(dimension, r["value"], owner_labels)
                sh = _row_share(r)
                val_v = _row_metric(r)
                tip = f"{r_name}\n{_fmt_vol(val_v)} ({fmt.pct(sh) if sh is not None else '—'}) · {r['won_count']} won / {r['closed_count']} closed"
                mix_shapes.append(primitive("text", text=text_label(r_name, 14 if dimension in ORDINAL_DIMENSIONS else 21), x=0, y=y + 12, **{"class": "t-ink"}))
                is_top = top_seg is not None and r is top_seg
                if sh is not None and sh > 0:
                    bw = round(min(100.0, float(sh)) / 100.0 * bar_max_w, 1)
                    mix_shapes.append(primitive("rect", x=bar_left, y=y, width=bw, height=16, rx=2, **{"class": "bar-ink" if is_top else "bar"}))
                    mix_shapes.append(primitive("text", text=fmt.pct(sh), x=round(bar_left + bw + 7, 1), y=y + 12, **{"class": "t-ink"}))
                else:
                    mix_shapes.append(caption("0.0%" if sh == 0 else "—", bar_left + 4, y + 12))
                mix_shapes.append(caption(_fmt_vol(val_v) if val_v is not None else "—", width, y + 12, anchor="end"))
                mix_shapes.append(row_band(index, tip, width, y - 6, step - 2))
            mix_chart = {
                "width": width, "height": m_bot + 8, "svg_class": "fo-chart", "shapes": mix_shapes,
                "note": f"Share of trailing {'won revenue' if by_dollars else 'won deals'} (2+ populated quarters unlock 100% stacked quarterly bars).",
                "empty": ("No won revenue in this breakdown." if by_dollars else "No won deals in this breakdown.") if not shown_mix else None,
            }

        mix_sc_rows = []
        for idx, r in unit_sorted[:10]:
            r_name = _win_display_name(dimension, r["value"], owner_labels)
            sh_pct = _row_share(r)
            m_shift = to_decimal(r.get(shift_key))
            m_mat = bool(r.get(shift_mat_key))
            q_list = r.get("quarterly") or []
            q_vals = [_q_seg_stats(r, qi)[0] if (qi < len(q_specs) and _q_total(q_specs[qi]) > 0) else None for qi in range(len(q_list))]
            q_tip = " · ".join(
                f"{q['quarter']}{' QTD' if q.get('quarter_to_date') else ''}: {fmt.pct(q[q_sh_key]) if q.get(q_sh_key) is not None else (fmt.pct(q_vals[qi]) if q_vals[qi] is not None else '—')}"
                for qi, q in enumerate(q_list)
            ) if q_list else ""
            mix_delta_tip = f"{rec_lbl}: {fmt.pct(r.get(rec_sh_key))} vs {pri_lbl}: {fmt.pct(r.get(pri_sh_key))}"
            if q_tip:
                mix_delta_tip = f"{mix_delta_tip}\n{q_tip}"
            vol_cell = (
                fmt.money(to_decimal(r.get("won_amount")), exact=True) if r.get("won_amount") is not None else "—"
            ) if by_dollars else f"{int(r.get('won_count') or 0):,}"
            mix_sc_rows.append({
                "row_id": str(idx),
                "open_ids": [str(oid) for oid in (r.get("open_deal_ids") or [])],
                "name": r_name,
                "cells": [
                    {"text": vol_cell, "kind": "plain"},
                    {"text": fmt.pct(sh_pct) if sh_pct is not None else "—", "kind": "plain"},
                    (
                        {"text": fmt.pts(m_shift), "kind": "delta", "verdict": ("good" if m_shift > 0 else "bad") if m_mat else None,
                         "tooltip": mix_delta_tip}
                        if m_shift is not None
                        else {"text": "n<5", "kind": "cc", "tooltip": "Requires 5+ overall wins in both windows"}
                    ),
                    {"text": _avg_deal_text(r), "kind": "plain"},
                    {"text": _cycle_text(r), "kind": "plain"},
                ],
            })
        if overall_tot is not None and overall_tot > 0 and mix_sc_rows:
            tot_cell = fmt.money(overall_tot, exact=True) if by_dollars else f"{int(overall_tot):,}"
            mix_sc_rows.append({
                "row_id": None, "is_total": True, "name": "Total",
                "cells": [
                    {"text": tot_cell, "kind": "plain"},
                    {"text": "100.0%", "kind": "plain"},
                    {"text": "", "kind": "plain"},
                    {"text": _avg_deal_text(overall_obj), "kind": "plain"},
                    {"text": _cycle_text(overall_obj), "kind": "plain"},
                ],
            })

        return {
            "label": currency_sym if by_dollars else "Deals",
            "headline": mix_headline,
            "support": mix_support,
            "provenance": f"{'Won revenue share' if by_dollars else 'Won deal share'} · {card_provenance}",
            "charts": [mix_chart],
            "scorecard": {
                "columns": [
                    {"label": title.lower(), "numeric": False},
                    {"label": "won revenue" if by_dollars else "won deals", "numeric": True},
                    {"label": "4q share" if by_dollars else "4q deal share", "numeric": True},
                    {"label": f"mix vs {short_base}", "numeric": True},
                    {"label": "avg deal", "numeric": True},
                    {"label": "median cycle", "numeric": True},
                ],
                "rows": mix_sc_rows,
            },
        }

    mix_dollars = _build_mix_unit(True)
    mix_deals = _build_mix_unit(False)
    mix_lens = {
        "id": "mix",
        "label": "quarterly mix",
        "default_unit": "dollars",
        "units": {"dollars": mix_dollars, "deals": mix_deals},
        **{k: mix_dollars[k] for k in ("headline", "support", "provenance", "charts", "scorecard")},
    }

    # --- 3. FORWARD PIPELINE ALIGNMENT LENS ($ share vs Deal-count share) ---
    open_only_dim = [r for r in (open_pipe.get("open_only_rows") or []) if r.get("dimension") == dimension]
    base_combined_align = [
        *[(str(i), r, False) for i, r in indexed],
        *[(None, {
            "dimension": dimension,
            "value": o["value"],
            "won_count": 0,
            "closed_count": 0,
            "won_amount": Decimal(0),
            "share_of_won_pct": Decimal(0) if overall_won_amt else None,
            "share_of_won_count_pct": Decimal(0) if overall_won_cnt else None,
            "win_rate_pct": None,
            "open_count": o["open_count"],
            "open_priced_count": o["open_priced_count"],
            "open_amount": o["open_amount"],
            "open_share_pct": o["open_share_pct"],
            "open_count_share_pct": o.get("open_count_share_pct"),
            "open_vs_won_share_pts": o["open_share_pct"] if (o.get("open_share_pct") is not None and overall_won_amt) else None,
            "open_vs_won_count_share_pts": o.get("open_count_share_pct") if (o.get("open_count_share_pct") is not None and overall_won_cnt) else None,
            "open_alignment": "insufficient_sample",
            "open_count_alignment": "insufficient_sample",
            "open_deal_ids": o.get("open_deal_ids") or [],
        }, True) for o in open_only_dim],
    ]

    def _build_alignment_unit(by_dollars):
        def _o_sh(r):
            return to_decimal(r.get("open_share_pct")) if by_dollars else _open_cnt_share(r)

        def _w_sh(r):
            return to_decimal(r.get("share_of_won_pct")) if by_dollars else _row_cnt_share(r)

        def _gap(r):
            g = to_decimal(r.get("open_vs_won_share_pts" if by_dollars else "open_vs_won_count_share_pts"))
            if g is not None:
                return g
            os_, ws_ = _o_sh(r), _w_sh(r)
            return (os_ - ws_) if (os_ is not None and ws_ is not None) else None

        def _sig(r):
            return str(r.get("open_alignment" if by_dollars else "open_count_alignment") or "insufficient_sample")

        combined = list(base_combined_align)
        if dimension in ORDINAL_DIMENSIONS and len(combined) <= 7:
            combined.sort(key=lambda item: _band_order(item[1]["value"]))
        else:
            combined.sort(key=lambda item: (
                item[1]["value"] == "(missing)",
                -max(float(_o_sh(item[1]) or 0), float(_w_sh(item[1]) or 0)),
                -(float(to_decimal(item[1].get("open_amount")) or 0) if by_dollars else float(item[1].get("open_count") or 0)),
                str(item[1]["value"]),
            ))

        non_miss_align = [r for _, r, _ in combined if r["value"] != "(missing)"]
        over_indexed = sorted([r for r in non_miss_align if _sig(r) == "over_indexed"], key=lambda r: -(_o_sh(r) or Decimal(0)))
        under_fed = sorted([r for r in non_miss_align if _sig(r) == "under_fed"], key=lambda r: -(to_decimal(r.get("win_rate_pct")) or Decimal(0)))
        sweet_spots = sorted([r for r in non_miss_align if _sig(r) == "sweet_spot"], key=lambda r: -(_o_sh(r) or Decimal(0)))
        top_open = next((r for r in non_miss_align if ((to_decimal(r.get("open_amount")) or 0) > 0 if by_dollars else int(r.get("open_count") or 0) > 0)), None)

        has_open_data = (open_total_cnt > 0 and open_total_amt and open_total_amt > 0) if by_dollars else (open_total_cnt > 0)
        subj_open = "Open pipeline" if by_dollars else "Open deal volume"
        unit_words = "open dollars" if by_dollars else "open deals"

        if not has_open_data:
            align_headline = "No priced open pipeline deals to compare yet." if by_dollars else "No open pipeline deals to compare yet."
            align_support = f"Historical benchmarks cover {overall_obj.get('closed_count', 0):,} closed deals, with no {'priced ' if by_dollars else ''}open deals to benchmark."
        elif over_indexed:
            oi = over_indexed[0]
            oi_raw = _win_display_name(dimension, oi["value"], owner_labels)
            oi_n, oi_full = _headline_name(oi_raw, 20), _headline_name(oi_raw, 30)
            align_headline = _fit_headline([
                f"{subj_open} is over-allocated to lower-converting {oi_n}.",
                f"Pipeline leans too heavily into {oi_n} ({fmt.pct(oi['win_rate_pct'])} win).",
            ])
            if under_fed:
                uf = under_fed[0]
                uf_full = _headline_name(_win_display_name(dimension, uf["value"], owner_labels), 30)
                align_support = (
                    f"{oi_full} holds {fmt.pct(_o_sh(oi))} of {unit_words} ({fmt.pct(oi['win_rate_pct'])} win rate), "
                    f"while {fmt.pct(uf['win_rate_pct'])}-converting {uf_full} sits at just {fmt.pct(_o_sh(uf))}."
                )
            else:
                amt_or_cnt = fmt.money(oi.get("open_amount")) if by_dollars else f"{int(oi.get('open_count') or 0):,} deals"
                align_support = (
                    f"{oi_full} holds {fmt.pct(_o_sh(oi))} of {unit_words} ({amt_or_cnt}) "
                    f"at {fmt.pct(oi['win_rate_pct'])} vs {fmt.pct(overall_wr)} overall, risking lower conversion."
                )
        elif under_fed:
            uf = under_fed[0]
            uf_raw = _win_display_name(dimension, uf["value"], owner_labels)
            uf_n, uf_full = _headline_name(uf_raw, 20), _headline_name(uf_raw, 30)
            align_headline = _fit_headline([
                f"High-converting {uf_n} is under-fed in {unit_words}.",
                f"{uf_n} wins {fmt.pct(uf['win_rate_pct'])} but holds little open pipeline.",
            ])
            won_noun = "4Q revenue" if by_dollars else "4Q wins"
            align_support = (
                f"Wins {fmt.pct(uf['win_rate_pct'])} and brought {fmt.pct(_w_sh(uf))} of {won_noun}, "
                f"yet holds only {fmt.pct(_o_sh(uf))} of {unit_words}; highest-leverage segment to fill."
            )
        elif sweet_spots:
            sw = sweet_spots[0]
            sw_raw = _win_display_name(dimension, sw["value"], owner_labels)
            sw_n, sw_full = _headline_name(sw_raw, 20), _headline_name(sw_raw, 30)
            align_headline = _fit_headline([
                f"{subj_open} backs top-converting {sw_n}.",
                f"Pipeline aligns well with {sw_n} ({fmt.pct(sw['win_rate_pct'])} win).",
            ])
            align_support = (
                f"{sw_full} holds {fmt.pct(_o_sh(sw))} of {unit_words} alongside a {fmt.pct(sw['win_rate_pct'])} win rate, "
                "supporting strong conversion efficiency."
            )
        elif top_open is not None:
            to_full = _headline_name(_win_display_name(dimension, top_open["value"], owner_labels), 30)
            align_headline = f"{subj_open} tracks historical {'revenue' if by_dollars else 'win'} mix cleanly."
            top_vol = fmt.money(top_open.get("open_amount")) if by_dollars else f"{int(top_open.get('open_count') or 0):,} deals"
            align_support = f"{to_full} leads open inventory at {fmt.pct(_o_sh(top_open))} ({top_vol}) with no major conversion mismatch."
        else:
            align_headline = "Open pipeline has no populated values here."
            align_support = f"{fmt.money(open_total_amt) if by_dollars else f'{open_total_cnt:,} deals'} open lacks {title.lower()} values to benchmark."

        shown_align = combined[:7]
        a_step = 36
        a_bot = max(76, top_pad + len(shown_align) * a_step)
        align_shapes = []
        if has_open_data and shown_align:
            max_sh = max([25.0] + [float(val) for _, r, _ in shown_align for val in (_o_sh(r), _w_sh(r)) if val is not None])
            sh_top = min(100.0, float(ceil(max_sh / 20.0) * 20.0))
            align_shapes += [
                primitive("rect", x=bar_left, y=6, width=10, height=6, rx=1, **{"class": "bar-ink"}),
                caption(f"open {currency_sym} %" if by_dollars else "open deals %", bar_left + 14, 12),
                primitive("rect", x=bar_left + (82 if by_dollars else 98), y=6, width=10, height=6, rx=1, **{"class": "bar"}),
                caption(f"4Q won {currency_sym} %" if by_dollars else "4Q wins %", bar_left + (96 if by_dollars else 112), 12),
                caption("open / won", delta_col_x, 12, anchor="end"),
                caption("win rate", width, 12, anchor="end"),
            ]
            for pos, (row_id_str, r, _) in enumerate(shown_align):
                y = top_pad + pos * a_step
                r_name = _win_display_name(dimension, r["value"], owner_labels)
                o_sh, w_sh = _o_sh(r), _w_sh(r)
                wr_v = to_decimal(r.get("win_rate_pct"))
                sig = _sig(r)
                align_shapes.append(primitive("text", text=text_label(r_name, 14 if dimension in ORDINAL_DIMENSIONS else 21), x=0, y=y + 13, **{"class": "t-ink"}))
                if o_sh is not None and o_sh > 0:
                    ow = round(min(sh_top, float(o_sh)) / sh_top * bar_max_w, 1)
                    align_shapes.append(primitive("rect", x=bar_left, y=y, width=ow, height=7, rx=1.5, **{"class": "bar-ink"}))
                if w_sh is not None and w_sh > 0:
                    ww = round(min(sh_top, float(w_sh)) / sh_top * bar_max_w, 1)
                    align_shapes.append(primitive("rect", x=bar_left, y=y + 9, width=ww, height=6, rx=1.5, **{"class": "bar"}))
                pair_txt = f"{fmt.pct(o_sh) if o_sh is not None else '—'} / {fmt.pct(w_sh) if w_sh is not None else '—'}"
                align_shapes.append(caption(pair_txt, delta_col_x, y + 13, anchor="end"))
                wr_cls = "t-good" if sig == "sweet_spot" else ("t-bad" if sig == "over_indexed" else "t-ink")
                if wr_v is not None:
                    align_shapes.append(primitive("text", text=fmt.pct(wr_v), x=width, y=y + 13, **{"class": wr_cls, "text-anchor": "end"}))
                else:
                    align_shapes.append(caption("n<5", width, y + 13, anchor="end"))
                if by_dollars:
                    tip = (
                        f"{r_name}\n"
                        f"Open: {fmt.money(r.get('open_amount'))} ({fmt.pct(o_sh) if o_sh is not None else '—'} · {r.get('open_count', 0)} deals)\n"
                        f"4Q won: {fmt.money(r.get('won_amount'))} ({fmt.pct(w_sh) if w_sh is not None else '—'}) · Win rate: {fmt.pct(wr_v) if wr_v is not None else 'n<5'}"
                    )
                else:
                    tip = (
                        f"{r_name}\n"
                        f"Open: {r.get('open_count', 0)} deals ({fmt.pct(o_sh) if o_sh is not None else '—'} · {fmt.money(r.get('open_amount'))})\n"
                        f"4Q won: {r.get('won_count', 0)} wins ({fmt.pct(w_sh) if w_sh is not None else '—'}) · Win rate: {fmt.pct(wr_v) if wr_v is not None else 'n<5'}"
                    )
                bound_id = int(row_id_str) if row_id_str is not None else None
                align_shapes.append(row_band(bound_id, tip, width, y - 5, a_step - 2))
            align_empty = None
        else:
            align_empty = "No priced open pipeline deals in this snapshot." if by_dollars else "No open pipeline deals in this snapshot."

        align_sc_rows = []
        for row_id_str, r, _ in combined[:10]:
            r_name = _win_display_name(dimension, r["value"], owner_labels)
            o_amt = to_decimal(r.get("open_amount"))
            o_cnt = int(r.get("open_count") or 0)
            o_sh, w_sh, gap = _o_sh(r), _w_sh(r), _gap(r)
            wr_v = to_decimal(r.get("win_rate_pct"))
            sig = _sig(r)
            sig_lbl, sig_verd = ALIGNMENT_META.get(sig, ("Aligned", None))
            open_cell = (
                {"text": fmt.money(o_amt) if o_amt is not None else "—", "sub": f"({o_cnt})", "kind": "plain"}
                if by_dollars
                else {"text": f"{o_cnt:,}", "kind": "plain"}
            )
            gap_verd = "good" if sig == "sweet_spot" else ("bad" if sig in {"over_indexed", "under_fed"} else None)
            align_sc_rows.append({
                "row_id": row_id_str,
                "open_ids": [str(oid) for oid in (r.get("open_deal_ids") or [])],
                "name": r_name,
                "cells": [
                    open_cell,
                    {"text": fmt.pct(o_sh) if o_sh is not None else "—", "kind": "plain"},
                    {"text": fmt.pct(w_sh) if w_sh is not None else "—", "kind": "plain"},
                    {"text": fmt.pts(gap), "kind": "delta", "verdict": gap_verd} if gap is not None else {"text": "—", "kind": "plain"},
                    {"text": fmt.pct(wr_v), "kind": "plain"} if wr_v is not None else {"text": "n<5", "kind": "cc"},
                    (
                        {"text": sig_lbl, "kind": "status", "verdict": sig_verd}
                        if sig_verd is not None
                        else {"text": sig_lbl, "kind": "cc" if sig == "insufficient_sample" else "plain"}
                    ),
                ],
            })
        if has_open_data and align_sc_rows:
            tot_open_cell = (
                {"text": fmt.money(open_total_amt, exact=True), "sub": f"({open_total_cnt})", "kind": "plain"}
                if by_dollars
                else {"text": f"{open_total_cnt:,}", "kind": "plain"}
            )
            has_won_tot = bool(overall_won_amt and overall_won_amt > 0) if by_dollars else (overall_won_cnt > 0)
            align_sc_rows.append({
                "row_id": None, "is_total": True, "name": "Total open",
                "cells": [
                    tot_open_cell,
                    {"text": "100.0%", "kind": "plain"},
                    {"text": "100.0%" if has_won_tot else "—", "kind": "plain"},
                    {"text": "", "kind": "plain"},
                    {"text": fmt.pct(overall_wr) if overall_wr is not None else "n<5", "kind": "plain"},
                    {"text": "", "kind": "plain"},
                ],
            })

        align_note_parts = []
        if by_dollars and open_missing > 0:
            align_note_parts.append(f"{open_missing} open {'deal' if open_missing == 1 else 'deals'} missing amount excluded from share.")
        if len(combined) > 10:
            align_note_parts.append(f"Showing top 10 of {len(combined)} groups.")

        return {
            "label": currency_sym if by_dollars else "Deals",
            "headline": align_headline,
            "support": align_support,
            "provenance": f"{open_total_cnt:,} open deals vs {card_provenance}",
            "charts": [{
                "width": width, "height": a_bot + 8, "svg_class": "fo-chart", "shapes": align_shapes,
                "note": (
                    f"Solid bars: current open pipeline {currency_sym} share · ghost bars: trailing 4Q won {currency_sym} share."
                    if by_dollars
                    else "Solid bars: current open deal count share · ghost bars: trailing 4Q won deal share."
                ),
                "empty": align_empty,
            }],
            "scorecard": {
                "columns": [
                    {"label": title.lower(), "numeric": False},
                    {"label": "open (deals)" if by_dollars else "open deals", "numeric": True},
                    {"label": "open share" if by_dollars else "open deal %", "numeric": True},
                    {"label": "4q won share" if by_dollars else "4q win %", "numeric": True},
                    {"label": "open vs won", "numeric": True},
                    {"label": "4q win rate", "numeric": True},
                    {"label": "posture", "numeric": False},
                ],
                "rows": align_sc_rows,
                **({"note": " ".join(align_note_parts)} if align_note_parts else {}),
            },
        }

    align_dollars = _build_alignment_unit(True)
    align_deals = _build_alignment_unit(False)
    alignment_lens = {
        "id": "alignment",
        "label": "pipeline alignment",
        "default_unit": "dollars",
        "units": {"dollars": align_dollars, "deals": align_deals},
        **{k: align_dollars[k] for k in ("headline", "support", "provenance", "charts", "scorecard")},
    }

    return [momentum_lens, mix_lens, alignment_lens]


def win_choice(data, rows, dimension, owner_labels, *, result=None, card_footer="", period_label="Trailing 4Q", card_provenance=None, include_lenses=None):
    """Design-system horizontal win-rate bars matching reference/overview-after.html."""
    indexed = [(i, row) for i, row in enumerate(rows) if row["dimension"] == dimension]
    shown = indexed[:7]
    if dimension in ORDINAL_DIMENSIONS and len(indexed) <= 7:
        shown = sorted(indexed, key=lambda item: _band_order(item[1]["value"]))
    overall, overall_is_low = _effective_win_rate(data.get("overall") or {})
    overall_won_amt = to_decimal(data["overall"].get("won_amount"))
    best = next((row for _, row in indexed if row["win_rate_pct"] is not None and row["value"] != "(missing)"), None)
    best_low = (
        next((row for _, row in indexed if row.get("low_sample_win_rate_pct") is not None and row["value"] != "(missing)"), None)
        if best is None
        else None
    )

    width = 660
    bar_left = 84 if dimension in ORDINAL_DIMENSIONS else 156
    bar_max_w = 550.0 - bar_left if dimension in ORDINAL_DIMENSIONS else 410.0
    step = 32
    top_pad = 30
    bottom = max(72, top_pad + len(shown) * step)
    shapes = []
    any_low_shown = False

    for position, (index, row) in enumerate(shown):
        y = top_pad + position * step
        name = _win_display_name(dimension, row["value"], owner_labels)
        value, val_is_low = _effective_win_rate(row)
        if val_is_low:
            any_low_shown = True
        low_suffix = f" · Low sample (n={row['closed_count']})" if val_is_low else ""
        tip = f"{name} · {fmt.pct(value)} · {row['won_count']} won / {row['closed_count']} closed{low_suffix}"
        shapes.append(primitive("text", text=text_label(name, 14 if dimension in ORDINAL_DIMENSIONS else 22), x=0, y=y + 12, **{"class": "t-ink"}))
        is_best = best is not None and row is best
        if value is not None and value > 0:
            bw = round(min(100.0, float(value)) / 100.0 * bar_max_w, 1)
            shapes.append(primitive("rect", x=bar_left, y=y, width=bw, height=16, rx=2, **{"class": "bar-ink" if is_best else "bar"}))
            lbl = f"{fmt.pct(value)} (n={row['closed_count']})" if val_is_low else fmt.pct(value)
            shapes.append(primitive("text", text=lbl, x=round(bar_left + bw + 8, 1), y=y + 12, **({"fill": "var(--muted)"} if val_is_low else {"class": "t-ink"})))
        elif value is not None:
            lbl = f"0.0% (n={row['closed_count']})" if val_is_low else "0.0%"
            shapes.append(primitive("text", text=lbl, x=bar_left + 4, y=y + 12, **({"fill": "var(--muted)"} if val_is_low else {"class": "t-ink"})))
        else:
            shapes.append(caption("n<2" if int(row.get("closed_count") or 0) < 2 else "n<5", bar_left + 4, y + 12))
        shapes.append(caption(f"{row['closed_count']} closed", width, y + 12, anchor="end"))
        shapes.append(row_band(index, tip, width, y - 6, step - 2))

    if overall is not None and shown:
        ox = round(bar_left + min(100.0, float(overall)) / 100.0 * bar_max_w, 1)
        shapes.append(primitive("line", x1=ox, x2=ox, y1=18, y2=bottom - 2, **{"class": "ref"}))
        ov_lbl = f"overall {fmt.pct(overall)} (low sample)" if overall_is_low else f"overall {fmt.pct(overall)}"
        shapes.append(caption(ov_lbl, ox, 12, anchor="middle"))

    title = DIMENSIONS.get(dimension, group_label(dimension))
    best_name = _win_display_name(dimension, best["value"], owner_labels) if best else None
    short_name = text_label(best_name, 22) if best_name else None
    if best and dimension == "deal_size_band" and str(best_name).startswith("<"):
        headline = f"Deals under {str(best_name)[1:]} win {fmt.pct(best['win_rate_pct'])} of the time."
    elif best:
        headline = f"{short_name} wins {fmt.pct(best['win_rate_pct'])} of closed deals."
    elif best_low is not None:
        bl_name = text_label(_win_display_name(dimension, best_low["value"], owner_labels), 20)
        headline = f"{bl_name} wins {fmt.pct(best_low['low_sample_win_rate_pct'])} (low sample, n={best_low['closed_count']})."
    else:
        headline = f"Too few closed deals to compare {title.lower()}."

    support = ""
    if best and overall is not None:
        support = f"That’s against {fmt.pct(overall)} overall"
        best_amt = to_decimal(best.get("won_amount"))
        if overall_won_amt and overall_won_amt > 0 and best_amt is not None:
            best_share = (best_amt / overall_won_amt) * Decimal(100)
            biggest_rev = max(
                (r for _, r in indexed if r["value"] != "(missing)" and r.get("won_amount") is not None),
                key=lambda r: (to_decimal(r.get("won_amount")) or Decimal(0)),
                default=None,
            )
            if biggest_rev is not None and biggest_rev is not best and biggest_rev.get("win_rate_pct") is not None:
                rev_share = ((to_decimal(biggest_rev["won_amount"]) or Decimal(0)) / overall_won_amt) * Decimal(100)
                rev_name = _win_display_name(dimension, biggest_rev["value"], owner_labels)
                support += (
                    f", but they’re {fmt.pct(best_share)} of won revenue. "
                    f"{rev_name} deals bring {fmt.pct(rev_share)} of it at a {fmt.pct(biggest_rev['win_rate_pct'])} win rate."
                )
            else:
                support += f", representing {fmt.pct(best_share)} of won revenue."
        else:
            support += f", across {data['overall']['closed_count']:,} closed deals."
    elif best_low is not None and overall is not None:
        support = (
            f"Low sample across {data['overall']['closed_count']:,} closed deals "
            f"(overall {fmt.pct(overall)}; canonical rankings require 5+ closed deals per group)."
        )

    coverage = next((f for f in data["field_coverage"] if f["dimension"] == dimension), {})
    if coverage.get("filled_count") == 0:
        headline = f"No recorded {title.lower()} to compare."
        support = f"HubSpot has no {title.lower()} values populated in the last 4 quarters."
    quality = f"{title}: {display(coverage.get('filled_pct'), 'percent')} filled ({coverage.get('status', 'unavailable')})"
    scope = f"{len(indexed)} groups · {data['overall']['closed_count']} closed deals · trailing 4Q"
    note = (f"Top {len(shown)} of {len(indexed)} groups shown. " if len(indexed) > len(shown) else "")
    if any_low_shown or overall_is_low:
        note += f"Overall win rate: {fmt.pct(overall)}. Low sample (n=2–4) shown with caveat; canonical rates require 5+ closed deals."
    else:
        note += f"Overall win rate: {fmt.pct(overall)}. Rates require 5 closed deals."
    base_chart = {
        "width": width,
        "height": bottom + 8,
        "svg_class": "fo-chart",
        "shapes": shapes,
        "note": note,
        "empty": "No groups in this breakdown." if not indexed else None,
    }
    use_lenses = ("trajectory" in data) if include_lenses is None else bool(include_lenses and "trajectory" in data)
    lenses = None
    if use_lenses:
        prov_base = card_provenance or f"{data['overall']['closed_count']:,} closed deals"
        cur_sym = fmt.currency_symbol(_currency_of(result)) if isinstance(result, Mapping) else "$"
        lenses = _build_win_lenses(
            data,
            indexed,
            shown,
            dimension,
            title,
            owner_labels,
            base_headline=headline,
            base_support=support,
            base_chart=base_chart,
            card_provenance=prov_base,
            currency_sym=cur_sym,
        )
        if coverage.get("filled_count") == 0:
            for idx_l in (0, 1):
                lenses[idx_l]["headline"] = headline
                lenses[idx_l]["support"] = support
                for u_obj in (lenses[idx_l].get("units") or {}).values():
                    u_obj["headline"] = headline
                    u_obj["support"] = support
        else:
            headline = lenses[0]["headline"]
            support = lenses[0]["support"]
            base_chart = lenses[0]["charts"][0]

    choice = {
        "id": dimension,
        "label": title,
        "headline": headline,
        "support": support,
        "scope": scope,
        "quality": quality,
        "table_label": f"View {title.lower()} data & source deals · {len(indexed)} {'row' if len(indexed) == 1 else 'rows'}",
        "row_ids": [str(i) for i, _ in indexed],
        "charts": [base_chart],
        **({"lenses": lenses} if lenses is not None else {}),
    }
    if result is not None:
        choice["meta"] = _meta_block(
            result,
            data,
            lineage=card_footer,
            period=period_label,
            caveats=[
                scope,
                quality,
                note,
                "Current owner and company attributes. Select any bar to inspect its contributing deals.",
            ],
        )
    return choice


ORDINAL_DIMENSIONS = frozenset({"deal_size_band", "company_size"})


def _band_order(value):
    """Sort key for banded labels such as <$10k, $10–25k, $100k+ or 1,000+."""
    text = str(value)
    if text == "(missing)":
        return (2, 0.0)
    if text.startswith("<"):
        return (0, -1.0)
    match = re.search(r"([\d,.]+)\s*([kKmM]?)", text)
    if not match:
        return (1, 0.0)
    number = float(match.group(1).replace(",", "")) * {"k": 1e3, "m": 1e6}.get(match.group(2).lower(), 1)
    return (0, number)


def win_rows(data, dimensions):
    return sorted([r for r in data["rows"] if r["dimension"] in dimensions],
                  key=lambda r: (
                      r["dimension"],
                      r["win_rate_pct"] is None,
                      r.get("low_sample_win_rate_pct") is None,
                      -(r["win_rate_pct"] if r["win_rate_pct"] is not None else (r.get("low_sample_win_rate_pct") or 0)),
                      -r["closed_count"],
                      r["value"],
                  ))


def _pacing_voice(aligned, data, result):
    """Analyst headline + strategic support sentence for Bookings pace (velocity + back-half context)."""
    chg = to_decimal(aligned.get("change_pct"))
    comp = aligned.get("comparison")
    comp_period = ((data.get("periods") or {}).get(comp) or {}).get("period") if comp else None
    cur_period_meta = (data.get("periods") or {}).get("current") or {}
    total_days = int(cur_period_meta.get("days") or 0)

    series = aligned.get("series") or {}
    cur_series = series.get("current") or []
    comp_series = (series.get(comp) or []) if comp else []

    cur_val = to_decimal(cur_series[-1].get("bookings")) if cur_series else None
    cur_day = int(cur_series[-1].get("x") or 0) if cur_series else 0
    days_left = max(0, total_days - cur_day) if total_days else 0
    rows_by_day = {r["day"]: r for r in aligned.get("rows") or []}
    day_row = rows_by_day.get(cur_day)
    comp_pt = ((day_row or {}).get("aligned") or {}).get(comp) if comp else None
    comp_val = to_decimal((comp_pt or {}).get("bookings"))
    comp_final = to_decimal(comp_series[-1].get("bookings")) if comp_series else None
    comp_back_half = (
        (comp_final - comp_val)
        if (comp_final is not None and comp_val is not None and comp_final > comp_val and days_left > 0)
        else None
    )

    overview = (result.get("overview") or {}) if isinstance(result, dict) else {}
    goal = overview.get("goal") if isinstance(overview.get("goal"), Mapping) else None
    cal = overview.get("calendar") if isinstance(overview.get("calendar"), Mapping) else {}
    if cal.get("days_left") is not None:
        days_left = max(0, int(cal["days_left"]))

    confirmed_goal = bool(goal and goal.get("quota") is not None and not goal.get("sample"))
    if confirmed_goal:
        quota = to_decimal(goal.get("quota"))
        closed_won = to_decimal(goal.get("closed_won")) if goal.get("closed_won") is not None else cur_val
        remaining = to_decimal(goal.get("remaining_quota"))
        if remaining is None and quota is not None and closed_won is not None:
            remaining = max(Decimal(0), quota - closed_won)
        pace_pct = to_decimal(goal.get("pace_pct"))
        actual_day = to_decimal(goal.get("actual_per_day"))
        if actual_day is None and closed_won is not None and cur_day > 0:
            actual_day = closed_won / Decimal(cur_day)
        needed_day = to_decimal(goal.get("needed_per_day"))
        if needed_day is None and remaining is not None and days_left > 0:
            needed_day = remaining / Decimal(days_left)

        back_ratio = (remaining / comp_back_half) if (remaining is not None and remaining > 0 and comp_back_half and comp_back_half > 0) else None
        if remaining is not None and remaining <= 0:
            headline = _fit_headline([
                f"Quarter goal cleared with {days_left} days still on the clock." if days_left > 0 else "Quarter goal cleared ahead of schedule.",
                "Quarter goal cleared; additional closes build upside.",
            ])
            support = (
                f"Every win from here builds upside; {comp_period} booked another {fmt.money(comp_back_half)} after day {cur_day}."
                if (comp_period and comp_back_half)
                else "Every additional close builds over-attainment above plan."
            )
            return headline, support

        if pace_pct is not None and pace_pct >= Decimal(100):
            headline = _fit_headline([
                (
                    f"Strong early pace builds buffer toward the {fmt.money(quota)} goal."
                    if pace_pct >= Decimal(115)
                    else f"Current pace clears the {fmt.money(quota)} goal without acceleration."
                ),
                f"Current pace clears the {fmt.money(quota)} goal.",
            ])
            if actual_day is not None and needed_day is not None and days_left > 0:
                support = f"Running {fmt.money(actual_day)}/day vs {fmt.money(needed_day)}/day needed"
                if comp_period and back_ratio is not None and back_ratio >= Decimal("1.05"):
                    support += f"; clearing the remaining {fmt.money(remaining)} still takes {back_ratio:.1f}x {comp_period}’s back half."
                elif comp_period and comp_back_half:
                    support += f"; {comp_period} closed {fmt.money(comp_back_half)} over this same final stretch."
                else:
                    support += f" across the remaining {days_left} days."
            else:
                support = f"Ahead of straight-line pace toward the {fmt.money(quota)} target."
            return headline, support

        if actual_day is not None and needed_day is not None and days_left > 0:
            if actual_day > 0:
                mult = needed_day / actual_day
                headline = _fit_headline([
                    (
                        f"Hitting {fmt.money(quota)} requires {mult:.1f}x QTD daily velocity."
                        if (pace_pct is not None and pace_pct >= Decimal(90))
                        else f"Plan requires a {mult:.1f}x pace step-up over {days_left} days."
                    ),
                    f"Plan requires {fmt.money(needed_day)}/day over the final {days_left} days.",
                ])
                support = f"Need {fmt.money(needed_day)}/day vs {fmt.money(actual_day)}/day QTD"
                if comp_period and back_ratio is not None and back_ratio >= Decimal("1.05"):
                    support += f"; the remaining {fmt.money(remaining)} is {back_ratio:.1f}x what {comp_period} closed after day {cur_day}."
                elif comp_period and comp_back_half:
                    support += f"; {comp_period} booked {fmt.money(comp_back_half)} across its final {days_left} days."
                else:
                    support += f" to close the {fmt.money(remaining)} gap."
            else:
                headline = _fit_headline([
                    f"No bookings closed yet; {fmt.money(needed_day)}/day required to recover.",
                    f"{fmt.money(needed_day)}/day required over the final {days_left} days.",
                ])
                support = f"Entire {fmt.money(quota)} goal must close across the remaining {days_left} days."
            return headline, support

    # No confirmed goal (or sample placeholder goal): lead with real historical velocity & back-half trajectory.
    if chg is not None and comp_period:
        if chg > Decimal(5):
            headline = _fit_headline([
                f"Bookings outpace {comp_period} by {fmt.pct(chg)} through day {cur_day}.",
                f"Bookings are {fmt.pct(chg)} ahead of {comp_period}.",
            ])
        elif chg < Decimal(-5):
            headline = _fit_headline([
                f"Bookings trail {comp_period} by {fmt.pct(abs(chg))} through day {cur_day}.",
                f"Bookings are {fmt.pct(abs(chg))} behind {comp_period}.",
            ])
        else:
            headline = _fit_headline([
                f"Bookings are tracking {comp_period}’s pace through day {cur_day}.",
                f"Bookings match {comp_period}’s pace.",
            ])
    else:
        headline = _fit_headline([_pacing_headline(aligned)])

    support = ""
    if cur_val is not None and cur_day > 0:
        cur_rate = cur_val / Decimal(cur_day)
        if comp_val is not None and comp_period:
            comp_rate = comp_val / Decimal(cur_day)
            support = f"Averaging {fmt.money(cur_rate)}/day vs {fmt.money(comp_rate)}/day at day {cur_day} in {comp_period}"
            if comp_back_half:
                support += f", which closed another {fmt.money(comp_back_half)} from here."
            else:
                support += "."
        else:
            support = f"Averaging {fmt.money(cur_rate)}/day across the first {cur_day} days."
    return headline, support


def _pacing_headline(aligned):
    raw = aligned["headline"].removesuffix(f" · {aligned['label'].lower()}")
    raw = raw.replace("same-quarter-last-year", "last-year")
    return _ensure_period(raw)


def pacing_card(card, data, owners, result=None):
    """Server geometry and normalized source records for elapsed quarter days."""
    days = data['periods']['current']['days']
    colors = {'current': ACCENT, 'previous_quarter': MUTED, 'same_quarter_last_year': GHOST}
    rows, choices = [], []
    base_details = [
        *[f"{part['period']} · {part['label']} · {part['start']}–{part['end']}" for part in data['periods'].values()],
        'Inclusive elapsed quarter days. Full historical series remain in the saved contract and aligned-day table.',
        'Gaps indicate unmatched or unavailable days; missing baselines are never extrapolated.',
    ]
    tips_by_mode = {}
    alignments = data.get('alignments') or {}
    active_modes = ['elapsed_days'] if 'elapsed_days' in alignments else list(alignments)[:1]
    for mode in active_modes:
        aligned = alignments[mode]
        cutoff, series = pacing_window(data, mode)
        values = [p['bookings'] for points in series.values() for p in points]
        lo, hi = pacing_bounds(values)
        def scale(n, value, _cutoff=cutoff, _lo=lo, _hi=hi):
            return 608 if _cutoff == 1 else 58+(n-1)/(_cutoff-1)*550, 276-(value-_lo)/(_hi-_lo)*244
        shapes = []
        for fraction in (0, .25, .5, .75, 1):
            value = lo+(hi-lo)*fraction
            _, y = scale(1, value)
            shapes += [caption(axis_label(value, 'money'), 46, y+4, size=12, anchor='end'),
                       primitive('line', x1=58, x2=608, y1=y, y2=y, stroke=GRID)]
        endpoints = {}
        for key in ('same_quarter_last_year', 'previous_quarter', 'current'):
            previous = None
            for point in series[key]:
                n = point['x'] if mode == 'elapsed_days' else days-point['x']
                x, y = scale(n, point['bookings'])
                if previous:
                    shapes.append(primitive('line', x1=previous[0], y1=previous[1], x2=x, y2=y,
                                            stroke=colors[key], series=key, **{'stroke-width': 3 if key == 'current' else 2}))
                previous = (x, y)
            if previous:
                shapes.append(primitive('circle', cx=previous[0], cy=previous[1], r=4 if key == 'current' else 3, fill=colors[key], series=key))
                if n == cutoff:
                    endpoints[key] = previous[1]
        for key, y in label_positions(endpoints, 32, 276, 26).items():
            value = series[key][-1]['bookings']
            shapes += [primitive('line', x1=615, x2=627, y1=endpoints[key], y2=y, stroke=colors[key], series=key),
                       caption(display(value, 'money'), 635, y+5, size=18 if key == 'current' else 15,
                               fill=colors[key] if key != 'same_quarter_last_year' else MUTED, series=key)]
        for n in pacing_ticks(cutoff, days, mode):
            x, _ = scale(n, 0)
            shapes.append(caption(str(n if mode == 'elapsed_days' else days-n), x, 300, size=12, anchor='middle'))
        for row in aligned['rows']:
            row_id = f"{mode}-{row['day']}"
            position = f"Day {row['day']}"
            cells = {'position': {'value': row['day'], 'display': position}}
            groups, tips = [], [f"{aligned['label']} · {position}"]
            for key, part in data['periods'].items():
                point = row['aligned'][key]
                cells[key] = cell(point['bookings'], 'money') if point else {'value': None, 'display': '—'}
                detail = f"{part['label']} ({part['period']})"
                if point:
                    stamp = date.fromisoformat(point['date']).strftime('%d %b %Y').replace(' ', '\u00a0')
                    tips.append(f"{part['label']}: {display(point['bookings'], 'money')} · {stamp}")
                else:
                    tips.append(f"{part['label']}: unavailable")
                if point:
                    groups.append({'title': f"{detail} · through {point['date']} (day {point['day']})",
                                   'record_ids': point['deal_ids']})
            rows.append({'id': row_id, 'cells': cells, 'evidence': groups})
            tips_by_mode.setdefault(mode, {})[row['day']] = '\n'.join(tips)
            if row['day'] > cutoff:
                continue
            x, _ = scale(row['day'], 0)
            spacing = 550 / max(1, cutoff-1)
            points = [
                (scale(row['day'], row['aligned'][key]['bookings'])[1], colors[key], key)
                for key in ('current', 'previous_quarter', 'same_quarter_last_year') if row['aligned'][key]
            ]
            shapes.append(scrub_band(row_id, '\n'.join(tips), x, max(54, x-spacing/2),
                                     min(612, x+spacing/2), 24, 286, points))
        legend_count = 0
        for key, part in data['periods'].items():
            if series[key]:
                x = 58 + legend_count * 124
                item_w = 24 + len(str(part['period'])) * 6.4 + 8
                shapes += [primitive('line', x1=x, x2=x+18, y1=328, y2=328, stroke=colors[key], legend=key, **{'stroke-width': 2.5}),
                           primitive('text', text=part['period'], x=x+24, y=332, fill=INK if key == 'current' else MUTED,
                                     legend=key, **{'font-size': 11}),
                           legend_toggle(key, part['period'], x - 4, 317, item_w + 8)]
                legend_count += 1
        stats = merged = None
        if mode == 'elapsed_days' and result is not None:
            from . import revenue_overview_display
            merged = revenue_overview_display.merged_pacing_chart(data, result, tips_by_mode.get(mode, {}))
            if merged is not None:
                shapes = merged['shapes']
            stats = revenue_overview_display.pacing_goal_stats(result)
        voice_headline, voice_support = _pacing_voice(aligned, data, result)
        choice = {
            'id': mode,
            'label': aligned['label'],
            'headline': voice_headline,
            'support': voice_support,
            'scope': f"{aligned['label']} · {aligned['scope']}",
            'tooltip': f"{aligned['label']} · {aligned['scope']}",
            'quality': ' '.join(aligned['notes']),
            'row_ids': [f"{mode}-{row['day']}" for row in aligned['rows']],
            'charts': [merged if (mode == 'elapsed_days' and result is not None and merged is not None)
                       else {'width': 760, 'height': 346, 'shapes': shapes, 'note': ''}],
        }
        if stats:
            choice['stats'] = stats
        if result is not None:
            choice['meta'] = _meta_block(
                result,
                data,
                lineage=card['footer'],
                period=data['period'],
                caveats=[
                    aligned['headline'],
                    data['basis'],
                    *aligned['notes'],
                    *base_details,
                ],
            )
        choices.append(choice)
    callout = _callout_line(result) if result is not None else ""
    active_period_cols = [
        {'key': key, 'label': part['period']}
        for key, part in data['periods'].items()
        if key == 'current' or any(r['cells'].get(key, {}).get('value') is not None for r in rows)
    ]
    missing_period_labels = [
        part['period']
        for key, part in data['periods'].items()
        if key != 'current' and not any(r['cells'].get(key, {}).get('value') is not None for r in rows)
    ]
    missing_hist_note = f"{', '.join(missing_period_labels)}: no history" if missing_period_labels else ""
    table_label = (
        f"View aligned days & source deals · {days} rows ({missing_hist_note})"
        if missing_hist_note
        else f"View aligned days & source deals · {days} rows"
    )
    pacing_notes = [data['basis'], *([missing_hist_note] if missing_hist_note else [])]
    card.update({
        'label_role': 'Bookings pace',
        'label_subject': '',
        'headline': choices[0]['headline'],
        'support': choices[0].get('support', ''),
        'provenance': '',
        'chart_state': 'ready' if data.get('status') == 'ok' else 'cant_compute',
        'full_headline': data['headline'],
        'period_label': data['period'],
        'callout': callout,
        'charts': choices[0]['charts'],
        'stats': choices[0].get('stats') or [],
        'notes': pacing_notes,
        'details': base_details,
        'records': {r['id']: r for r in detail_rows(data['lineage'], owners)},
        'table': {'columns': [{'key': 'position', 'label': 'Aligned day'}, *active_period_cols], 'rows': rows},
        'table_label': table_label,
    })
    if result is not None:
        card['meta'] = choices[0]['meta']
    return card


def _short_date(iso_day):
    return date.fromisoformat(iso_day).strftime("%d %b %Y").lstrip("0")


def _compact_money(value, *, signed=False, currency_code=None):
    if value is None:
        return "Unavailable"
    sym = fmt.currency_symbol(currency_code)
    if value == 0:
        return f"{sym}0"
    sign = ("+" if value > 0 else "-") if signed else ("-" if value < 0 else "")
    amt = abs(value)
    if amt >= 1_000_000:
        formatted = f"{amt / 1_000_000:.2f}".rstrip("0").rstrip(".")
        return f"{sign}{sym}{formatted}M"
    if amt >= 10_000:
        return f"{sign}{sym}{amt / 1_000:,.0f}k"
    if amt >= 1_000:
        formatted = f"{amt / 1_000:.1f}".rstrip("0").rstrip(".")
        return f"{sign}{sym}{formatted}k"
    return f"{sign}{sym}{amt:,.0f}"


def _transition(start_text, end_text):
    s = start_text or "—"
    e = end_text or "—"
    return s if s == e else f"{s} → {e}"


def _movement_color(kind, amount):
    if kind == "total":
        return INK
    if kind == "no_change" or amount == 0:
        return GHOST
    if kind == "inflow":
        return ACCENT
    if kind == "won_outflow":
        return MUTED
    return ADVERSE


def _movement_label_color(kind, amount):
    if kind == "total":
        return INK
    if kind == "no_change" or amount == 0:
        return MUTED
    if kind == "inflow":
        return ACCENT
    if kind == "won_outflow":
        return MUTED
    return ADVERSE


def _movement_tooltip(bucket, period):
    if bucket.get("synthetic"):
        return bucket["tooltip"]
    signed = bucket["signed_amount"]
    amt_str = display(bucket["amount"], "money") if bucket["kind"] == "total" else display(signed, "signed_money")
    count = bucket["count"]
    deals_word = "deal" if count == 1 else "deals"
    extra = ""
    if bucket["key"] == "closed_won" and bucket.get("won_amount_at_end") is not None and bucket["won_amount_at_end"] != bucket["amount"]:
        extra = f" · won at {display(bucket['won_amount_at_end'], 'money')}"
    meaning = {
        "start_open": f"Open {period} pipeline at window start",
        "new": f"Created after window start with close date in {period}",
        "pulled_in": f"Existing deals moved into {period}, pipeline, or reopened",
        "upsized": "Open deals whose amount increased during window",
        "closed_won": "Start open deals that closed won in this pipeline",
        "slipped": f"Start open deals pushed outside {period} or moved pipeline",
        "closed_lost": "Start open deals that closed lost",
        "downsized": "Open deals whose amount decreased during window",
        "end_open": f"Open {period} pipeline at window end",
    }[bucket["key"]]
    return f"{bucket['label']} · {amt_str}{extra}\n{count} {deals_word} · {meaning}"


def _movement_deal_change_summary(bucket_key, deal):
    note = str(deal.get("change_note") or "")
    note_low = note.lower()
    ec = fmt.short_date(deal.get("end_closedate"), include_year=False) if deal.get("end_closedate") else ""
    if bucket_key == "new":
        if "closed won" in note_low:
            return f"Created & won {ec}".strip() if ec else "Created & closed won"
        if "closed lost" in note_low:
            return f"Created & lost {ec}".strip() if ec else "Created & closed lost"
        return f"Created · closes {ec}" if ec else "Created in window"
    if bucket_key == "pulled_in":
        if "closed won" in note_low:
            return f"Pulled in & won {ec}".strip() if ec else note
        if "closed lost" in note_low:
            return f"Pulled in & lost {ec}".strip() if ec else note
        sc = deal.get("start_closedate")
        ec_raw = deal.get("end_closedate")
        if sc and ec_raw and sc != ec_raw:
            return f"Closes {fmt.short_date(sc, include_year=False)} → {fmt.short_date(ec_raw, include_year=False)}"
        return note or "Entered open pipeline"
    if bucket_key in ("upsized", "downsized"):
        sa = fmt.money(deal.get("start_amount"), exact=True) if deal.get("start_amount") is not None else "—"
        ea = fmt.money(deal.get("end_amount"), exact=True) if deal.get("end_amount") is not None else "—"
        end_stage_low = str(deal.get("end_stage") or "").strip().lower()
        if end_stage_low == "closed won":
            return f"{sa} → {ea} (won)"
        if end_stage_low == "closed lost":
            return f"{sa} → {ea} (lost)"
        return f"{sa} → {ea}"
    if bucket_key == "closed_won":
        if note_low.startswith("created &"):
            return f"Created & won {ec}".strip() if ec else "Created & closed won"
        if note_low.startswith(("pulled", "moved", "reopened")):
            return f"Pulled in & won {ec}".strip() if ec else note
        sa, ea = to_decimal(deal.get("start_amount")), to_decimal(deal.get("end_amount"))
        if sa is not None and ea is not None and sa != ea:
            return f"Won {ec} at {fmt.money(ea, exact=True)}".strip()
        return f"Won {ec}".strip() if ec else "Closed won"
    if bucket_key == "closed_lost":
        if note_low.startswith("created &"):
            return f"Created & lost {ec}".strip() if ec else "Created & closed lost"
        if note_low.startswith(("pulled", "moved", "reopened")):
            return f"Pulled in & lost {ec}".strip() if ec else note
        sa, ea = to_decimal(deal.get("start_amount")), to_decimal(deal.get("end_amount"))
        if sa is not None and ea is not None and sa != ea:
            return f"Lost {ec} at {fmt.money(ea, exact=True)}".strip()
        return f"Lost {ec}".strip() if ec else "Closed lost"
    if bucket_key == "slipped":
        sc = deal.get("start_closedate")
        ec_raw = deal.get("end_closedate")
        if sc and ec_raw and sc != ec_raw and "closed won" not in note_low:
            return f"Closes {fmt.short_date(sc, include_year=False)} → {fmt.short_date(ec_raw, include_year=False)}"
        return note or "Slipped out of quarter"
    return note or "—"


def _deal_crumb_name(deal_name):
    raw = str(deal_name or "").strip()
    for sep in (" — ", " - ", " – "):
        if sep in raw:
            raw = raw.split(sep, 1)[0].strip()
            break
    return raw.lower()[:48] or "deal"


def _movement_when_phrase(win_key, win):
    preset = {
        "day": "today",
        "yesterday": "yesterday",
        "week": "this week",
        "mtd": "month to date",
        "qtd": "this quarter",
    }.get(win_key)
    if preset:
        return preset
    from_d = win.get("from_date") or win.get("start_date")
    end_d = win.get("end_date")
    if from_d and end_d:
        if from_d == end_d:
            return f"on {fmt.short_date(end_d, include_year=False)}"
        return f"from {fmt.short_date_range(from_d, end_d)}"
    return "in selected range"


def _movement_range_text(win_key, win, quarter_start=None):
    from_d = win.get("from_date") or win.get("start_date")
    end_d = win.get("end_date")
    hist_start = win.get("history_starts_date")
    anchored_suffix = (
        f" · history starts {fmt.short_date(hist_start, include_year=False)}"
        if win.get("history_anchored") and hist_start
        else ""
    )
    if win_key == "day":
        base = f"today · {fmt.short_date(end_d, include_year=False)}"
    elif win_key == "yesterday":
        base = f"yesterday · {fmt.short_date(end_d, include_year=False)}"
    elif win_key == "week":
        base = fmt.short_date_range(from_d, end_d)
    elif win_key == "mtd":
        base = f"month to date · {fmt.short_date_range(from_d, end_d)}"
    elif win_key == "qtd":
        qtd_start = from_d if win.get("history_anchored") else (quarter_start or from_d)
        base = f"quarter to date · {fmt.short_date_range(qtd_start, end_d)}"
    else:
        base = (
            fmt.short_date(end_d, include_year=False)
            if from_d == end_d
            else fmt.short_date_range(from_d, end_d)
        )
    return base + anchored_suffix


MOVEMENT_BUCKET_CATEGORIES = {
    "new": "inflow",
    "pulled_in": "inflow",
    "upsized": "inflow",
    "closed_won": "won",
    "slipped": "slipped",
    "closed_lost": "erosion",
    "downsized": "erosion",
}


def _movement_flow_summary(buckets_by_key, start_open, net, period_short):
    """Server-computed net flow breakdown & plain-English meaning read for Pipeline Movement."""
    def _amt(key):
        b = buckets_by_key.get(key)
        return abs(to_decimal(b["signed_amount"]) or Decimal(0)) if b else Decimal(0)

    added = _amt("new") + _amt("pulled_in") + _amt("upsized")
    won = _amt("closed_won")
    slipped = _amt("slipped")
    lost = _amt("closed_lost") + _amt("downsized")
    erosion = slipped + lost
    total_out = won + erosion
    net_pct = (net / start_open * Decimal(100)) if start_open > 0 else None
    net_pct_disp = fmt.pct(net_pct, signed=True) if net_pct is not None else None

    if added == 0 and total_out == 0:
        read_label, verdict, read_detail = (
            "No movement",
            "neutral",
            "Zero inflows or exits recorded.",
        )
    elif net > 0:
        verdict, read_label = "good", "Net expansion"
        if total_out > 0:
            repl = added / total_out
            read_detail = f"{repl:.1f}x replacement ({fmt.money(added)} added vs {fmt.money(total_out)} out)."
        else:
            read_detail = f"{fmt.money(added)} added with zero exits."
    elif net < 0:
        won_share = (won / total_out * Decimal(100)) if total_out > 0 else Decimal(0)
        if won_share >= 50:
            verdict, read_label = "good", "Healthy burn-down"
            read_detail = (
                f"{won_share:.0f}% of exits converted to wins ({fmt.money(won)} won)."
            )
        elif slipped >= lost and slipped > 0:
            slip_share = (slipped / total_out * Decimal(100)) if total_out > 0 else Decimal(0)
            verdict, read_label = "moderate", "Slippage drag"
            read_detail = f"{slip_share:.0f}% of exits slipped vs {fmt.money(added)} added."
        else:
            verdict, read_label = "bad", "Pipeline erosion"
            read_detail = (
                f"{fmt.money(erosion)} lost or slipped vs {fmt.money(added)} added."
                if slipped > 0
                else f"{fmt.money(lost)} closed lost & downsized vs {fmt.money(added)} added."
            )
    else:
        verdict, read_label = "neutral", "Balanced flow"
        read_detail = f"{fmt.money(added)} added matched {fmt.money(total_out)} exiting."

    out = {
        "added_disp": fmt.signed_money(added) if added > 0 else fmt.money(0),
        "won_disp": fmt.signed_money(-won) if won > 0 else fmt.money(0),
        "slipped_disp": fmt.signed_money(-slipped) if slipped > 0 else fmt.money(0),
        "erosion_disp": fmt.signed_money(-erosion) if erosion > 0 else fmt.money(0),
        "read_label": read_label,
        "read_detail": read_detail,
        "verdict": verdict,
    }
    if net_pct_disp is not None:
        out["net_pct_disp"] = net_pct_disp
    return out


def _movement_bucket_tooltip(k, b, signed_val, start_open, period_label):
    count = int(b["count"])
    deals_word = "deal" if count == 1 else "deals"
    share_part = ""
    if start_open > 0 and signed_val != 0:
        pct_of_start = (signed_val / start_open) * Decimal(100)
        share_part = f" ({fmt.pct(pct_of_start, signed=True)} of start open)"
    meaning = {
        "new": f"Created after window start for {period_label}",
        "pulled_in": f"Existing deals pulled into {period_label} or reopened",
        "upsized": "Open deals whose amount increased",
        "closed_won": "Converted from open pipeline into closed-won bookings",
        "slipped": f"Pushed outside {period_label} or moved pipeline",
        "closed_lost": "Closed lost during this window",
        "downsized": "Open deals whose amount decreased",
    }[k]
    action = f" · Click to inspect {count} {deals_word}" if count > 0 else ""
    return f"{MOVEMENT_DISPLAY_LABELS[k]} · {fmt.signed_money(signed_val, exact=True)}{share_part}\n{meaning}{action}"


def _movement_bridge_window(win_key, win, by_bucket, owner_labels, *, period, quarter_start=None):
    """Build exact design-system bridge & 2-level inline drill-down payload for one window."""
    owners = owner_labels or {}
    p = _short_period(period or "")
    when = _movement_when_phrase(win_key, win)
    from_d = win.get("from_date") or win.get("start_date")
    end_d = win.get("end_date")
    range_text = _movement_range_text(win_key, win, quarter_start=quarter_start)

    if win["status"] != "ok":
        is_syncing = bool(win.get("history_syncing"))
        out = {
            "state": "syncing" if is_syncing else "cant_compute",
            "label": win["label"],
            "headline": (
                f"Building {p} pipeline history…"
                if is_syncing
                else f"{p} pipeline movement can’t be computed."
            ),
            "support": (
                "Deal history is syncing in the background — refresh in a moment for the full bridge."
                if is_syncing
                else (win.get("reason") or "Snapshot or property history is missing for this window.")
            ),
            "reason": (
                win.get("reason")
                or (
                    "Deal history is syncing in the background."
                    if is_syncing
                    else "Snapshot or property history is missing for this window."
                )
            ),
            "start_open": None,
            "end_open": float(win["current_open"]) if win.get("current_open") is not None else None,
            "start_disp": "—",
            "end_disp": fmt.money(win["current_open"]) if win.get("current_open") is not None else "—",
            "start_count": 0,
            "end_count": int(win.get("current_open_count") or 0),
            "net": None,
            "net_disp": "—",
            "named": [],
            "range": range_text,
            "from_date": from_d,
            "start_date": win.get("start_date"),
            "end_date": end_d,
            "excluded_missing_amount": {"start": 0, "end": 0},
            "buckets": [],
        }
        if win.get("history_starts_date"):
            out["history_starts_date"] = win["history_starts_date"]
        return out

    buckets_by_key = {b["key"]: b for b in win["buckets"]}
    named = named_movement_buckets(win)
    net = to_decimal(win["net_change"]) or Decimal(0)
    end_open = to_decimal(win["end_open"]) or Decimal(0)
    start_open = to_decimal(win["start_open"]) or Decimal(0)
    end_count = int(win.get("end_open_count") or 0)
    start_count = int(win.get("start_open_count") or 0)
    all_zero = all((to_decimal(buckets_by_key[k]["amount"]) or Decimal(0)) == 0 for k in MOVEMENT_ORDER if k in buckets_by_key)

    def _b_amt(k):
        b = buckets_by_key.get(k)
        return abs(to_decimal(b["signed_amount"]) or Decimal(0)) if b else Decimal(0)

    new_amt = _b_amt("new")
    pulled_amt = _b_amt("pulled_in")
    upsized_amt = _b_amt("upsized")
    pull_up_amt = pulled_amt + upsized_amt
    added_amt = new_amt + pull_up_amt
    won_amt = _b_amt("closed_won")
    slipped_amt = _b_amt("slipped")
    lost_amt = _b_amt("closed_lost") + _b_amt("downsized")
    erosion_amt = slipped_amt + lost_amt
    out_amt = won_amt + erosion_amt

    if all_zero:
        state = "zero"
        headline = _fit_headline([f"No pipeline movement recorded {when}.", "No pipeline movement in this window."])
        support = "Zero new creation, progression, or exits in this window; confirm CRM updates are current."
    else:
        state = "ready"
        if net > 0:
            if new_amt >= pull_up_amt:
                headline = _fit_headline([
                    f"New deal creation added {fmt.money(net)} net {when}.",
                    f"Net-new creation lifted {p} pipeline {fmt.money(net)}.",
                ])
                if out_amt > 0:
                    support = (
                        f"Fresh deals ({fmt.money(new_amt)}) led inflows and outpaced exits, building real capacity rather than borrowed pull-ins."
                        if pull_up_amt > 0
                        else f"Pure net-new creation outpaced {fmt.money(out_amt)} in exits, expanding late-quarter coverage."
                    )
                else:
                    support = f"{fmt.money(new_amt)} in net-new pipeline arrived with zero offsetting losses or slippage."
            else:
                if upsized_amt > pulled_amt and pulled_amt == 0:
                    headline = _fit_headline([
                        f"Deal upsizes drove {fmt.money(net)} of net growth {when}.",
                        f"Upsizes expanded {p} pipeline by {fmt.money(net)}.",
                    ])
                    support = f"Existing deals expanded by {fmt.money(upsized_amt)} while net-new creation added {fmt.money(new_amt)}; watch fresh top-of-funnel supply."
                else:
                    headline = _fit_headline([
                        f"Pipeline grew {fmt.money(net)} {when}, led by pull-ins and upsizes.",
                        f"Pull-ins and upsizes lifted {p} pipeline {fmt.money(net)}.",
                    ])
                    support = f"Only {fmt.money(new_amt)} came from net-new deals; {fmt.money(pull_up_amt)} came from pulled-in close dates or expanded opps."
        elif net < 0:
            won_share = (won_amt / out_amt * Decimal(100)) if out_amt > 0 else Decimal(0)
            if won_share >= 50:
                headline = _fit_headline([
                    f"Pipeline burned down {fmt.money(abs(net))} {when} on closed wins.",
                    f"Closed wins drove a healthy {fmt.money(abs(net))} burn-down.",
                ])
                support = (
                    f"Conversions drove {won_share:.0f}% of exits, keeping slippage and losses contained at {fmt.money(erosion_amt)}."
                    if erosion_amt > 0
                    else f"All {fmt.money(won_amt)} of outflows converted to closed-won bookings with zero slippage or losses."
                )
            elif slipped_amt >= lost_amt and slipped_amt > 0:
                headline = _fit_headline([
                    f"Slippage drove a {fmt.money(abs(net))} pipeline drop {when}.",
                    f"Slipped close dates cut {p} pipeline by {fmt.money(abs(net))}.",
                ])
                support = (
                    f"{fmt.money(slipped_amt)} pushed out of {p}, outpacing {fmt.money(added_amt)} in inflows and tightening close-quarter buffer."
                    if slipped_amt > added_amt
                    else f"{fmt.money(slipped_amt)} pushed out of {p}, offsetting inflows and trimming remaining coverage."
                )
            else:
                headline = _fit_headline([
                    f"Losses and downsizings cut {p} pipeline by {fmt.money(abs(net))}.",
                    f"Pipeline fell {fmt.money(abs(net))} {when} on losses.",
                ])
                support = (
                    f"{fmt.money(lost_amt)} exited via losses or contractions alongside {fmt.money(slipped_amt)} slipped, shrinking convertible inventory."
                    if slipped_amt > 0
                    else f"{fmt.money(lost_amt)} exited via closed-lost or contractions vs {fmt.money(added_amt)} added, shrinking convertible inventory."
                )
        else:
            headline = _fit_headline([
                f"Inflows offset exits, leaving {p} pipeline unchanged {when}.",
                f"{p} open pipeline held flat {when}.",
            ])
            support = (
                f"{fmt.money(added_amt)} added replaced {fmt.money(won_amt)} converted to wins, holding open capacity steady."
                if won_amt > 0
                else f"{fmt.money(added_amt)} added matched {fmt.money(out_amt)} leaving with no net capacity gain."
            )

    bucket_items = []
    for k in MOVEMENT_ORDER:
        b = buckets_by_key.get(k)
        if not b:
            continue
        signed_val = to_decimal(b["signed_amount"]) or Decimal(0)
        deals_list = []
        for deal in by_bucket.get(k, []):
            start_amt = fmt.money(deal.get("start_amount"), exact=True) if deal.get("start_amount") is not None else "—"
            end_amt = fmt.money(deal.get("end_amount"), exact=True) if deal.get("end_amount") is not None else "—"
            start_owner = owners.get(deal.get("start_owner_email"), deal.get("start_owner_email")) or (
                "—" if deal.get("start_amount") is None and deal.get("start_stage") is None else "Unassigned"
            )
            end_owner = owners.get(deal.get("end_owner_email"), deal.get("end_owner_email")) or (
                "—" if deal.get("end_amount") is None and deal.get("end_stage") is None else "Unassigned"
            )
            end_stage = deal.get("end_stage") or (
                "Left pipeline" if deal.get("change_note") in ("Moved to another pipeline", "Removed from pipeline") else "—"
            )
            start_stage = deal.get("start_stage") or "—"
            imp = to_decimal(deal.get("impact")) or Decimal(0)
            name = deal.get("name") or str(deal.get("hubspot_id", ""))
            deals_list.append({
                "id": str(deal.get("hubspot_id", "")),
                "name": name,
                "co": _deal_crumb_name(name),
                "owner": end_owner if end_owner != "—" else start_owner,
                "change": _movement_deal_change_summary(k, deal),
                "stage": end_stage if end_stage != "—" else start_stage,
                "impact": fmt.signed_money(imp, exact=True),
                "imp": float(imp),
                "url": deal.get("url") if isinstance(deal.get("url"), str) and deal["url"].startswith("https://app.hubspot.com/") else None,
                "fields": [
                    ["Stage", start_stage, end_stage],
                    ["Close date", fmt.short_date(deal.get("start_closedate")), fmt.short_date(deal.get("end_closedate"))],
                    ["Amount", start_amt, end_amt],
                    ["Owner", start_owner, end_owner],
                ],
            })
        bucket_items.append({
            "key": k,
            "label": MOVEMENT_DISPLAY_LABELS[k],
            "category": MOVEMENT_BUCKET_CATEGORIES.get(k, "erosion"),
            "signed": float(signed_val),
            "count": int(b["count"]),
            "disp": fmt.signed_money(signed_val),
            "exact": fmt.signed_money(signed_val, exact=True),
            "good": k in MOVEMENT_GOOD_BUCKETS,
            "tooltip": _movement_bucket_tooltip(k, b, signed_val, start_open, period or p),
            "deals": deals_list,
        })

    flow_summary = _movement_flow_summary(buckets_by_key, start_open, net, p or period or "quarter")
    excl = win.get("excluded_missing_amount") or {}
    out = {
        "state": state,
        "label": win["label"],
        "headline": headline,
        "support": support,
        "start_open": float(start_open),
        "end_open": float(end_open),
        "start_disp": fmt.money(start_open),
        "end_disp": fmt.money(end_open),
        "start_count": start_count,
        "end_count": end_count,
        "net": float(net),
        "net_disp": fmt.signed_money(net),
        "named": named,
        "flow_summary": flow_summary,
        "range": range_text,
        "from_date": from_d,
        "start_date": win.get("start_date"),
        "end_date": end_d,
        "excluded_missing_amount": {
            "start": int(excl.get("start") or 0),
            "end": int(excl.get("end") or 0),
        },
        "buckets": bucket_items,
    }
    if win.get("history_starts_date"):
        out["history_starts_date"] = win["history_starts_date"]
    if win.get("history_anchored"):
        out["history_anchored"] = True
    return out


def _movement_voice_and_bridge(data, owner_labels):
    """Build exact design-system bridge & 2-level inline drill-down payload for all preset windows."""
    windows = data["windows"]
    bridge = {}
    for win_key in MOVEMENT_PRESET_WINDOWS:
        if win_key not in windows:
            continue
        win = windows[win_key]
        by_bucket = (data["lineage"]["windows"].get(win_key) or {}).get("by_bucket") or {}
        bridge[win_key] = _movement_bridge_window(
            win_key,
            win,
            by_bucket,
            owner_labels,
            period=data.get("period", ""),
            quarter_start=data.get("quarter_start"),
        )
    return bridge


def _movement_headline(win):
    p = _short_period(win.get("period", ""))
    win_key = win.get("window", "week")
    when = _movement_when_phrase(win_key, win)
    if win["status"] != "ok":
        if win.get("history_syncing"):
            return f"Building {p} pipeline history…"
        return f"{p} pipeline movement unavailable."
    net = win["net_change"]
    if net > 0:
        return f"{p} pipeline grew {fmt.money(net)} {when}."
    if net < 0:
        return f"{p} pipeline fell {fmt.money(abs(net))} {when}."
    return f"No pipeline movement {when}."


def _movement_evidence_records(deals, bucket_kind, owner_labels):
    owners = owner_labels or {}
    records = []
    for deal in deals:
        start_amt = display(deal.get("start_amount"), "money") if deal.get("start_amount") is not None else "—"
        end_amt = display(deal.get("end_amount"), "money") if deal.get("end_amount") is not None else "—"
        start_owner = owners.get(deal.get("start_owner_email"), deal.get("start_owner_email")) or ("—" if deal.get("start_amount") is None and deal.get("start_stage") is None else "Unassigned")
        end_owner = owners.get(deal.get("end_owner_email"), deal.get("end_owner_email")) or ("—" if deal.get("end_amount") is None and deal.get("end_stage") is None else "Unassigned")
        end_stage = deal.get("end_stage") or ("Left pipeline" if deal.get("change_note") in ("Moved to another pipeline", "Removed from pipeline") else "—")
        impact = deal.get("impact")
        records.append({
            "id": str(deal.get("hubspot_id", "")),
            "name": deal.get("name") or str(deal.get("hubspot_id", "")),
            "impact": display(impact, "money") if bucket_kind == "total" else display(impact, "signed_money"),
            "amount": _transition(start_amt, end_amt),
            "stage": _transition(deal.get("start_stage"), end_stage),
            "closed": _transition(deal.get("start_closedate"), deal.get("end_closedate")),
            "owner": _transition(start_owner, end_owner),
        })
    return records


def _waterfall_top(peak):
    """Round waterfall top to a clean 4-divisible ceiling for crisp grid ticks."""
    peak = max(1, peak)
    magnitude = 10 ** floor(log10(peak))
    step = magnitude / 2
    for candidate in (1, 2, 2.5, 4, 5, 8, 10):
        top = candidate * magnitude
        if top >= peak * 1.04:
            return top
    return ceil(peak / step) * step


def movement_chart(win, win_key):
    """Server-computed wide vertical + narrow horizontal waterfall bridge.

    Zero-value middle buckets are hidden when non-zero movement exists, or
    collapsed into one muted 'No change' group when all middle buckets are zero.
    """
    if win["status"] != "ok":
        return None
    buckets = win["buckets"]
    middle = [b for b in buckets[1:-1] if b["amount"] != 0]
    if middle:
        display_buckets = [buckets[0], *middle, buckets[-1]]
    elif len(buckets) >= 2:
        zero_names = ", ".join(b["label"].lower() for b in buckets[1:-1])
        display_buckets = [
            buckets[0],
            {
                "key": "no_change",
                "label": "No change",
                "kind": "no_change",
                "amount": 0,
                "signed_amount": 0,
                "count": 0,
                "running_start": buckets[0]["running_end"],
                "running_end": buckets[0]["running_end"],
                "tooltip": (
                    f"No change · {display(0, 'money')}\n0 deals across {zero_names}"
                    if zero_names
                    else f"No change · {display(0, 'money')}\n0 deals moved"
                ),
                "synthetic": True,
            },
            buckets[-1],
        ]
    else:
        display_buckets = list(buckets)

    values = [0, *[b["running_start"] for b in display_buckets], *[b["running_end"] for b in display_buckets]]
    lo = min(0, *values)
    hi = _waterfall_top(max(values))
    span = max(1, hi - lo)

    # Wide vertical editorial waterfall (960 x 288): clean bars + labels only
    w_width, w_height = 960, 288
    left, right, top, bottom = 72, 944, 34, 248
    plot_w, plot_h = right - left, bottom - top

    def wy(val):
        return bottom - (val - lo) / span * plot_h

    w_shapes = []
    for fraction in (0, 0.25, 0.5, 0.75, 1):
        val = lo + span * fraction
        y = wy(val)
        w_shapes += [
            caption(axis_label(val, "money"), left - 12, y + 4, size=11, anchor="end"),
            primitive("line", x1=left, x2=right, y1=y, y2=y, stroke=GHOST if val == 0 else GRID, **{"stroke-width": 1}),
        ]

    col_w = plot_w / len(display_buckets)
    bar_w = min(84, max(48, int(col_w * 0.44)))
    for i, bucket in enumerate(display_buckets):
        col_left = left + i * col_w
        cx = col_left + col_w / 2
        bx = cx - bar_w / 2
        y_start = wy(bucket["running_start"])
        y_end = wy(bucket["running_end"])
        bar_top = min(y_start, y_end)
        bar_bottom = max(y_start, y_end)
        color = _movement_color(bucket["kind"], bucket["amount"])
        if bucket["kind"] != "total" and bucket["amount"] == 0:
            w_shapes.append(primitive("line", x1=bx, x2=bx + bar_w, y1=y_start, y2=y_start, stroke=GHOST, **{"stroke-width": 2}))
            label_y = max(16, y_start - 9)
        else:
            bar_h = max(2, bar_bottom - bar_top) if bucket["amount"] != 0 else 0
            if bar_h:
                w_shapes.append(primitive("rect", x=bx, y=bar_top, width=bar_w, height=bar_h, rx=2, fill=color))
            else:
                w_shapes.append(primitive("line", x1=bx, x2=bx + bar_w, y1=wy(0), y2=wy(0), stroke=INK, **{"stroke-width": 2}))
            label_y = max(16, bar_top - 8)
        if i < len(display_buckets) - 1:
            next_bx = left + (i + 1) * col_w + (col_w - bar_w) / 2
            conn_y = wy(bucket["running_end"])
            w_shapes.append(
                primitive("line", x1=bx + bar_w, x2=next_bx, y1=conn_y, y2=conn_y,
                          stroke=GHOST, **{"stroke-width": 1, "stroke-dasharray": "3 3"})
            )
        direct = _compact_money(bucket["amount"] if bucket["kind"] == "total" else bucket["signed_amount"],
                                signed=bucket["kind"] not in ("total", "no_change"))
        w_shapes.append(caption(direct, cx, label_y, fill=_movement_label_color(bucket["kind"], bucket["amount"]), size=12, anchor="middle"))
        w_shapes.append(caption(bucket["label"], cx, bottom + 22, fill=MUTED if bucket.get("synthetic") else INK, size=12, anchor="middle"))
        row_key = None if bucket.get("synthetic") else f"{win_key}-{bucket['key']}"
        w_shapes.append(
            column_band(
                row_key,
                _movement_tooltip(bucket, win["period"]),
                col_left,
                col_w,
                top - 16,
                bottom - top + 46,
                cx,
                bar_top,
            )
        )

    # Narrow horizontal editorial waterfall (360 wide) for mobile / narrow containers
    n_width = 360
    n_left, n_span, n_step = 96, 182, 34
    n_top = 30
    n_height = n_top + len(display_buckets) * n_step + 14

    def nx(val):
        return n_left + (val - lo) / span * n_span

    n_shapes = [
        caption(axis_label(lo, "money"), n_left, 18, size=10),
        caption(axis_label(hi, "money"), n_left + n_span, 18, size=10, anchor="end"),
        primitive("line", x1=nx(0), x2=nx(0), y1=24, y2=n_height - 10, stroke=GHOST, **{"stroke-width": 1}),
    ]
    for i, bucket in enumerate(display_buckets):
        y = n_top + i * n_step
        x1, x2 = nx(bucket["running_start"]), nx(bucket["running_end"])
        bx, bw = min(x1, x2), abs(x2 - x1)
        color = _movement_color(bucket["kind"], bucket["amount"])
        n_shapes.append(caption(bucket["label"], 0, y + 18, fill=MUTED if bucket.get("synthetic") else INK, size=11))
        if bucket["kind"] != "total" and bucket["amount"] == 0:
            n_shapes.append(primitive("line", x1=x1, x2=x1, y1=y + 6, y2=y + 22, stroke=GHOST, **{"stroke-width": 2}))
        elif bw > 0 or bucket["amount"] != 0:
            n_shapes.append(primitive("rect", x=bx, y=y + 7, width=max(2, bw), height=14, rx=2, fill=color))
        if i < len(display_buckets) - 1:
            cx_conn = nx(bucket["running_end"])
            n_shapes.append(
                primitive("line", x1=cx_conn, x2=cx_conn, y1=y + 21, y2=y + n_step + 7,
                          stroke=GHOST, **{"stroke-width": 1, "stroke-dasharray": "3 3"})
            )
        direct = _compact_money(bucket["amount"] if bucket["kind"] == "total" else bucket["signed_amount"],
                                signed=bucket["kind"] not in ("total", "no_change"))
        n_shapes.append(caption(direct, n_width - 2, y + 18, fill=_movement_label_color(bucket["kind"], bucket["amount"]), size=11, anchor="end"))
        row_key = None if bucket.get("synthetic") else f"{win_key}-{bucket['key']}"
        n_shapes.append(row_band(row_key, _movement_tooltip(bucket, win["period"]), n_width, y - 2, n_step - 2))

    return {
        "width": w_width,
        "height": w_height,
        "shapes": w_shapes,
        "narrow": {"width": n_width, "height": n_height, "shapes": n_shapes},
    }


def _movement_stats(win):
    def _cap_first(text):
        return (text[:1].upper() + text[1:]) if text else ""
    if win["status"] != "ok":
        if win.get("current_open") is not None:
            count = win.get("current_open_count") or 0
            end_label = _cap_first(win["end_boundary"]["label"]) if win.get("end_boundary") else ""
            detail = (
                "History backfill in progress — re-run shortly for full movement"
                if win.get("history_syncing")
                else end_label
            )
            ctx = f"{count} open {'deal' if count == 1 else 'deals'} · {_short_date(win['end_date'])}"
            return [{
                "label": "Open",
                "value": _compact_money(win["current_open"]),
                "context": ctx,
                "detail": detail,
                "tooltip": "\n".join(line for line in [
                    f"Current open ({win['period']}): {display(win['current_open'], 'money')}",
                    ctx,
                    detail,
                ] if line),
            }]
        return []
    inflow_total = win["new"] + win["pulled_in"] + win["upsized"]
    outflow_total = win["closed_won"] + win["slipped"] + win["closed_lost"] + win["downsized"]
    inflow_count = sum(b["count"] for b in win["buckets"] if b["kind"] == "inflow")
    outflow_count = sum(b["count"] for b in win["buckets"] if b["kind"] in ("won_outflow", "adverse_outflow"))
    start_label = _cap_first(win["start_boundary"]["label"]) if win.get("start_boundary") else ""
    end_label = _cap_first(win["end_boundary"]["label"]) if win.get("end_boundary") else ""
    start_ctx = f"{win['start_open_count']} open {'deal' if win['start_open_count'] == 1 else 'deals'} · {_short_date(win['start_date'])}"
    net_ctx = f"+{display(inflow_total, 'money')} added · -{display(outflow_total, 'money')} out"
    net_det = f"{inflow_count} added/expanded · {outflow_count} won/out"
    end_ctx = f"{win['end_open_count']} open {'deal' if win['end_open_count'] == 1 else 'deals'} · {_short_date(win['end_date'])}"
    return [
        {
            "label": "Start",
            "value": _compact_money(win["start_open"]),
            "context": start_ctx,
            "detail": start_label,
            "tooltip": "\n".join(line for line in [
                f"Start open: {display(win['start_open'], 'money')}",
                start_ctx,
                start_label,
            ] if line),
        },
        {
            "label": "Net",
            "value": _compact_money(win["net_change"], signed=True),
            "context": net_ctx,
            "detail": net_det,
            "tooltip": "\n".join([
                f"Net change: {display(win['net_change'], 'signed_money')}",
                net_ctx,
                net_det,
            ]),
        },
        {
            "label": "End",
            "value": _compact_money(win["end_open"]),
            "context": end_ctx,
            "detail": end_label,
            "tooltip": "\n".join(line for line in [
                f"End open: {display(win['end_open'], 'money')}",
                end_ctx,
                end_label,
            ] if line),
        },
    ]


MOVEMENT_BASE_DETAILS = [
    "Open-pipeline bridge: Start open + New + Pulled in + Expanded − Closed won − Slipped out − Closed lost − Contracted = End open.",
    "Full-flow reconciliation: deals created or pulled into the quarter and closed in the same window appear in both inflow and closed buckets; pre-close amount changes appear in Upsized/Downsized so Closed won matches actual bookings.",
    "No goals required. Deals missing an amount are excluded and disclosed rather than treated as $0.",
    "Source precedence: exact live snapshot, then demo history, then reconstructed HubSpot property history (and current synced mirror for today's end boundary).",
]


def _movement_notes(win):
    notes = []
    if win["status"] != "ok":
        if win.get("history_syncing"):
            return [
                "HubSpot deal property history is finishing its initial backfill in the background. Re-run Sales Analytics in a minute for the full waterfall bridge."
            ]
        reason = win.get("reason") or "History is unavailable for this window"
        return [f"{reason[:1].upper()}{reason[1:]}."]
    if win.get("history_anchored") and win.get("history_starts_date"):
        req_from = win.get("requested_from_date") or win.get("start_date")
        hist = _short_date(win["history_starts_date"])
        notes.append(
            f"HubSpot deal property history begins {hist}; this window starts from {hist}"
            + (f" rather than {_short_date(req_from)}" if req_from else "")
            + f" (deals closed before {hist} are outside this movement bridge)."
        )
    fast = win.get("in_window_closed_summary") or {}
    if fast.get("count", 0) > 0:
        parts = []
        if fast.get("won_count"):
            parts.append(f"{fast['won_count']} won ({display(fast['won_amount'], 'money')})")
        if fast.get("lost_count"):
            parts.append(f"{fast['lost_count']} lost ({display(fast['lost_amount'], 'money')})")
        notes.append(
            f"Includes created or pulled-in deals that also closed during this window (booked in both inflow and closed buckets): {', '.join(parts)}."
        )
    if win.get("end_boundary") and win["end_boundary"].get("is_current_mirror"):
        notes.append("End open reflects the current synced HubSpot mirror.")
    if win.get("history_disclosure"):
        notes.append(win["history_disclosure"]["note"])
    notes.extend(win.get("warnings", []))
    return notes


def movement_range_response(data, owner_labels, *, pipeline_label=""):
    """Build exact validated custom-range payload for app-only get_pipeline_movement_range."""
    win = data["windows"]["custom"]
    by_bucket = (data["lineage"]["windows"].get("custom") or {}).get("by_bucket") or {}
    bridge_win = _movement_bridge_window(
        "custom",
        win,
        by_bucket,
        owner_labels,
        period=data.get("period", ""),
        quarter_start=data.get("quarter_start"),
    )
    hist_start = win.get("history_starts_date")
    callout = _callout_line(
        {"is_demo": data.get("is_demo", False), "freshness": data.get("freshness")},
        history_starts_date=hist_start,
        history_syncing=bool(win.get("history_syncing")),
    )
    win_notes = _movement_notes(win)
    caveats = [win["headline"]]
    if hist_start and not win.get("history_anchored"):
        caveats.append(
            f"Deal property history begins {_short_date(hist_start)}; open pipeline before that date is unavailable."
        )
    caveats.extend(win_notes)
    caveats.extend(MOVEMENT_BASE_DETAILS)
    unique_ids = set()
    for deals in by_bucket.values():
        for d in deals:
            if d.get("hubspot_id"):
                unique_ids.add(str(d["hubspot_id"]))
    pipe_label = pipeline_label or str(data.get("pipeline_id") or "")
    lineage_footer = (
        f"{data['source_definition_version']} · {pipe_label} · as of {data['as_of']} · n={len(unique_ids)}"
        + (" · demo data" if data.get("is_demo") else "")
        + (" · reconstructed from HubSpot history" if win.get("source_basis") == "reconstructed" else "")
    )
    meta = _meta_block(
        {
            "as_of": data["as_of"],
            "pipeline_label": pipe_label,
            "is_demo": data.get("is_demo", False),
            "freshness": data.get("freshness"),
            "observed_at": data.get("observed_at"),
        },
        {"source_basis": win.get("source_basis") or data.get("source_basis"), "deal_count": len(unique_ids)},
        lineage=lineage_footer,
        source=_source_summary(win.get("source_basis") or data.get("source_basis"), data.get("is_demo", False)),
        period=data["period"],
        caveats=caveats,
    )
    out = {
        "window": bridge_win,
        "callout": callout,
        "meta": meta,
        "period": data["period"],
    }
    if data.get("earliest_history_date"):
        out["earliest_history_date"] = data["earliest_history_date"]
    return out


def movement_card(card, data, owner_labels, result=None):
    """Server geometry, KPIs, and start->end deal lineage for Today, Yesterday, This week, MTD, and QTD."""
    if data.get("history_disclosure"):
        card["history_disclosure"] = deepcopy(data["history_disclosure"])
        card["source_basis"] = data["source_basis"]
        card["footer"] += " · reconstructed from HubSpot history"
    base_details = list(MOVEMENT_BASE_DETAILS)
    rows, choices = [], []
    windows = data["windows"]
    for win_key in MOVEMENT_PRESET_WINDOWS:
        if win_key not in windows:
            continue
        win = windows[win_key]
        row_ids = []
        by_bucket = data["lineage"]["windows"][win_key]["by_bucket"]
        for bucket in win["buckets"]:
            row_id = f"{win_key}-{bucket['key']}"
            row_ids.append(row_id)
            deals = by_bucket.get(bucket["key"], [])
            basis_suffix = (
                " · reconstructed from HubSpot history"
                if win.get("source_basis") == "reconstructed"
                else " · demo history"
                if win.get("source_basis") == "demo history"
                else ""
            )
            title = f"{bucket['label']} · {win['label']} ({_short_date(win['start_date'])} – {_short_date(win['end_date'])}){basis_suffix}"
            rows.append({
                "id": row_id,
                "cells": {
                    "bucket": cell(bucket["label"], "text"),
                    "count": cell(bucket["count"], "number"),
                    "signed_amount": cell(
                        bucket["amount"] if bucket["kind"] == "total" else bucket["signed_amount"],
                        "money" if bucket["kind"] == "total" else "signed_money",
                    ),
                    "running_end": cell(bucket["running_end"], "money"),
                },
                "evidence": [{
                    "title": title,
                    "columns": "movement",
                    "records": _movement_evidence_records(deals, bucket["kind"], owner_labels),
                }],
            })
        chart = movement_chart(win, win_key)
        win_notes = _movement_notes(win)
        hist_start = win.get("history_starts_date")
        callout = _callout_line(
            result,
            history_starts_date=hist_start,
            history_syncing=bool(win.get("history_syncing")),
        ) if result is not None else ""
        choice = {
            "id": win_key,
            "label": win["label"],
            "headline": _movement_headline(win),
            "full_headline": win["headline"],
            "scope": f"{win['label']} · {_short_date(win['start_date'])} – {_short_date(win['end_date'])}",
            "tooltip": f"{win['label']} · {_short_date_range(win.get('from_date') or win['start_date'], win['end_date'])}",
            "callout": callout,
            "stats": _movement_stats(win),
            "notes": win_notes,
            "row_ids": row_ids,
            "table_label": (
                f"View {win['label'].lower()} bridge & source deals · {len(row_ids)} rows"
                if row_ids
                else ""
            ),
            "charts": [chart] if chart is not None else [],
        }
        if result is not None:
            caveats = [win["headline"]]
            if hist_start and not win.get("history_anchored"):
                caveats.append(
                    f"Deal property history begins {_short_date(hist_start)}; open pipeline before that date is unavailable."
                )
            caveats.extend(win_notes)
            caveats.extend(base_details)
            choice["meta"] = _meta_block(
                result,
                data,
                lineage=card["footer"],
                source=_source_summary(win.get("source_basis") or data.get("source_basis"), result.get("is_demo", False)),
                period=data["period"],
                caveats=caveats,
            )
        choices.append(choice)

    bridge = _movement_voice_and_bridge(data, owner_labels)
    default_key = data.get("default_window", "week")
    initial = next((c for c in choices if c["id"] == default_key), choices[0])
    initial_bridge = bridge[initial["id"]]
    movement_bounds = {"period": data["period"]}
    if data.get("as_of"):
        movement_bounds["max_date"] = data["as_of"]
    if data.get("quarter_start"):
        movement_bounds["quarter_start"] = data["quarter_start"]
    if data.get("earliest_history_date"):
        movement_bounds["earliest_history_date"] = data["earliest_history_date"]
    card.update({
        "label_role": "Pipeline movement",
        "label_subject": "",
        "headline": initial_bridge["headline"],
        "support": initial_bridge["support"],
        "provenance": initial_bridge["range"],
        "chart_state": initial_bridge["state"],
        "bridge": bridge,
        "movement_bounds": movement_bounds,
        "full_headline": initial["full_headline"],
        "period_label": data["period"],
        "callout": initial["callout"],
        "stats": initial["stats"],
        "charts": initial["charts"],
        "notes": initial["notes"],
        "details": base_details,
        "explorer": {"label": "Timeframe", "control": "toggle", "default": initial["id"], "choices": choices},
        "table": {
            "columns": [
                {"key": "bucket", "label": "Bridge step"},
                {"key": "count", "label": "Deals"},
                {"key": "signed_amount", "label": "Amount"},
                {"key": "running_end", "label": "Running open"},
            ],
            "rows": rows,
        },
        "table_label": initial["table_label"],
    })
    if result is not None:
        card["meta"] = initial["meta"]
    return card


def _coverage_voice(rows, team, cov_thresholds, result, comp_plain, *, hide_comparison=False):
    """Analyst headline + support tagline for Pipeline coverage (required conversion vs benchmark + rep spread)."""
    target_x = float(cov_thresholds["on_track"])
    watch_x = float(cov_thresholds["watch"])
    team_cov = to_decimal(team.get("coverage"))
    open_pipe = to_decimal(team.get("open_pipeline"))
    rem_quota = to_decimal(team.get("remaining_quota"))

    if rem_quota is not None and rem_quota <= 0:
        open_txt = f"{fmt.money(open_pipe)} " if open_pipe is not None else ""
        return (
            _fit_headline([f"Goal met; {open_txt}open pipeline is pure upside."]),
            "Every remaining conversion adds over-attainment above the period target.",
        )

    req_conv = (rem_quota / open_pipe * Decimal(100)) if (open_pipe and open_pipe > 0 and rem_quota and rem_quota > 0) else None
    stlq_conv = None if hide_comparison else to_decimal(team.get("comparison_conversion_pct"))
    overall_wr = to_decimal((((result or {}).get("views") or {}).get("where_we_win") or {}).get("overall", {}).get("win_rate_pct"))
    bench_conv = stlq_conv if stlq_conv is not None else overall_wr
    bench_lbl = f"{comp_plain}’s conversion" if stlq_conv is not None else "historical win rate"

    cushion = (open_pipe - rem_quota * Decimal(str(target_x))) if (open_pipe is not None and rem_quota is not None and rem_quota > 0) else None
    rep_covs = [r for r in rows if r.get("rep") != "team" and r.get("coverage") is not None]
    thin_reps = [r for r in rep_covs if float(r["coverage"]) < watch_x]
    under_target = [r for r in rep_covs if float(r["coverage"]) < target_x]

    if team_cov is not None and float(team_cov) >= target_x:
        if len(rep_covs) >= 2 and (len(thin_reps) >= 1 or len(under_target) * 2 >= len(rep_covs)):
            n_thin = len(under_target)
            verb_thin = "is" if n_thin == 1 else "are"
            headline = _fit_headline([
                f"Team clears {target_x:.1f}x, but {n_thin} of {len(rep_covs)} reps {verb_thin} thin.",
                f"Team clears {target_x:.1f}x, though rep coverage is uneven.",
            ])
            if req_conv is not None and bench_conv is not None:
                if req_conv > bench_conv:
                    support = f"Plan needs {fmt.pct(req_conv)} conversion vs {fmt.pct(bench_conv)} {bench_lbl}, so top books must offset thin coverage."
                else:
                    support = f"Hitting plan needs {fmt.pct(req_conv)} conversion vs {fmt.pct(bench_conv)} {bench_lbl}, though coverage leans heavily on top reps."
            elif cushion is not None and cushion > 0:
                books_word = "book sits" if n_thin == 1 else "books sit"
                support = f"Top reps carry the {fmt.money(cushion)} buffer while {n_thin} {books_word} below {target_x:.1f}x."
            else:
                reps_word = "rep sits" if n_thin == 1 else "reps sit"
                support = f"{n_thin} of {len(rep_covs)} quota-carrying {reps_word} below {target_x:.1f}x coverage."
            return headline, support

        if cushion is not None and cushion > 0:
            headline = _fit_headline([
                f"Coverage clears {target_x:.1f}x with a {fmt.money(cushion)} pipeline buffer.",
                f"Coverage clears the {target_x:.1f}x target at {fmt.multiple(team_cov)}.",
            ])
        else:
            headline = _fit_headline([f"Coverage sits right on the {target_x:.1f}x target."])

        if req_conv is not None and bench_conv is not None:
            gap_pts = bench_conv - req_conv
            if gap_pts >= Decimal("4"):
                support = f"Only {fmt.pct(req_conv)} of open pipeline needs to convert vs {fmt.pct(bench_conv)} {bench_lbl}, leaving real slippage cushion."
            elif gap_pts >= Decimal("-2"):
                support = f"Hitting plan requires {fmt.pct(req_conv)} conversion vs {fmt.pct(bench_conv)} {bench_lbl}, leaving thin margin for slippage."
            else:
                support = f"Even at {fmt.multiple(team_cov)}, plan requires {fmt.pct(req_conv)} conversion vs {fmt.pct(bench_conv)} {bench_lbl}; deal quality is critical."
        elif req_conv is not None:
            support = f"Closing the remaining {fmt.money(rem_quota)} requires {fmt.pct(req_conv)} of open pipeline to convert."
        else:
            support = f"{fmt.money(open_pipe)} open pipeline clears the {target_x:.1f}x coverage target."
        return headline, support

    # Team below target
    shortfall = abs(cushion) if (cushion is not None and cushion < 0) else None
    if shortfall is not None:
        headline = _fit_headline([
            f"Pipeline sits {fmt.money(shortfall)} short of the {target_x:.1f}x target.",
            f"Coverage trails {target_x:.1f}x at {fmt.multiple(team_cov)}.",
        ])
    else:
        headline = _fit_headline([f"Coverage trails the {target_x:.1f}x target at {fmt.multiple(team_cov)}."])

    if req_conv is not None and bench_conv is not None:
        if req_conv > bench_conv:
            support = f"Plan requires {fmt.pct(req_conv)} conversion vs {fmt.pct(bench_conv)} {bench_lbl}; net-new pipeline creation is needed to close the gap."
        else:
            support = f"Coverage is light at {fmt.multiple(team_cov)}, though {fmt.pct(req_conv)} required conversion sits below {fmt.pct(bench_conv)} {bench_lbl}."
    elif req_conv is not None:
        support = f"Hitting plan requires {fmt.pct(req_conv)} of open pipeline to convert without fresh creation."
    else:
        support = f"Open pipeline sits below {target_x:.1f}x coverage; focus on qualified pipeline creation."
    return headline, support


def _sales_trends_voice(data, result):
    """2x2 Deal Size x Sales Cycle analyst headlines & support taglines for Sales cycle & deal size."""
    rows = data.get("rows") or []
    last_closed = rows[-2] if len(rows) >= 2 else (rows[-1] if rows else {})
    trends = data.get("trends") or {}
    size_t = trends.get("average_deal_size") or {}
    cyc_t = trends.get("median_cycle_days") or {}
    size_chg = to_decimal(size_t.get("change_pct"))
    size_mat = bool(size_t.get("noticeable"))
    cyc_chg = to_decimal(cyc_t.get("change_pct"))
    cyc_mat = bool(cyc_t.get("noticeable"))
    avg_sz = to_decimal(last_closed.get("average_deal_size"))
    med_cyc = to_decimal(last_closed.get("median_cycle_days"))
    q_lbl = last_closed.get("quarter") or "last quarter"

    overview = (result.get("overview") or {}) if isinstance(result, dict) else {}
    q_days = int((overview.get("calendar") or {}).get("days") or 90)
    goal = overview.get("goal") if isinstance(overview.get("goal"), Mapping) else None
    rem_quota = to_decimal(goal.get("remaining_quota")) if (goal and not goal.get("sample")) else None

    # --- Single metric: Sales cycle ---
    cyc_n = int(last_closed.get("cycle_sample_count") or 0)
    if cyc_chg is not None:
        if cyc_mat and cyc_chg < 0:
            cyc_h = _fit_headline([f"Sales cycles tightened {fmt.pct(abs(cyc_chg))} vs prior four quarters."])
        elif cyc_mat and cyc_chg > 0:
            cyc_h = _fit_headline([f"Sales cycles stretched {fmt.pct(cyc_chg)} vs prior four quarters."])
        else:
            cyc_h = _fit_headline([f"Median sales cycle held steady at {fmt.days_text(med_cyc)}." if med_cyc is not None else "Median sales cycle held steady."])
    elif med_cyc is not None and 2 <= cyc_n < 5:
        cyc_h = _fit_headline([f"Median sales cycle is {fmt.days_text(med_cyc)} in {q_lbl} (low sample, n={cyc_n})."])
    else:
        cyc_h = "Median sales cycle needs more history for a trend."

    if med_cyc is not None:
        if med_cyc >= Decimal(q_days):
            cyc_s = f"At {fmt.days_text(med_cyc)}, typical deals span past a {q_days}-day quarter; late creation mainly feeds next quarter."
        elif med_cyc <= Decimal(q_days) / Decimal(2):
            cyc_s = f"At {fmt.days_text(med_cyc)}, deals turn inside half a quarter, keeping in-quarter creation impactful."
        else:
            cyc_s = f"At {fmt.days_text(med_cyc)}, deals created after mid-quarter rarely close before quarter end."
    else:
        cyc_s = ""

    # --- Single metric: Deal size ---
    sz_n = int(last_closed.get("amount_sample_count") or 0)
    if size_chg is not None:
        if size_mat and size_chg > 0:
            sz_h = _fit_headline([f"Average deal size rose {fmt.pct(size_chg)} vs prior four quarters."])
        elif size_mat and size_chg < 0:
            sz_h = _fit_headline([f"Average deal size fell {fmt.pct(abs(size_chg))} vs prior four quarters."])
        else:
            sz_h = _fit_headline([f"Average deal size held steady near {fmt.money(avg_sz)}." if avg_sz is not None else "Average deal size held steady."])
    elif avg_sz is not None and 2 <= sz_n < 5:
        sz_h = _fit_headline([f"Average deal size is {fmt.money(avg_sz)} in {q_lbl} (low sample, n={sz_n})."])
    else:
        sz_h = "Average deal size needs more history for a trend."

    if avg_sz is not None and avg_sz > 0 and rem_quota is not None and rem_quota > 0:
        est_wins = max(1, round(float(rem_quota) / float(avg_sz)))
        sz_s = f"At {q_lbl}’s {fmt.money(avg_sz)} average, clearing the remaining {fmt.money(rem_quota)} takes roughly {est_wins:,} wins."
    elif avg_sz is not None:
        wins_cnt = int(last_closed.get("won_count") or 0)
        sz_s = f"Wins averaged {fmt.money(avg_sz)} in {q_lbl}" + (f" across {wins_cnt:,} closed-won deals." if wins_cnt else ".")
    else:
        sz_s = ""

    # --- Combined 2x2 Velocity Matrix: Both metrics ---
    span_clause = (
        ", though new deals still span past one quarter"
        if (med_cyc is not None and med_cyc >= Decimal(q_days))
        else ""
    )
    cyc_adj = f"{int(round(float(med_cyc)))}-day" if med_cyc is not None else ""
    if size_chg is not None or cyc_chg is not None:
        sz_up = bool(size_mat and size_chg is not None and size_chg > 0)
        sz_dn = bool(size_mat and size_chg is not None and size_chg < 0)
        cy_dn = bool(cyc_mat and cyc_chg is not None and cyc_chg < 0)
        cy_up = bool(cyc_mat and cyc_chg is not None and cyc_chg > 0)

        if sz_up and cy_dn:
            both_h = _fit_headline([f"Deals are {fmt.pct(size_chg)} larger and closing {fmt.pct(abs(cyc_chg))} faster."])
            if med_cyc is not None and med_cyc >= Decimal(q_days):
                both_s = f"Rare velocity lift across larger tickets, though {cyc_adj} cycles mean new deals still span past one quarter."
            else:
                both_s = f"Rare velocity lift: average wins climbed to {fmt.money(avg_sz)} while close cycles tightened to {fmt.days_text(med_cyc)}."
        elif sz_up and cy_up:
            both_h = _fit_headline(["Larger deals are stretching the sales cycle."])
            both_s = f"Average wins climbed {fmt.pct(size_chg)} to {fmt.money(avg_sz)}, but {cyc_adj} cycles ({fmt.pct(cyc_chg, signed=True)}) require earlier creation."
        elif sz_up:
            both_h = _fit_headline([f"Deal size jumped {fmt.pct(size_chg)} without slowing closes."])
            both_s = f"Wins averaged {fmt.money(avg_sz)} while cycles held near {fmt.days_text(med_cyc)}, expanding ACV without cycle drag{span_clause}."
        elif sz_dn and cy_dn:
            both_h = _fit_headline([f"Deals are smaller but turning {fmt.pct(abs(cyc_chg))} faster."])
            both_s = f"Average wins fell to {fmt.money(avg_sz)} on {cyc_adj} cycles; hitting bookings goals now relies on higher volume."
        elif sz_dn and cy_up:
            both_h = _fit_headline(["Deals are shrinking while close cycles stretch."])
            both_s = f"Average wins fell {fmt.pct(abs(size_chg))} to {fmt.money(avg_sz)} as cycles lengthened to {fmt.days_text(med_cyc)}, compressing sales velocity."
        elif sz_dn:
            both_h = _fit_headline([f"Average deal size fell {fmt.pct(abs(size_chg))} with steady cycles."])
            both_s = f"At {fmt.money(avg_sz)} per win and {fmt.days_text(med_cyc)} to close, plan requires more wins to offset smaller tickets."
        elif cy_dn:
            both_h = _fit_headline([f"Sales cycles tightened {fmt.pct(abs(cyc_chg))} on steady deal sizes."])
            both_s = f"Median close dropped to {fmt.days_text(med_cyc)} while ACV held near {fmt.money(avg_sz)}, accelerating bookings velocity."
        elif cy_up:
            both_h = _fit_headline([f"Close cycles stretched {fmt.pct(cyc_chg)} without larger deal sizes."])
            both_s = f"Deals now take {fmt.days_text(med_cyc)} at a flat {fmt.money(avg_sz)} ACV, pulling pipeline creation deadlines earlier."
        else:
            both_h = _fit_headline(["Deal size and sales cycle are holding steady."])
            if avg_sz is not None and med_cyc is not None:
                both_s = f"Wins average {fmt.money(avg_sz)} on a {cyc_adj} cycle; growth must come from volume or conversion{span_clause}."
            else:
                both_s = sz_s or cyc_s
    else:
        both_h = sz_h if (avg_sz is not None and 2 <= sz_n < 5) else (cyc_h if (med_cyc is not None and 2 <= cyc_n < 5) else "")
        both_s = sz_s or cyc_s

    return {
        "both": (both_h, both_s),
        "median_cycle_days": (cyc_h, cyc_s),
        "average_deal_size": (sz_h, sz_s),
    }


def build_card(result, metric):
    with fmt.currency_context(_currency_of(result)):
        return _build_card_inner(result, metric)


def _build_card_inner(result, metric):
    spec = METRICS[metric]
    data = result["views"][spec["view"]]
    state = data["display_state"]
    period_label = (
        data["period"] if metric == "pipeline_movement"
        else result["views"]["sales_trends"]["rows"][-1]["quarter"] if metric in {"pacing", "coverage"}
        else "8Q + QTD" if metric in {"sales_trends", "median_deal_size"}
        else "Trailing 4Q"
    )
    card = {"id": metric, "title": LABELS[metric], "headline": _ensure_period(data["dashboard_headline"]),
            "full_headline": data["headline"], "state": state, "charts": [], "notes": [], "stats": [], "quality": [],
            "period_label": period_label,
            "callout": _callout_line(result),
            "footer": f"{spec['definition_version']} · {result['pipeline_label']} · as of {result['as_of']} · n={data['deal_count']}"
                      + (" · demo data" if result["is_demo"] else "")}
    if metric == 'pacing' and data.get('metric_kind') == 'historical_pacing':
        card['footer'] = card['footer'].replace(spec['definition_version'], data['citation'])
        return pacing_card(card, data, result.get('owner_labels'), result=result)
    if metric == "pipeline_movement":
        return movement_card(card, data, result.get("owner_labels"), result=result)
    extra_caveats = []
    if metric in {"pacing", "coverage"}:
        rows = sorted(data["rows"], key=lambda r: (r["rep"] != "team", r["name"], r["rep"]))
        if metric == "pacing":
            columns = [("name", "Rep / team", "text"), ("attainment_pct", "Attainment", "percent"), ("pace_pct", "Pace", "percent"),
                       ("closed_won", "Won", "money"), ("quota", "Goal", "money")]
            marker = next((r["elapsed_fraction"]*100 for r in rows if r.get("elapsed_fraction") is not None), None)
            chart = bars(rows, key="attainment_pct", unit="percent", label="name", marker=marker)
            team = next((r for r in rows if r["rep"] == "team"), {})
            ctx = f"{display(team.get('closed_won'), 'money')} won / {display(team.get('quota'), 'money')} goal"
            card["stats"] = [{"value": display(team.get("attainment_pct"), "percent"),
                              "label": f"{_short_period(result['period'])} goal",
                              "context": ctx,
                              "tooltip": f"{ctx} · {result['period']}"}]
            if state == "no_goals":
                card["headline"] = "Add goals to unlock pacing."
            elif state == "ready" and team.get("attainment_pct") is not None:
                card["headline"] = f"{_short_period(result['period'])} at {display(team['attainment_pct'], 'percent')} of goal, {display(team.get('pace_pct'), 'percent')} pace."
            if state == "ready":
                card["charts"] = [chart]
                if chart.get("note"):
                    extra_caveats.append(chart["note"])
        else:
            columns = [("name", "Rep / team", "text"), ("coverage", "Now", "multiple"), ("comparison_coverage", "Prior", "multiple"),
                       ("open_pipeline", "Open pipeline", "money"), ("remaining_quota", "Remaining goal", "money"),
                       ("coverage_delta", "Coverage delta", "multiple"), ("comparison_conversion_pct", "STLX conversion", "percent"),
                       ("reason", "Unavailable reason", "text")]
            team = next((r for r in rows if r["rep"] == "team"), {})
            comparison = {"quarter": "STLQ", "month": "STLM", "year": "STLY"}.get(result.get("compare", "quarter"), "STLQ")
            comp_plain = {"quarter": "last quarter", "month": "last month", "year": "last year"}.get(result.get("compare", "quarter"), "last quarter")
            hide_comparison = bool(data.get("history_starts_date")) or all(r.get("comparison_coverage") is None for r in rows)
            chart = coverage_chart(rows, comparison, hide_comparison=hide_comparison)
            cov_thresholds = (result.get("overview") or {}).get("coverage_thresholds") or DEFAULT_COVERAGE_THRESHOLDS
            target_x = float(cov_thresholds["on_track"])
            team_cov = to_decimal(team.get("coverage"))
            if state == "no_goals":
                card["headline"] = "Add goals to unlock coverage."
                card["support"] = "Set goals with set_goals or goals.yaml to compare open pipeline against remaining quota."
                card["chart_state"] = "empty"
            elif team_cov is None:
                card["headline"] = "Pipeline coverage can’t be computed yet."
                card["support"] = team.get("reason") or "Remaining goal or snapshot history is missing for this period."
                card["chart_state"] = "cant_compute"
            else:
                card["headline"], card["support"] = _coverage_voice(
                    rows, team, cov_thresholds, result, comp_plain, hide_comparison=hide_comparison,
                )
                card["chart_state"] = "ready"
            card["label_role"] = "Pipeline coverage"
            card["label_subject"] = data.get("period", "")
            card["provenance"] = f"On track ≥ {target_x:.1f}x · Watch {float(cov_thresholds['watch']):.1f}–{target_x:.1f}x"
            ledger_rows = []
            for idx, r in enumerate(rows):
                if r["rep"] != "team" and r.get("quota") is None and not r.get("open_pipeline"):
                    continue
                rcov = to_decimal(r.get("coverage"))
                rstat = coverage_status_for(rcov, cov_thresholds)
                rdelta = None if hide_comparison else to_decimal(r.get("coverage_delta"))
                rmat = is_material_coverage(rdelta) if rdelta is not None else False
                ledger_rows.append({
                    "row_id": str(idx),
                    "name": "Team" if r["rep"] == "team" else str(r["name"]),
                    "is_team": r["rep"] == "team",
                    "open_disp": fmt.money(r.get("open_pipeline"), exact=True) if r.get("open_pipeline") is not None else "—",
                    "remaining_disp": fmt.money(r.get("remaining_quota"), exact=True) if r.get("remaining_quota") is not None else "—",
                    "coverage_disp": fmt.multiple(rcov) if rcov is not None else "—",
                    "delta_disp": fmt.multiple(rdelta, signed=True) if rdelta is not None else None,
                    "delta_material": rmat,
                    "delta_verdict": ("good" if rdelta > 0 else "bad") if (rdelta is not None and rmat) else None,
                    "status_label": STATUS_LABELS[rstat] if rstat else None,
                    "verdict": verdict_for(rstat),
                    "reason": r.get("reason"),
                })
            # Put reps first and Team total at bottom (ledger order matching components/Table).
            rep_part = [r for r in ledger_rows if not r["is_team"]]
            team_part = [r for r in ledger_rows if r["is_team"]]
            card["coverage_ledger"] = {
                "compare_label": f"vs {comp_plain.replace('quarter', 'qtr').replace('month', 'mo').replace('year', 'yr')}",
                "rows": [*rep_part, *team_part],
            }
            card["stats"] = coverage_stats(data, team, comparison)
            card["callout"] = _callout_line(result, history_starts_date=data.get("history_starts_date"))
            if state == "ready" or (state == "unavailable" and any(r.get("coverage") is not None for r in rows)):
                card["charts"] = [chart]
            extra_caveats.extend(_coverage_chart_caveats(rows, comparison))
            if data.get("history_starts_date"):
                extra_caveats.append(
                    f"Deal property history begins {_short_date(data['history_starts_date'])}; {comparison} comparison is unavailable."
                )
            vel = ((result.get("views") or {}).get("sales_trends") or {}).get("in_quarter_velocity")
            if isinstance(vel, Mapping) and vel.get("high_velocity"):
                share_pct = float(vel.get("in_quarter_share_pct") or 0)
                vel_note = (
                    f"High in-quarter velocity ({share_pct:.0f}% created & won in-quarter) — "
                    f"STLQ open-pipeline coverage can understate fast-turn bookings."
                )
                card["notes"].append(vel_note)
                extra_caveats.append(vel_note)
        card["table"] = table(data, columns, rows, result.get("owner_labels"))
    elif metric in {"sales_trends", "median_deal_size"}:
        columns = [("quarter", "Quarter", "text"), ("won_count", "Wins", "number")]
        chosen = [("median_deal_size", "Median deal size", "money")] if metric == "median_deal_size" else [
            ("median_cycle_days", "Median sales cycle", "days"), ("average_deal_size", "Average deal size", "money")]
        columns += chosen + [("amount_sample_count", "Amount n", "number"), ("cycle_sample_count", "Cycle n", "number")]
        card["table"] = table(data, columns, data["rows"], result.get("owner_labels"))
        card["label_role"] = "Median deal size" if metric == "median_deal_size" else "Sales cycle & deal size"
        card["label_subject"] = "8Q + QTD"
        card["provenance"] = ""
        card["chart_state"] = "ready" if state == "ready" else ("empty" if state == "no_closed_deals" else "cant_compute")
        if state == "ready":
            card["charts"] = [trend_chart(data, *entry) for entry in chosen]
            extra_caveats.extend(c["note"] for c in card["charts"] if c.get("note"))
        if metric == "sales_trends" and state == "ready":
            choices_voice = _sales_trends_voice(data, result)
            card["explorer"] = {"label": "Show", "default": "both", "choices": [
                {
                    "id": "both",
                    "label": "Both metrics",
                    "charts": card["charts"],
                    "row_ids": [r["id"] for r in card["table"]["rows"]],
                    "headline": choices_voice["both"][0] or card["headline"],
                    "support": choices_voice["both"][1],
                },
                {
                    "id": "median_cycle_days",
                    "label": "Sales cycle",
                    "charts": [card["charts"][0]],
                    "row_ids": [r["id"] for r in card["table"]["rows"]],
                    "headline": choices_voice["median_cycle_days"][0],
                    "support": choices_voice["median_cycle_days"][1],
                },
                {
                    "id": "average_deal_size",
                    "label": "Deal size",
                    "charts": [card["charts"][1]],
                    "row_ids": [r["id"] for r in card["table"]["rows"]],
                    "headline": choices_voice["average_deal_size"][0],
                    "support": choices_voice["average_deal_size"][1],
                },
            ]}
            card["headline"] = card["explorer"]["choices"][0]["headline"]
            card["support"] = card["explorer"]["choices"][0]["support"]
        if metric == "median_deal_size":
            last = data["rows"][-2]
            card["headline"] = f"{fmt.money(last['median_deal_size'])} median deal size in {_short_period(last['quarter'])}."
            card["full_headline"] = f"{display(last['median_deal_size'], 'money')} median in {last['quarter']}"
        card["notes"] = ["Hatched bar: current QTD in progress. Dotted rule: prior 4-quarter average."]
        plg = data.get("plg_zero_won")
        if isinstance(plg, Mapping) and plg.get("detected"):
            z_n = int(plg.get("zero_won_count") or 0)
            p_n = int(plg.get("priced_won_count") or 0)
            z_pct = float(plg.get("zero_share_pct") or 0)
            paid_n = int(plg.get("paid_won_count") or 0)
            paid_med = to_decimal(plg.get("paid_median_deal_size"))
            sym = fmt.currency_symbol(_currency_of(result))
            plg_msg = f"{z_n:,} of {p_n:,} closed-won deals ({z_pct:.0f}%) are {sym}0 (likely PLG trials/signups)"
            if paid_n > 0 and paid_med is not None:
                plg_msg += f"; paid-deal median is {fmt.money(paid_med)} across {paid_n:,} paid {'win' if paid_n == 1 else 'wins'}."
            else:
                plg_msg += "."
            card["notes"].append(plg_msg)
        for key, message in [("negative_cycle_count", "cycles excluded: close before create"), ("missing_amount_count", "wins missing amount")]:
            if data['excluded_values'][key]:
                card["quality"].append(f"{data['excluded_values'][key]} {message}")
    else:
        rows = win_rows(data, spec["dimensions"])
        columns = [("dimension", "Dimension", "text"), ("value", "Group", "text"), ("win_rate_pct", "Win rate", "percent"),
                   ("won_count", "Wins", "number"), ("closed_count", "Closed", "number"), ("won_amount", "Won", "money")]
        owner_labels = result.get("owner_labels", {})
        card["table"] = table(data, columns, rows, owner_labels)
        for t_row, src_row in zip(card["table"]["rows"], rows, strict=True):
            if src_row.get("win_rate_pct") is None and "win_rate_pct" in t_row["cells"]:
                n_closed = int(src_row.get("closed_count") or 0)
                t_row["cells"]["win_rate_pct"]["display"] = "n<2" if n_closed < 2 else ("n<5" if n_closed < 5 else "—")
        card["label_role"] = "Where we win" if metric == "where_we_win" else "Win rate by rep"
        card["label_subject"] = "Trailing 4Q"
        card["provenance"] = f"{data['overall']['closed_count']:,} closed deals"
        card["chart_state"] = "ready" if state == "ready" else ("empty" if state == "no_closed_deals" else "cant_compute")
        primary = "owner" if metric == "win_rate_by_rep" else data["chart_settings"]["dimension"]
        preferred = ["company_industry", "company_size", "deal_type", "owner", *spec["dimensions"]]
        dimensions = list(dict.fromkeys([primary, *preferred]))
        dimensions = [d for d in dimensions if d in spec["dimensions"]]
        best_primary = next((r for r in rows if r["dimension"] == primary and r["win_rate_pct"] is not None and r["value"] != "(missing)"), None)
        if metric == "where_we_win" and best_primary:
            name = _win_display_name(primary, best_primary["value"], owner_labels)
            card["headline"] = f"{text_label(name, 22)} wins {fmt.pct(best_primary['win_rate_pct'])} of closed deals."
        if metric == "win_rate_by_rep":
            best = next((r for r in sorted(rows, key=lambda r: -(r["win_rate_pct"] or 0))
                         if r["win_rate_pct"] is not None and r["value"] != "(missing)"), None)
            card["headline"] = f"Top rep wins {fmt.pct(best['win_rate_pct'])} on {best['closed_count']} closed deals." if best else "Too few closed deals to rank reps."
            card["full_headline"] = card["headline"]
        overall_ctx = f"{data['overall']['won_count']} won / {data['overall']['closed_count']} closed deals"
        overall_wr_eff, overall_wr_low = _effective_win_rate(data["overall"])
        stat_ctx = (
            f"{overall_ctx} · Low sample (n={data['overall']['closed_count']})"
            if overall_wr_low
            else overall_ctx
        )
        card["stats"] = [{"value": fmt.pct(overall_wr_eff), "label": "Overall",
                          "context": stat_ctx, "tooltip": f"Overall win rate · {stat_ctx}\nTrailing 4Q"}]
        all_win_records = detail_rows([*(data.get("lineage") or []), *(data.get("open_lineage") or [])], owner_labels)
        if all_win_records:
            card["records"] = {r["id"]: r for r in all_win_records}
        if metric == "where_we_win" and "trajectory" in data:
            card["default_lens"] = "momentum"
        if state == "ready":
            choices = [
                win_choice(
                    data,
                    rows,
                    dim,
                    owner_labels,
                    result=result,
                    card_footer=card["footer"],
                    period_label=period_label,
                    card_provenance=card["provenance"],
                    include_lenses=(metric == "where_we_win"),
                )
                for dim in dimensions
            ]
            card["explorer"] = {"label": "Break down by", "default": primary, "choices": choices}
            initial = next(choice for choice in choices if choice["id"] == primary)
            card["charts"] = initial["charts"]
            card["headline"] = initial["headline"]
            card["support"] = initial.get("support", "")
        card["notes"] = ["Current owner and company attributes. Select a group to inspect its contributing deals."]
        card["quality"] = [f"{f['dimension'].replace('_', ' ').title()}: {display(f['filled_pct'], 'percent')} filled ({f['status']})"
                           for f in data["field_coverage"] if f["dimension"] in spec["dimensions"] and f["status"] != "ok"]
    if state != "ready":
        if metric != "coverage":
            card["stats"] = []
        elif state == "no_goals":
            card["empty_heading"] = "Set goals to unlock quota coverage"
        card["notes"] = []
        if not card["charts"]:
            card["empty"] = (("Add a revenue goal to see attainment and pace for your team." if metric == "pacing" else
                              "Add a revenue goal to compare open pipeline with the amount left to close.") if state == "no_goals"
                             else f"No closed deals in {result['pipeline_label']} yet. Try another pipeline (Change)." if state == "no_closed_deals"
                             else data.get("reason") or data["headline"])
    count = len(card['table']['rows'])
    if metric == "coverage" and data.get("history_disclosure"):
        card["history_disclosure"] = deepcopy(data["history_disclosure"])
        card["source_basis"] = data["source_basis"]
        card["notes"].append(data["history_disclosure"]["note"])
        card["notes"].extend(data.get("context", {}).get("history_warnings", []))
        card["footer"] += " · reconstructed from HubSpot history"
    card["table_label"] = f"View data & source deals · {count} {'row' if count == 1 else 'rows'}"
    caveats = [
        *([] if card["full_headline"] == card["headline"] else [card["full_headline"]]),
        *card.get("notes", []),
        *card.get("quality", []),
        *extra_caveats,
        *(data.get("notes", []) if metric == "coverage" else []),
    ]
    card["meta"] = _meta_block(result, data, lineage=card["footer"], period=period_label, caveats=caveats)
    return card


def _updated_timestamp(result):
    raw = (result.get("freshness") or {}).get("hubspot_last_poll_at") or result.get("observed_at")
    if not isinstance(raw, str) or not raw:
        return None, None
    try:
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None, None
    if stamp.tzinfo is None:
        return None, None
    return stamp, raw


def _updated_label(result):
    stamp, _ = _updated_timestamp(result)
    if stamp is None:
        return None
    tz_name = validate_timezone((result.get("freshness") or {}).get("timezone")) or DEFAULT_TIMEZONE
    return format_updated_label(stamp, tz_name)


def _updated_relative(result):
    freshness = result.get("freshness") or {}
    if isinstance(freshness.get("updated_relative"), str) and freshness["updated_relative"]:
        return freshness["updated_relative"]
    stamp, _ = _updated_timestamp(result)
    if stamp is None:
        return None
    return format_relative_time(stamp, datetime.now(UTC))


CLOSED_STAGES = frozenset({"Closed won", "Closed lost"})
_CLOSED_STAGES_LOWER = frozenset({"closed won", "closed lost"})


def _deal_amount(deal):
    val = deal.get("amount")
    if val is None:
        val = (deal.get("revenue_fields") or {}).get("amount")
    return to_decimal(val)


def _close_day(value):
    if not value:
        return None
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return day(value)


def _open_pipeline_deals(deals):
    return [
        d for d in (deals or [])
        if str(d.get("dealstage") or "").strip()
        and str(d.get("dealstage") or "").strip().lower() not in _CLOSED_STAGES_LOWER
    ]


def _current_quarter_start(views) -> date | None:
    if not isinstance(views, dict):
        return None
    candidates = [
        (views.get("pipeline_movement") or {}).get("quarter_start"),
        (((views.get("pacing") or {}).get("periods") or {}).get("current") or {}).get("start"),
    ]
    trend_rows = (views.get("sales_trends") or {}).get("rows") or []
    if trend_rows and isinstance(trend_rows[-1], dict):
        candidates.append(trend_rows[-1].get("start"))
    for raw in candidates:
        parsed = _close_day(raw)
        if parsed is not None:
            return parsed
    return None


def _current_quarter_end(views) -> date | None:
    if not isinstance(views, dict):
        return None
    q_start = _current_quarter_start(views)
    if q_start is not None:
        return shift_quarter(q_start, 1) - timedelta(days=1)
    candidates = [
        (((views.get("pacing") or {}).get("periods") or {}).get("current") or {}).get("end"),
    ]
    trend_rows = (views.get("sales_trends") or {}).get("rows") or []
    if trend_rows and isinstance(trend_rows[-1], dict):
        candidates.append(trend_rows[-1].get("end"))
    for raw in candidates:
        parsed = _close_day(raw)
        if parsed is not None:
            return parsed
    return None


_ACTIVITY_TS_KEYS = (
    "notes_last_contacted",
    "notes_last_updated",
    "hs_latest_meeting_activity",
)
_STALE_CONTACT_DAYS = 14
_COMMIT_CATEGORIES = frozenset({"commit", "best_case", "best case"})
_LATE_STAGE_TOKENS = (
    "commit",
    "negotiat",
    "contract",
    "proposal",
    "decision",
    "closing",
    "verbal",
)


def _parse_activity_day(raw) -> date | None:
    if raw in (None, ""):
        return None
    stamp = parse_instant(raw)
    if stamp is not None:
        return day(stamp)
    return _close_day(raw)


def _latest_deal_activity_day(deal: Mapping, activity_by_id: Mapping | None = None) -> date | None:
    candidates: list[date] = []
    sources: list[Mapping] = []
    cf = deal.get("custom_fields")
    if isinstance(cf, Mapping):
        sources.append(cf)
    if isinstance(activity_by_id, Mapping):
        hid = str(deal.get("hubspot_id") or "")
        ext = activity_by_id.get(hid)
        if isinstance(ext, Mapping):
            sources.append(ext)
    sources.append(deal)
    for src in sources:
        for key in _ACTIVITY_TS_KEYS:
            parsed = _parse_activity_day(src.get(key))
            if parsed is not None:
                candidates.append(parsed)
    return max(candidates) if candidates else None


def _is_late_stage_or_commit(deal: Mapping) -> bool:
    fcat = str(deal.get("forecast_category") or "").strip().lower()
    if fcat in _COMMIT_CATEGORIES:
        return True
    stage = str(deal.get("dealstage") or "").strip().lower()
    return any(tok in stage for tok in _LATE_STAGE_TOKENS)


def _stale_contact_open_deals(views, pipeline_deals, as_of_day: date, activity_by_id=None):
    """Identify stale active-quarter or Commit/late-stage open deals (>14d since last contact).

    Strictly silent (returns empty list) when the portal has 0 populated activity timestamps
    across pipeline_deals, preventing false alarms on portals that do not log HubSpot activities.
    """
    deals_list = list(pipeline_deals or ())
    if not deals_list:
        return []
    if not any(_latest_deal_activity_day(d, activity_by_id) is not None for d in deals_list):
        return []

    open_deals = _open_pipeline_deals(deals_list)
    if not open_deals:
        return []
    open_with_activity = sum(
        1 for d in open_deals if _latest_deal_activity_day(d, activity_by_id) is not None
    )
    high_activity_adoption = open_with_activity * 2 >= len(open_deals)

    q_start = _current_quarter_start(views)
    q_end = _current_quarter_end(views)

    stale = []
    for deal in open_deals:
        cday = _close_day(deal.get("closedate"))
        in_active_quarter = (
            cday is not None
            and (q_start is None or cday >= q_start)
            and (q_end is None or cday <= q_end)
        )
        if not (in_active_quarter or _is_late_stage_or_commit(deal)):
            continue
        last_act = _latest_deal_activity_day(deal, activity_by_id)
        if last_act is not None:
            days_stale = (as_of_day - last_act).days
            if days_stale > _STALE_CONTACT_DAYS:
                stale.append((deal, _deal_amount(deal), days_stale, last_act))
        elif high_activity_adoption:
            created = _close_day(deal.get("createdate"))
            if created is not None:
                days_since_create = (as_of_day - created).days
                if days_since_create > _STALE_CONTACT_DAYS:
                    stale.append((deal, _deal_amount(deal), days_since_create, None))
    stale.sort(key=lambda item: (-(item[1] or Decimal(0)), -item[2], str(item[0].get("hubspot_id", ""))))
    return stale


def _normalize_theme(raw_theme):
    if raw_theme is None:
        return None
    if isinstance(raw_theme, dict) and "colors" in raw_theme and "css_vars" in raw_theme:
        extracted = {
            k: raw_theme[k]
            for k in ("preset", "brand_name", "subtitle", "logo_data_uri")
            if raw_theme.get(k) is not None
        }
        colors = raw_theme.get("colors")
        if isinstance(colors, dict):
            for field in COLOR_OVERRIDE_FIELDS:
                if colors.get(field) is not None:
                    extracted[field] = colors[field]
        return resolve_theme(extracted)
    return resolve_theme(raw_theme)


def _kpi(kpi_id, label, value, context, *, delta=None, tone="neutral", detail=None, metric=None):
    item = {"id": kpi_id, "label": label, "value": value, "tone": tone, "context": context}
    if delta:
        item["delta"] = delta
    if detail:
        item["detail"] = detail
    if metric:
        item["metric"] = metric
    return item


def build_executive_kpis(views, *, pipeline_deals=None, has_goals=False):
    """Server-computed executive scorecard derived strictly from governed views & synced deals."""
    kpis = []

    # 1. QTD Closed Won (pacing view)
    pacing = views.get("pacing") or {}
    qtd_won_amount = None
    if pacing.get("metric_kind") == "historical_pacing":
        elapsed = (pacing.get("alignments") or {}).get("elapsed_days") or {}
        cur_series = (elapsed.get("series") or {}).get("current") or []
        if pacing.get("status") == "ok" and cur_series:
            last_pt = cur_series[-1]
            qtd_won_amount = to_decimal(last_pt.get("bookings"))
            won_count = int(last_pt.get("won_count") or 0)
            change_pct = to_decimal(elapsed.get("change_pct"))
            compared = elapsed.get("comparison")
            comp_label = "prior Q" if compared == "previous_quarter" else "STLY"
            delta = f"{change_pct:+.1f}% vs {comp_label}" if change_pct is not None else None
            tone = (
                "positive" if change_pct is not None and change_pct > 0
                else "adverse" if change_pct is not None and change_pct < 0
                else "neutral"
            )
            kpis.append(_kpi(
                "qtd_won",
                "QTD Closed Won",
                display(qtd_won_amount, "money"),
                f"{pacing.get('period', '')} · {won_count:,} {'win' if won_count == 1 else 'wins'}".strip(" ·"),
                delta=delta,
                tone=tone,
                detail=elapsed.get("scope"),
                metric="pacing",
            ))
        else:
            kpis.append(_kpi(
                "qtd_won",
                "QTD Closed Won",
                "Unavailable",
                pacing.get("reason") or "Incomplete bookings data",
                metric="pacing",
            ))
    else:
        team_pacing = next((r for r in pacing.get("rows", []) if r.get("rep") == "team"), None)
        if team_pacing and team_pacing.get("closed_won") is not None:
            qtd_won_amount = to_decimal(team_pacing.get("closed_won"))
            pace_pct = to_decimal(team_pacing.get("pace_pct"))
            delta = f"{pace_pct:.1f}% of pace" if pace_pct is not None else None
            tone = (
                "positive" if pace_pct is not None and pace_pct >= 100
                else "adverse" if pace_pct is not None and pace_pct < 85
                else "neutral"
            )
            kpis.append(_kpi(
                "qtd_won",
                "QTD Closed Won",
                display(qtd_won_amount, "money"),
                f"{pacing.get('period', '')} closed won".strip(),
                delta=delta,
                tone=tone,
                metric="pacing",
            ))
        else:
            kpis.append(_kpi("qtd_won", "QTD Closed Won", "Unavailable", "No closed-won total available", metric="pacing"))

    # 2. Open Pipeline (pipeline_movement week window, or fallback to current open / synced open deals)
    movement = views.get("pipeline_movement") or {}
    week = (movement.get("windows") or {}).get("week") or {}
    mov_period = movement.get("period") or pacing.get("period") or ""
    open_amount = None
    if week.get("status") == "ok":
        open_amount = to_decimal(week.get("end_open"))
        open_count = int(week.get("end_open_count") or 0)
        hist_start = week.get("history_starts_date")
        net = None if hist_start else to_decimal(week.get("net_change"))
        tone = (
            "positive" if net is not None and net > 0
            else "adverse" if net is not None and net < 0
            else "neutral"
        )
        kpis.append(_kpi(
            "open_pipeline",
            "Open Pipeline",
            display(open_amount, "money"),
            f"{mov_period} · {open_count:,} open {'deal' if open_count == 1 else 'deals'}".strip(" ·"),
            delta=f"{display(net, 'signed_money')} this week" if net is not None else None,
            tone=tone,
            detail=(
                f"History starts {_short_day_month(hist_start)}"
                if hist_start
                else f"From {display(week.get('start_open'), 'money')} start open"
            ),
            metric="pipeline_movement",
        ))
    elif week.get("current_open") is not None:
        open_amount = to_decimal(week.get("current_open"))
        open_count = int(week.get("current_open_count") or 0)
        kpis.append(_kpi(
            "open_pipeline",
            "Open Pipeline",
            display(open_amount, "money"),
            f"{mov_period} · {open_count:,} open {'deal' if open_count == 1 else 'deals'}".strip(" ·"),
            detail="History syncing" if week.get("history_syncing") else "Weekly delta unavailable",
            metric="pipeline_movement",
        ))
    else:
        open_deals = _open_pipeline_deals(pipeline_deals)
        priced = [(d, amt) for d in open_deals if (amt := _deal_amount(d)) is not None]
        if priced:
            open_amount = sum((amt for _, amt in priced), Decimal(0))
            kpis.append(_kpi(
                "open_pipeline",
                "Open Pipeline",
                display(open_amount, "money"),
                f"{len(priced):,} open {'deal' if len(priced) == 1 else 'deals'} in pipeline",
                detail="Weekly delta unavailable",
                metric="pipeline_movement",
            ))
        else:
            kpis.append(_kpi(
                "open_pipeline",
                "Open Pipeline",
                "Unavailable",
                "No open deals with usable amounts",
                metric="pipeline_movement",
            ))

    # 3. Win Rate (where_we_win trailing 4Q + momentum delta when available)
    www = views.get("where_we_win") or {}
    overall = www.get("overall") or {}
    traj = www.get("trajectory") if isinstance(www.get("trajectory"), dict) else {}
    win_rate = to_decimal(overall.get("win_rate_pct"))
    low_win_rate = to_decimal(overall.get("low_sample_win_rate_pct")) if win_rate is None else None
    won_c = int(overall.get("won_count") or 0)
    closed_c = int(overall.get("closed_count") or 0)
    if win_rate is not None:
        wr_delta = to_decimal(traj.get("win_rate_delta_pts"))
        wr_mat = bool(traj.get("win_rate_delta_material"))
        short_base = str(traj.get("short_base") or "prior 2q")
        delta = (f"{wr_delta:+.1f} pts vs {short_base}" if wr_delta else f"0.0 pts vs {short_base}") if wr_delta is not None else None
        tone = (
            "positive" if wr_delta is not None and wr_delta > 0 and wr_mat
            else "adverse" if wr_delta is not None and wr_delta < 0 and wr_mat
            else "neutral"
        )
        kpis.append(_kpi(
            "win_rate",
            "Win Rate",
            display(win_rate, "percent"),
            f"{won_c:,} won / {closed_c:,} closed",
            delta=delta,
            tone=tone,
            detail="Trailing 4Q",
            metric="where_we_win",
        ))
    elif low_win_rate is not None:
        kpis.append(_kpi(
            "win_rate",
            "Win Rate",
            display(low_win_rate, "percent"),
            f"{won_c:,} won / {closed_c:,} closed",
            tone="neutral",
            detail=f"Low sample (n={closed_c:,}) · Trailing 4Q",
            metric="where_we_win",
        ))
    else:
        ctx = f"{closed_c:,} closed {'deal' if closed_c == 1 else 'deals'} (need 5+)" if closed_c >= 2 else (
            f"{closed_c:,} closed deal (need 2+)" if closed_c == 1 else "No closed deals in trailing 4Q"
        )
        kpis.append(_kpi("win_rate", "Win Rate", "Unavailable", ctx, detail="Trailing 4Q", metric="where_we_win"))

    # 4. Avg Deal Size (or Median Cycle when deal size is unavailable)
    trends_view = views.get("sales_trends") or {}
    trend_rows = trends_view.get("rows") or []
    trends_meta = trends_view.get("trends") or {}
    last_closed = trend_rows[-2] if len(trend_rows) >= 2 else None
    qtd_row = trend_rows[-1] if trend_rows else None
    size_row = (
        last_closed if last_closed and last_closed.get("average_deal_size") is not None
        else qtd_row if qtd_row and qtd_row.get("average_deal_size") is not None
        else None
    )
    if size_row is not None:
        is_closed_q = size_row is last_closed
        size_trend = trends_meta.get("average_deal_size") or {}
        chg = to_decimal(size_trend.get("change_pct")) if is_closed_q else None
        low_chg = (
            to_decimal(size_trend.get("low_sample_change_pct"))
            if (chg is None and is_closed_q and size_trend.get("low_sample"))
            else None
        )
        delta = (
            f"{chg:+.1f}% vs prior 4Q"
            if chg is not None
            else (
                f"{low_chg:+.1f}% vs prior {int(size_trend.get('low_sample_quarters') or 1)}Q (low sample)"
                if low_chg is not None
                else None
            )
        )
        tone = (
            "positive" if chg is not None and chg > 0 and size_trend.get("noticeable")
            else "adverse" if chg is not None and chg < 0 and size_trend.get("noticeable")
            else "neutral"
        )
        q_label = f"{size_row['quarter']} QTD" if size_row.get("quarter_to_date") else size_row["quarter"]
        n_amt = int(size_row.get("amount_sample_count") or 0)
        detail_bits = []
        if 2 <= n_amt < 5 and chg is None:
            detail_bits.append(f"Low sample (n={n_amt:,})")
        if size_row.get("median_cycle_days") is not None:
            detail_bits.append(f"Median cycle {display(size_row['median_cycle_days'], 'days')}")
        cycle_detail = " · ".join(detail_bits) if detail_bits else None
        kpis.append(_kpi(
            "avg_deal_size",
            "Avg Deal Size",
            display(size_row["average_deal_size"], "money"),
            f"{q_label} · n={n_amt:,} {'win' if n_amt == 1 else 'wins'}",
            delta=delta,
            tone=tone,
            detail=cycle_detail,
            metric="where_we_win",
        ))
    else:
        cycle_row = (
            last_closed if last_closed and last_closed.get("median_cycle_days") is not None
            else qtd_row if qtd_row and qtd_row.get("median_cycle_days") is not None
            else None
        )
        if cycle_row is not None:
            is_closed_q = cycle_row is last_closed
            cyc_trend = trends_meta.get("median_cycle_days") or {}
            chg = to_decimal(cyc_trend.get("change_pct")) if is_closed_q else None
            low_chg = (
                to_decimal(cyc_trend.get("low_sample_change_pct"))
                if (chg is None and is_closed_q and cyc_trend.get("low_sample"))
                else None
            )
            delta = (
                f"{chg:+.1f}% vs prior 4Q"
                if chg is not None
                else (
                    f"{low_chg:+.1f}% vs prior {int(cyc_trend.get('low_sample_quarters') or 1)}Q (low sample)"
                    if low_chg is not None
                    else None
                )
            )
            tone = (
                "positive" if chg is not None and chg < 0 and cyc_trend.get("noticeable")
                else "adverse" if chg is not None and chg > 0 and cyc_trend.get("noticeable")
                else "neutral"
            )
            q_label = f"{cycle_row['quarter']} QTD" if cycle_row.get("quarter_to_date") else cycle_row["quarter"]
            n_cyc = int(cycle_row.get("cycle_sample_count") or 0)
            cyc_det = f"Low sample (n={n_cyc:,})" if (2 <= n_cyc < 5 and chg is None) else None
            kpis.append(_kpi(
                "median_cycle",
                "Median Cycle",
                display(cycle_row["median_cycle_days"], "days"),
                f"{q_label} · n={n_cyc:,} {'win' if n_cyc == 1 else 'wins'}",
                delta=delta,
                tone=tone,
                detail=cyc_det,
                metric="where_we_win",
            ))
        else:
            kpis.append(_kpi("avg_deal_size", "Avg Deal Size", "Unavailable", "No won deal amounts in window", metric="where_we_win"))

    # 5. Goal Coverage / Attainment (when goals exist) OR Open Pipeline Ratio (Day 1 with zero goals)
    cov = views.get("coverage") or {}
    cov_team = next((r for r in cov.get("rows", []) if r.get("rep") == "team"), {})
    if has_goals and (cov.get("display_state") == "ready" or cov_team.get("coverage") is not None):
        cov_val = to_decimal(cov_team.get("coverage"))
        if cov_val is not None:
            comp = {"quarter": "STLQ", "month": "STLM", "year": "STLY"}.get(cov.get("compare", "quarter"), "STLQ")
            hist_start = cov.get("history_starts_date")
            cov_delta = None if hist_start else to_decimal(cov_team.get("coverage_delta"))
            delta = (f"{cov_delta:+.1f}x vs {comp}" if cov_delta else f"0.0x vs {comp}") if cov_delta is not None else None
            tone = (
                "positive" if cov_delta is not None and cov_delta > 0
                else "adverse" if cov_delta is not None and cov_delta < 0
                else "neutral"
            )
            implied = cov_team.get("implied_attainment_pct")
            detail = (
                f"History starts {_short_day_month(hist_start)}"
                if hist_start
                else f"Implied {display(implied, 'percent')} attainment" if implied is not None else None
            )
            kpis.append(_kpi(
                "goal_coverage",
                "Pipeline Coverage",
                display(cov_val, "multiple"),
                f"{display(cov_team.get('remaining_quota'), 'money')} left to goal",
                delta=delta,
                tone=tone,
                detail=detail,
                metric="coverage",
            ))
        elif cov_team.get("quota") and cov_team.get("closed_won_to_date") is not None:
            quota_amt = to_decimal(cov_team["quota"])
            won_amt = to_decimal(cov_team["closed_won_to_date"])
            if quota_amt and quota_amt > 0 and won_amt is not None:
                att = (won_amt / quota_amt) * Decimal(100)
                kpis.append(_kpi(
                    "goal_attainment",
                    "Goal Attainment",
                    display(att, "percent"),
                    f"{display(won_amt, 'money')} / {display(quota_amt, 'money')} goal",
                    tone="positive" if att >= 100 else "neutral",
                    metric="coverage",
                ))
    elif has_goals:
        kpis.append(_kpi(
            "goal_coverage",
            "Pipeline Coverage",
            "Unavailable",
            cov.get("reason") or "Snapshot history unavailable",
            metric="coverage",
        ))
    elif open_amount is not None:
        # Day 1 with zero goals: Open Pipeline Ratio vs prior closed quarter (or QTD bookings)
        prior_won = None
        prior_label = None
        if last_closed is not None:
            candidate = to_decimal(last_closed.get("won_amount"))
            if candidate is None:
                candidate = to_decimal(last_closed.get("known_won_amount"))
            if candidate is not None and candidate > 0:
                prior_won = candidate
                prior_label = last_closed.get("quarter") or "prior Q"
        if prior_won is not None:
            ratio = open_amount / prior_won
            kpis.append(_kpi(
                "pipeline_ratio",
                "Open Pipe / Prior Q",
                display(ratio, "multiple"),
                f"{display(open_amount, 'money')} open / {display(prior_won, 'money')} {prior_label} won",
                detail="Add goals for quota coverage",
                metric="pipeline_movement",
            ))
        elif qtd_won_amount is not None and qtd_won_amount > 0:
            ratio = open_amount / qtd_won_amount
            kpis.append(_kpi(
                "pipeline_ratio",
                "Open Pipe / QTD Won",
                display(ratio, "multiple"),
                f"{display(open_amount, 'money')} open / {display(qtd_won_amount, 'money')} QTD won",
                detail="Add goals for quota coverage",
                metric="pipeline_movement",
            ))

    return kpis


def build_attention_signals(views, *, pipeline_deals, as_of, owner_labels=None, activity_by_id=None):
    """Up to 5 deterministic executive callouts with exact allowlisted source deal records."""
    owners = owner_labels or {}
    signals = []
    as_of_day = date.fromisoformat(as_of) if isinstance(as_of, str) else as_of
    www_open_urls = {
        str(d.get("hubspot_id", "")): d["url"]
        for d in ((views.get("where_we_win") or {}).get("open_lineage") or [])
        if d.get("hubspot_id") not in (None, "") and isinstance(d.get("url"), str)
    }

    # 1. Biggest slipped deals this week (pipeline_movement week window)
    movement = views.get("pipeline_movement") or {}
    week = (movement.get("windows") or {}).get("week") or {}
    slipped_entries = (
        ((movement.get("lineage") or {}).get("windows") or {})
        .get("week", {})
        .get("by_bucket", {})
        .get("slipped")
        or []
    )
    if week.get("status") == "ok" and slipped_entries:
        ranked_slipped = sorted(
            slipped_entries,
            key=lambda e: (-abs(to_decimal(e.get("impact")) or Decimal(0)), str(e.get("hubspot_id", ""))),
        )
        slipped_total = to_decimal(week.get("slipped"))
        if slipped_total is None:
            slipped_total = sum((abs(to_decimal(e.get("impact")) or Decimal(0)) for e in ranked_slipped), Decimal(0))
        top = ranked_slipped[0]
        top_name = top.get("name") or str(top.get("hubspot_id", ""))
        top_amt = abs(to_decimal(top.get("impact")) or Decimal(0))
        n = len(ranked_slipped)
        records = []
        for deal in ranked_slipped:
            start_amt = display(deal.get("start_amount"), "money") if deal.get("start_amount") is not None else "—"
            end_amt = display(deal.get("end_amount"), "money") if deal.get("end_amount") is not None else "—"
            start_owner = owners.get(deal.get("start_owner_email"), deal.get("start_owner_email")) or "Unassigned"
            end_owner = owners.get(deal.get("end_owner_email"), deal.get("end_owner_email")) or "Unassigned"
            end_stage = deal.get("end_stage") or (
                "Left pipeline" if deal.get("change_note") in ("Moved to another pipeline", "Removed from pipeline") else "—"
            )
            records.append({
                "id": str(deal.get("hubspot_id", "")),
                "name": deal.get("name") or str(deal.get("hubspot_id", "")),
                "amount": _transition(start_amt, end_amt),
                "stage": _transition(deal.get("start_stage"), end_stage),
                "closed": _transition(deal.get("start_closedate"), deal.get("end_closedate")),
                "owner": _transition(start_owner, end_owner),
            })
        signals.append({
            "id": "slipped_deals",
            "severity": "risk",
            "label": "Slipped this week",
            "title": f"{display(slipped_total, 'money')} slipped out of {week.get('period', 'quarter')}",
            "detail": f"{n:,} {'deal' if n == 1 else 'deals'} pushed this week · largest: {top_name} ({display(top_amt, 'money')})",
            "deal_ids": [str(e.get("hubspot_id", "")) for e in ranked_slipped],
            "records": records,
        })

    open_deals = _open_pipeline_deals(pipeline_deals)
    quarter_start = _current_quarter_start(views)

    # 2. Past-due & missing-closedate open deals (ordered by amount desc).
    # Open deals with missing close dates or close dates before quarter_start are excluded
    # from current-quarter pipeline coverage / movement and must be surfaced explicitly.
    hygiene_open = []
    for deal in open_deals:
        cday = _close_day(deal.get("closedate"))
        amt = _deal_amount(deal)
        if cday is None:
            hygiene_open.append((deal, amt, None, "missing"))
        elif quarter_start is not None and cday < quarter_start:
            hygiene_open.append((deal, amt, cday, "prior_quarter"))
        elif cday < as_of_day:
            hygiene_open.append((deal, amt, cday, "past_due"))
    if hygiene_open:
        hygiene_open.sort(key=lambda item: (-(item[1] or Decimal(0)), str(item[0].get("hubspot_id", ""))))
        known_amts = [amt for _, amt, _, _ in hygiene_open if amt is not None]
        total_past_due = sum(known_amts, Decimal(0))
        dated_days = [cday for _, _, cday, _ in hygiene_open if cday is not None]
        oldest = min(dated_days) if dated_days else None
        missing_items = [item for item in hygiene_open if item[3] == "missing"]
        prior_q_items = [item for item in hygiene_open if item[3] == "prior_quarter"]
        past_due_items = [item for item in hygiene_open if item[3] in ("past_due", "prior_quarter")]
        excluded_items = missing_items + prior_q_items
        n = len(hygiene_open)
        amt_suffix = f" ({display(total_past_due, 'money')})" if known_amts else ""
        if missing_items and not past_due_items:
            sig_label = "Missing dates"
            title = f"{n:,} open {'deal' if n == 1 else 'deals'} missing close date{amt_suffix}"
            detail = "Excluded from current-quarter pipeline until HubSpot close dates are set"
        elif missing_items and past_due_items:
            sig_label = "Date hygiene"
            title = f"{n:,} past-due / undated open {'deal' if n == 1 else 'deals'}{amt_suffix}"
            excl_amts = [amt for _, amt, _, _ in excluded_items if amt is not None]
            excl_val = f" ({display(sum(excl_amts, Decimal(0)), 'money')})" if excl_amts else ""
            detail = (
                f"{len(past_due_items):,} past due, {len(missing_items):,} missing close date · "
                f"{len(excluded_items):,}{excl_val} excluded from current-quarter pipeline"
            )
        elif prior_q_items:
            sig_label = "Past due"
            title = f"{n:,} past-due open {'deal' if n == 1 else 'deals'}{amt_suffix}"
            excl_amts = [amt for _, amt, _, _ in prior_q_items if amt is not None]
            excl_val = f" ({display(sum(excl_amts, Decimal(0)), 'money')})" if excl_amts else ""
            detail = (
                f"{len(prior_q_items):,}{excl_val} before quarter start ({quarter_start.isoformat()}) "
                f"excluded from current-quarter pipeline · oldest {oldest.isoformat()}"
            )
        else:
            sig_label = "Past due"
            title = f"{n:,} past-due open {'deal' if n == 1 else 'deals'}{amt_suffix}"
            detail = f"Open deals with close date before {as_of_day.isoformat()} · oldest {oldest.isoformat()}"
        normalized_records = [
            {
                **d,
                "amount": amt,
                **({"url": www_open_urls[str(d.get("hubspot_id", ""))]} if not d.get("url") and str(d.get("hubspot_id", "")) in www_open_urls else {}),
            }
            for d, amt, _, _ in hygiene_open
        ]
        signals.append({
            "id": "past_due_open",
            "severity": "risk",
            "label": sig_label,
            "title": title,
            "detail": detail,
            "deal_ids": [str(d.get("hubspot_id", "")) for d, _, _, _ in hygiene_open],
            "records": detail_rows(normalized_records, owners),
        })

    # 2b. Stale-contact open deals (>14d since last HubSpot contact/activity on active-quarter
    # or Commit/late-stage deals). Strictly silent when portal has 0 populated activity timestamps.
    stale_open = _stale_contact_open_deals(views, pipeline_deals, as_of_day, activity_by_id=activity_by_id)
    if stale_open:
        known_stale_amts = [amt for _, amt, _, _ in stale_open if amt is not None]
        total_stale_amt = sum(known_stale_amts, Decimal(0))
        max_days_stale = max(days_s for _, _, days_s, _ in stale_open)
        n_stale = len(stale_open)
        amt_suffix = f" ({display(total_stale_amt, 'money')})" if known_stale_amts else ""
        no_contact_cnt = sum(1 for _, _, _, last_a in stale_open if last_a is None)
        no_contact_bit = f" · {no_contact_cnt:,} with no logged contact" if no_contact_cnt else ""
        stale_records = [
            {
                **d,
                "amount": amt,
                **({"url": www_open_urls[str(d.get("hubspot_id", ""))]} if not d.get("url") and str(d.get("hubspot_id", "")) in www_open_urls else {}),
            }
            for d, amt, _, _ in stale_open
        ]
        signals.append({
            "id": "stale_contact_open",
            "severity": "watch",
            "label": "Stale contact",
            "title": f"{n_stale:,} stale open {'deal' if n_stale == 1 else 'deals'}{amt_suffix}",
            "detail": (
                f"Active-quarter or late-stage deals with >{_STALE_CONTACT_DAYS}d since last HubSpot activity "
                f"· oldest {max_days_stale:,}d ago{no_contact_bit}"
            ),
            "deal_ids": [str(d.get("hubspot_id", "")) for d, _, _, _ in stale_open],
            "records": detail_rows(stale_records, owners),
        })

    # 3. Pipeline concentration (>=5 open deals with positive amounts & top 3 >= 45% of open $)
    priced_open = [
        (deal, amt) for deal in open_deals
        if (amt := _deal_amount(deal)) is not None and amt > 0
    ]
    if len(priced_open) >= 5:
        priced_open.sort(key=lambda item: (-item[1], str(item[0].get("hubspot_id", ""))))
        total_open = sum((amt for _, amt in priced_open), Decimal(0))
        top3 = priced_open[:3]
        top3_total = sum((amt for _, amt in top3), Decimal(0))
        if total_open > 0 and (top3_total / total_open) >= Decimal("0.45"):
            share_pct = (top3_total / total_open) * Decimal(100)
            signals.append({
                "id": "pipeline_concentration",
                "severity": "watch",
                "label": "Concentration",
                "title": f"Top 3 deals hold {display(share_pct, 'percent')} of open pipeline",
                "detail": f"{display(top3_total, 'money')} of {display(total_open, 'money')} across {len(priced_open):,} open deals",
                "deal_ids": [str(d.get("hubspot_id", "")) for d, _ in top3],
                "records": detail_rows([{**d, "amount": amt} for d, amt in top3], owners),
            })

    # 4. Strongest win-rate standout (where_we_win segment >= 10 pts above overall)
    www = views.get("where_we_win") or {}
    overall_wr = to_decimal((www.get("overall") or {}).get("win_rate_pct"))
    if www.get("display_state") == "ready" and overall_wr is not None:
        qualifying = []
        for row in www.get("rows") or []:
            if row.get("value") == "(missing)" or row.get("win_rate_pct") is None:
                continue
            wr = to_decimal(row.get("win_rate_pct"))
            if wr is None:
                continue
            lift = wr - overall_wr
            if lift >= Decimal(10):
                qualifying.append((row, wr, lift))
        if qualifying:
            qualifying.sort(
                key=lambda item: (-item[2], -int(item[0].get("closed_count") or 0), item[0].get("dimension", ""), str(item[0].get("value", "")))
            )
            best, best_wr, lift = qualifying[0]
            dim = best["dimension"]
            name = owners.get(best["value"], best["value"]) if dim == "owner" else group_label(str(best["value"]))
            if name and name[0].islower():
                name = name[0].upper() + name[1:]
            dim_label = DIMENSIONS.get(dim, group_label(dim))
            ids = [str(x) for x in best.get("deal_ids", [])]
            id_set = set(ids)
            matched = [d for d in (www.get("lineage") or []) if str(d.get("hubspot_id", "")) in id_set]
            signals.append({
                "id": "win_rate_standout",
                "severity": "highlight",
                "label": "Win standout",
                "title": f"{name} wins {display(best_wr, 'percent')} (+{lift:.1f} pts)",
                "detail": f"{dim_label} · {best['won_count']} won / {best['closed_count']} closed vs {display(overall_wr, 'percent')} overall",
                "deal_ids": ids,
                "records": detail_rows(matched, owners),
            })

    return signals[:5]


def build_analyst_brief(views, *, pipeline_deals, has_goals=False, owner_labels=None, as_of=None, activity_by_id=None):
    """Deterministic cross-view strategy-analyst synthesis and grounded follow-up explorations."""
    owners = owner_labels or {}
    key_shifts = []
    explorations = []

    def _seg_label(dim_key, raw_val):
        raw_str = str(raw_val or "")
        lbl = owners.get(raw_str, raw_str) if dim_key == "owner" else group_label(raw_str)
        if lbl and lbl[0].islower():
            lbl = lbl[0].upper() + lbl[1:]
        return lbl

    # 1. Bookings trajectory + pipeline flow driver
    pacing = views.get("pacing") or {}
    movement = views.get("pipeline_movement") or {}
    week_mv = (movement.get("windows") or {}).get("week") or {}
    qtd_mv = (movement.get("windows") or {}).get("qtd") or {}
    active_mv = week_mv if week_mv.get("status") == "ok" else (qtd_mv if qtd_mv.get("status") == "ok" else {})
    mv_window_label = "this week" if active_mv is week_mv else "quarter to date"
    pacing_head = pacing.get("dashboard_headline") or pacing.get("headline")
    if active_mv and active_mv.get("net_change") is not None:
        net_val = to_decimal(active_mv.get("net_change")) or Decimal(0)
        flow_drivers = []
        for b_key, b_label in (
            ("new", "new"),
            ("pulled_in", "pulled in"),
            ("upsized", "expanded"),
            ("closed_won", "closed won"),
            ("slipped", "slipped"),
            ("closed_lost", "closed lost"),
            ("downsized", "contracted"),
        ):
            b_amt = abs(to_decimal(active_mv.get(b_key)) or Decimal(0))
            if b_amt > 0:
                flow_drivers.append((b_amt, b_key, b_label))
        flow_drivers.sort(key=lambda item: (-item[0], item[1]))
        top_driver_note = (
            f"largest flow: {display(flow_drivers[0][0], 'money')} {flow_drivers[0][2]}"
            if flow_drivers
            else "flat open book"
        )
        net_str = f"+{display(net_val, 'money')}" if net_val > 0 else (
            f"-{display(abs(net_val), 'money')}" if net_val < 0 else display(0, "money")
        )
        summary = (
            f"{pacing_head}; open pipeline moved {net_str} {mv_window_label} ({top_driver_note})."
            if pacing_head
            else f"Open pipeline moved {net_str} {mv_window_label} ({top_driver_note})."
        )
        key_shifts.append({
            "theme": "bookings_and_flow",
            "summary": summary,
            "evidence_views": ["pacing", "pipeline_movement"],
        })
    elif pacing_head:
        key_shifts.append({
            "theme": "bookings_and_flow",
            "summary": str(pacing_head),
            "evidence_views": ["pacing"],
        })

    # 2. Cross-dimension win-rate momentum (risers & erosions across all populated dimensions)
    www = views.get("where_we_win") or {}
    traj = www.get("trajectory") or {}
    recent_label = str(traj.get("recent_label") or "").strip()
    prior_label = str(traj.get("prior_label") or "").strip()
    mode_fallback = (
        "Current QTD vs Prior Q"
        if traj.get("comparison_mode") == "qtd_vs_prior_q"
        else "Recent 2Q vs Prior 2Q"
    )
    traj_label = (
        str(traj.get("comparison_label") or "").strip()
        or (f"{recent_label} vs {prior_label}" if recent_label and prior_label else mode_fallback)
    )
    www_rows = [
        r for r in (www.get("rows") or [])
        if r.get("value") != "(missing)"
    ]
    risers = []
    erosions = []
    for r in www_rows:
        d_pts = to_decimal(r.get("win_rate_delta_pts"))
        if d_pts is None or not r.get("win_rate_delta_material"):
            continue
        if d_pts > 0:
            risers.append((d_pts, int(r.get("closed_count") or 0), r))
        elif d_pts < 0:
            erosions.append((abs(d_pts), int(r.get("closed_count") or 0), r))
    risers.sort(key=lambda item: (-item[0], -item[1], str(item[2].get("dimension", "")), str(item[2].get("value", ""))))
    erosions.sort(key=lambda item: (-item[0], -item[1], str(item[2].get("dimension", "")), str(item[2].get("value", ""))))

    overall_wr_delta = to_decimal(traj.get("win_rate_delta_pts"))
    if risers or erosions or (overall_wr_delta is not None and traj.get("win_rate_delta_material")):
        parts = []
        if overall_wr_delta is not None:
            parts.append(f"Overall win rate moved {overall_wr_delta:+.1f} pts ({traj_label})")
        if risers:
            r_top = risers[0][2]
            r_dim = DIMENSIONS.get(r_top["dimension"], group_label(r_top["dimension"]))
            r_name = _seg_label(r_top["dimension"], r_top["value"])
            parts.append(
                f"strongest acceleration in {r_dim}: {r_name} ({risers[0][0]:+.1f} pts to {display(r_top.get('recent_win_rate_pct'), 'percent')})"
            )
        if erosions:
            e_top = erosions[0][2]
            e_dim = DIMENSIONS.get(e_top["dimension"], group_label(e_top["dimension"]))
            e_name = _seg_label(e_top["dimension"], e_top["value"])
            parts.append(
                f"sharpest erosion in {e_dim}: {e_name} (-{erosions[0][0]:.1f} pts to {display(e_top.get('recent_win_rate_pct'), 'percent')})"
            )
        key_shifts.append({
            "theme": "win_rate_momentum",
            "summary": "; ".join(parts) + ".",
            "evidence_views": ["where_we_win"],
        })

    # 3. Revenue mix shift & unit economics (ACV / sales cycle)
    trends_view = views.get("sales_trends") or {}
    trend_metrics = trends_view.get("trends") or {}
    mix_gainers = []
    for r in www_rows:
        m_pts = to_decimal(r.get("mix_shift_pts"))
        if m_pts is not None and r.get("mix_shift_material") and m_pts > 0:
            mix_gainers.append((m_pts, to_decimal(r.get("won_amount")) or Decimal(0), r))
    mix_gainers.sort(key=lambda item: (-item[0], -item[1], str(item[2].get("dimension", "")), str(item[2].get("value", ""))))

    econ_parts = []
    if mix_gainers:
        m_top = mix_gainers[0][2]
        m_dim = DIMENSIONS.get(m_top["dimension"], group_label(m_top["dimension"]))
        m_name = _seg_label(m_top["dimension"], m_top["value"])
        econ_parts.append(
            f"Won-$ share shifted {mix_gainers[0][0]:+.1f} pts toward {m_name} ({m_dim}, {display(m_top.get('recent_share_pct'), 'percent')} recent won $)"
        )
    for t_key, t_label in (("average_deal_size", "avg deal size"), ("median_cycle_days", "median cycle")):
        t_obj = trend_metrics.get(t_key) or {}
        if t_obj.get("noticeable") and t_obj.get("change_pct") is not None:
            econ_parts.append(f"{t_label} {float(t_obj['change_pct']):+.1f}% vs prior 4Q")
    plg = trends_view.get("plg_zero_won")
    if isinstance(plg, Mapping) and plg.get("detected"):
        z_n = int(plg.get("zero_won_count") or 0)
        p_n = int(plg.get("priced_won_count") or 0)
        z_pct = float(plg.get("zero_share_pct") or 0)
        paid_n = int(plg.get("paid_won_count") or 0)
        paid_med = to_decimal(plg.get("paid_median_deal_size"))
        plg_bit = f"{z_n:,} of {p_n:,} closed-won deals ({z_pct:.0f}%) are {fmt.currency_symbol()}0 (likely PLG trials/signups)"
        if paid_n > 0 and paid_med is not None:
            plg_bit += f" — paid-deal median is {display(paid_med, 'money')} across {paid_n:,} paid {'win' if paid_n == 1 else 'wins'}"
        econ_parts.append(plg_bit)
    if econ_parts:
        key_shifts.append({
            "theme": "mix_and_unit_economics",
            "summary": "; ".join(econ_parts) + ".",
            "evidence_views": ["where_we_win", "sales_trends"],
        })

    # 3b. High in-quarter create+close velocity note (PLG / SMB fast-turn bookings)
    vel = trends_view.get("in_quarter_velocity")
    if isinstance(vel, Mapping) and vel.get("high_velocity"):
        v_share = float(vel.get("in_quarter_share_pct") or 0)
        v_amt = to_decimal(vel.get("in_quarter_won_amount"))
        v_tot = to_decimal(vel.get("total_qtd_won_amount"))
        amt_note = (
            f" ({display(v_amt, 'money')} of {display(v_tot, 'money')} QTD won)"
            if v_amt is not None and v_tot is not None
            else ""
        )
        key_shifts.append({
            "theme": "high_velocity",
            "summary": (
                f"High in-quarter velocity ({v_share:.0f}% created & won in-quarter{amt_note}) — "
                f"STLQ open-pipeline coverage can understate fast-turn create-and-close flow."
            ),
            "evidence_views": ["coverage", "sales_trends"],
        })

    # 4. Forward open-pipeline alignment vs proven sweet spots
    over_indexed = []
    under_fed = []
    sweet_spots = []
    for r in www_rows:
        align = r.get("open_alignment")
        gap = abs(to_decimal(r.get("open_vs_won_share_pts")) or Decimal(0))
        open_amt = to_decimal(r.get("open_amount")) or Decimal(0)
        won_amt = to_decimal(r.get("won_amount")) or Decimal(0)
        if align == "over_indexed":
            over_indexed.append((gap, open_amt, r))
        elif align == "under_fed":
            under_fed.append((gap, won_amt, r))
        elif align == "sweet_spot":
            sweet_spots.append((to_decimal(r.get("win_rate_pct")) or Decimal(0), open_amt, r))
    over_indexed.sort(key=lambda item: (-item[0], -item[1], str(item[2].get("dimension", "")), str(item[2].get("value", ""))))
    under_fed.sort(key=lambda item: (-item[0], -item[1], str(item[2].get("dimension", "")), str(item[2].get("value", ""))))
    sweet_spots.sort(key=lambda item: (-item[0], -item[1], str(item[2].get("dimension", "")), str(item[2].get("value", ""))))

    align_parts = []
    if over_indexed:
        o_top = over_indexed[0][2]
        o_dim = DIMENSIONS.get(o_top["dimension"], group_label(o_top["dimension"]))
        o_name = _seg_label(o_top["dimension"], o_top["value"])
        align_parts.append(
            f"Open pipeline is over-indexed in {o_name} ({o_dim}: {display(o_top.get('open_share_pct'), 'percent')} open $ vs {display(o_top.get('win_rate_pct'), 'percent')} win rate)"
        )
    if under_fed:
        u_top = under_fed[0][2]
        u_dim = DIMENSIONS.get(u_top["dimension"], group_label(u_top["dimension"]))
        u_name = _seg_label(u_top["dimension"], u_top["value"])
        align_parts.append(
            f"proven winner {u_name} ({u_dim}, {display(u_top.get('win_rate_pct'), 'percent')} win rate) is under-fed at {display(u_top.get('open_share_pct'), 'percent')} of open $"
        )
    elif sweet_spots and not over_indexed:
        s_top = sweet_spots[0][2]
        s_dim = DIMENSIONS.get(s_top["dimension"], group_label(s_top["dimension"]))
        s_name = _seg_label(s_top["dimension"], s_top["value"])
        align_parts.append(
            f"Open pipeline backs sweet spot {s_name} ({s_dim}: {display(s_top.get('open_share_pct'), 'percent')} open $ at {display(s_top.get('win_rate_pct'), 'percent')} win rate)"
        )
    if align_parts:
        key_shifts.append({
            "theme": "pipeline_alignment",
            "summary": "; ".join(align_parts) + ".",
            "evidence_views": ["where_we_win"],
        })

    # Grounded follow-up explorations (max 3)
    if over_indexed or erosions:
        target_row = over_indexed[0][2] if over_indexed else erosions[0][2]
        t_dim = DIMENSIONS.get(target_row["dimension"], group_label(target_row["dimension"]))
        t_name = _seg_label(target_row["dimension"], target_row["value"])
        why = (
            f"carries {display(target_row.get('open_share_pct'), 'percent')} of open pipeline against a {display(target_row.get('win_rate_pct'), 'percent')} win rate"
            if over_indexed
            else f"fell {float(target_row.get('win_rate_delta_pts') or 0):+.1f} pts ({traj_label})"
        )
        explorations.append({
            "id": "diagnose_conversion_drag",
            "title": f"Diagnose {t_name} ({t_dim}) stage & rep conversion",
            "rationale": f"{t_name} {why}; inspect stage drop-off on v_deal_stage_history and rep dispersion on v_deals.",
            "next_step": "query_workspace or custom view on fork_package(source='sales_analytics')",
        })

    if under_fed or risers or sweet_spots:
        win_row = under_fed[0][2] if under_fed else (risers[0][2] if risers else sweet_spots[0][2])
        w_dim = DIMENSIONS.get(win_row["dimension"], group_label(win_row["dimension"]))
        w_name = _seg_label(win_row["dimension"], win_row["value"])
        why = (
            f"wins {display(win_row.get('win_rate_pct'), 'percent')} ({display(win_row.get('share_of_won_pct'), 'percent')} of won $) but holds {display(win_row.get('open_share_pct'), 'percent')} of open $"
            if under_fed
            else f"wins {display(win_row.get('win_rate_pct'), 'percent')} with strong momentum/economics"
        )
        explorations.append({
            "id": "expand_sweet_spot_generation",
            "title": f"Track pipeline generation in {w_name} ({w_dim})",
            "rationale": f"{w_name} {why}; break down new pipeline creation by source, owner, and deal_size_band.",
            "next_step": "query_workspace or add a Sweet-Spot Generation tab via patch_package",
        })

    cycle_trend = (trend_metrics.get("median_cycle_days") or {})
    slipped_amt = abs(to_decimal(active_mv.get("slipped")) or Decimal(0)) if active_mv else Decimal(0)
    if (cycle_trend.get("noticeable") or slipped_amt > 0) and len(explorations) < 3:
        explorations.append({
            "id": "stage_velocity_bottlenecks",
            "title": "Unpack stage dwell time & slippage bottlenecks",
            "rationale": "Cycle velocity or deal slippage moved materially; compare median days_in_stage across won vs slipped/lost deals.",
            "next_step": "query_workspace over forkops_query.v_deal_stage_history",
        })

    if not has_goals and len(explorations) < 3:
        explorations.append({
            "id": "optional_goal_coverage",
            "title": "Add team or rep targets when ready to track coverage",
            "rationale": "Sales Analytics runs out-of-the-box without quotas; setting targets with set_goals or goals.yaml unlocks opt-in Coverage and Quota Pacing views.",
            "next_step": "set_goals",
        })

    # 5. Open-pipeline close-date hygiene note when deals are excluded from current quarter
    quarter_start = _current_quarter_start(views)
    excluded_missing = []
    excluded_prior_q = []
    for deal in _open_pipeline_deals(pipeline_deals):
        cday = _close_day(deal.get("closedate"))
        amt = _deal_amount(deal)
        if cday is None:
            excluded_missing.append((deal, amt))
        elif quarter_start is not None and cday < quarter_start:
            excluded_prior_q.append((deal, amt))
    excluded_open = excluded_missing + excluded_prior_q
    if excluded_open:
        known_excl = [amt for _, amt in excluded_open if amt is not None]
        excl_amt_str = f" ({display(sum(known_excl, Decimal(0)), 'money')})" if known_excl else ""
        reasons = []
        if excluded_missing:
            reasons.append(f"{len(excluded_missing):,} missing close date")
        if excluded_prior_q:
            reasons.append(f"{len(excluded_prior_q):,} with prior-quarter close date")
        n_ex = len(excluded_open)
        key_shifts.append({
            "theme": "pipeline_hygiene",
            "summary": (
                f"{n_ex:,} open {'deal' if n_ex == 1 else 'deals'}{excl_amt_str} "
                f"({' and '.join(reasons)}) excluded from current-quarter pipeline coverage."
            ),
            "evidence_views": ["pipeline_movement"],
        })

    # 5b. Stale-contact activity hygiene shift (strictly silent on portals with 0 activity timestamps)
    as_of_day = _close_day(as_of) if as_of is not None else _close_day((views.get("sales_trends") or {}).get("as_of"))
    if as_of_day is not None:
        stale_open = _stale_contact_open_deals(views, pipeline_deals, as_of_day, activity_by_id=activity_by_id)
        if stale_open:
            known_st = [amt for _, amt, _, _ in stale_open if amt is not None]
            st_amt_str = f" ({display(sum(known_st, Decimal(0)), 'money')})" if known_st else ""
            max_days = max(days_s for _, _, days_s, _ in stale_open)
            n_st = len(stale_open)
            key_shifts.append({
                "theme": "activity_hygiene",
                "summary": (
                    f"{n_st:,} active-quarter or late-stage open {'deal' if n_st == 1 else 'deals'}{st_amt_str} "
                    f"have >{_STALE_CONTACT_DAYS} days since last logged HubSpot contact (oldest {max_days:,}d ago)."
                ),
                "evidence_views": ["pipeline_movement"],
            })
            if len(explorations) < 3:
                explorations.append({
                    "id": "review_stale_open_deals",
                    "title": "Review stale-contact open deals with deal owners",
                    "rationale": f"{n_st:,} active-quarter or late-stage deals have gone >{_STALE_CONTACT_DAYS} days without logged HubSpot activity.",
                    "next_step": "query_workspace over forkops_query.v_deals using custom_fields activity rollups",
                })

    return {
        "posture": "strategy_analyst",
        "comparison_window": traj_label,
        "key_shifts": key_shifts[:6],
        "suggested_explorations": explorations[:3],
    }


_ALLOWED_CAL_PATCH_KEYS = frozenset({
    "fiscal_year_start_month",
    "revenue_field",
    "currency_code",
    "default_pipeline_id",
    "excluded_deal_types",
    "excluded_stage_ids",
    "excluded_owner_emails",
})


def _compact_calibration_questions(raw_questions) -> list[dict]:
    out = []
    for q in raw_questions or ():
        if not isinstance(q, dict):
            continue
        qid = str(q.get("id") or "")[:40]
        if not qid or qid == "fiscal_year":
            continue
        opts = []
        for opt in (q.get("options") or [])[:4]:
            if not isinstance(opt, dict) or not isinstance(opt.get("patch"), dict) or not opt.get("label"):
                continue
            patch = {k: v for k, v in opt["patch"].items() if k in _ALLOWED_CAL_PATCH_KEYS}
            if not patch:
                continue
            opts.append({"label": str(opt["label"])[:64], "patch": patch})
        if opts:
            out.append({
                "id": qid,
                "topic": str(q.get("topic") or qid)[:64],
                "options": opts,
            })
        if len(out) >= 2:
            break
    return out


def presentation(result, *, template=None, contract=None, theme=None):
    with fmt.currency_context(_currency_of(result)):
        return _presentation_inner(result, template=template, contract=contract, theme=theme)


def _presentation_inner(result, *, template=None, contract=None, theme=None):
    template = sanitize_template(template or default_html(result))
    contract = contract or result.get("data_contract") or data_contract(result)
    resolved_theme = _normalize_theme(theme if theme is not None else result.get("theme"))
    payload = {
        "schema_version": 1,
        "template": template,
        "contract": deepcopy(contract),
        "header": {
            "title": result.get("saved_package", {}).get("display_name") or "Sales Analytics",
            "citation": result.get("citation") or "sales_analytics@v1",
            "parent": result.get("parent"),
            "run_label": (
                f"{result['citation']} · "
                + {"live": "Live rerun", "replay": "Historical replay", "derived": "Derived from saved run"}.get(
                    result.get("run_mode"), "Saved run"
                )
            )
            if result.get("saved_package")
            else None,
            "pipeline": ("Pipeline " if result["pipeline_label"].isdigit() else "") + result["pipeline_label"],
            "as_of": date.fromisoformat(result["as_of"]).strftime("%d %b %Y"),
            "as_of_short": fmt.short_date(result["as_of"]),
            "updated": _updated_label(result),
            "updated_at": _updated_timestamp(result)[1],
            "updated_relative": _updated_relative(result),
            "scope": f"{result['deal_count']:,} deals in pipeline",
            "period": result["views"]["sales_trends"]["rows"][-1]["quarter"],
            "source": "HubSpot · read-only",
            "is_demo": result["is_demo"],
            "stale": result.get("freshness", {}).get("stale", False),
        },
        "cards": {key: build_card(result, key) for key in contract["metrics"]},
    }
    if "overview" in result:
        from . import revenue_overview_display
        overview = revenue_overview_display.overview_payload(result)
        if overview["period_detail"]:
            payload["header"]["period_detail"] = overview["period_detail"]
        if overview["hero"]:
            payload["hero"] = overview["hero"]
        if overview["sample"]:
            payload["header"]["sample_goals"] = {"label": overview["sample"]["label"], "tooltip": overview["sample"]["text"]}
        if overview["sections"]:
            payload["overview_sections"] = overview["sections"]
        if "executive_kpis" in result:
            payload["executive_kpis"] = overview["kpis"]
    elif "executive_kpis" in result:
        payload["executive_kpis"] = deepcopy(result["executive_kpis"])
    if "attention_signals" in result:
        payload["attention_signals"] = deepcopy(result["attention_signals"])
    is_owner = result.get("is_owner")
    if is_owner is not None:
        payload["is_owner"] = bool(is_owner)
    recs = result.get("recommended_views")
    if is_owner is not False and isinstance(recs, list) and recs:
        clean_recs = [
            norm
            for r in recs[:3]
            if (norm := insight_recommendations._normalize_item(r)) is not None
        ]
        if clean_recs:
            payload["recommended_views"] = clean_recs
    sp = result.get("semantic_profile")
    if isinstance(sp, dict):
        payload["semantic_profile"] = {
            "currency_code": sp.get("currency_code"),
            "fiscal_year_start_month": int(sp.get("fiscal_year_start_month") or 2),
        }
    cal = result.get("calibration")
    if isinstance(cal, dict) and cal.get("show_banner") is True:
        cal_payload = {
            "status": str(cal.get("status") or "needs_review"),
            "show_banner": True,
            "summary": str(cal.get("summary") or "")[:240],
            "assumptions": [str(a)[:140] for a in (cal.get("assumptions") or [])[:6] if isinstance(a, str)],
            "question_count": len(cal.get("questions") or []),
            "prompt": str(cal.get("prompt") or "")[:360],
            "fiscal_year_start_month": int((sp or {}).get("fiscal_year_start_month") or 2) if isinstance(sp, dict) else 2,
        }
        compact_qs = _compact_calibration_questions(cal.get("questions"))
        if compact_qs:
            cal_payload["questions"] = compact_qs
        payload["calibration"] = cal_payload
    if isinstance(result.get("goals_entry_points"), dict):
        payload["goals_entry_points"] = dict(result["goals_entry_points"])
    if resolved_theme is not None:
        payload["theme"] = resolved_theme
    return payload


dashboard_data = presentation
