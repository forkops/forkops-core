"""Unit tests for lossless Git <-> DB PackageV2 compiler, tier classification, patching, and upgrade preview."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from forkops_core.packages import (
    CompileError,
    PackageError,
    apply_patch_ops,
    assert_cloud_push_allowed,
    dir_to_spec,
    preview_upgrade,
    spec_to_dir,
    validate_spec,
)


def _sample_l2_spec() -> dict:
    return {
        "schema_version": 2,
        "title": "Enterprise Revenue Pulse",
        "summary": "Custom Enterprise pacing and state bookings breakdown.",
        "extends": "sales_analytics@v1",
        "params": [{"name": "min_amount", "label": "Min Deal Amount", "type": "number", "default": 10000, "scope": "global"}],
        "config": {
            "pacing": {
                "curve": {
                    "type": "monthly_weights",
                    "weights": [0.25, 0.30, 0.45],
                }
            }
        },
        "queries": {
            "state_bookings": {
                "sql": (
                    "SELECT company_state_code AS state, COALESCE(SUM(effective_amount), 0) AS won_amount "
                    "FROM forkops_query.v_deals "
                    "WHERE is_closed_won AND effective_amount >= %(min_amount)s "
                    "GROUP BY 1 ORDER BY 2 DESC"
                ),
            }
        },
        "views": [
            {
                "id": "enterprise_states",
                "title": "Enterprise by State",
                "mode": "blocks",
                "query_refs": ["state_bookings"],
                "datasets": {
                    "state_deal_counts": {
                        "kind": "sql",
                        "sql": (
                            "SELECT company_state_code AS state, COUNT(*)::int AS deal_count "
                            "FROM forkops_query.v_deals WHERE is_closed_won GROUP BY 1"
                        ),
                    }
                },
                "blocks": [
                    {
                        "id": "state_bar",
                        "kind": "bar",
                        "span": 12,
                        "title": "Won Revenue by State",
                        "dataset": "state_bookings",
                        "x": "state",
                        "y": "won_amount",
                        "format": "compactMoney",
                    }
                ],
            },
            {
                "id": "custom_summary",
                "title": "Executive Summary Sandbox",
                "mode": "sandbox",
                "query_refs": ["state_bookings"],
                "html": "<div id='app'></div>",
                "css": "#app { padding: 12px; }",
                "js": "const root = document.getElementById('app'); if (root) { root.textContent = 'Ready'; }",
            },
        ],
        "workflows": [
            {
                "id": "monday_review",
                "title": "Monday Enterprise Review",
                "description": "Weekly executive Enterprise pacing summary.",
                "allowed_roles": ["owner"],
                "output_format": "brief",
                "query_refs": ["state_bookings"],
                "prompt_template": "Summarize Enterprise pacing and top 3 states by closed-won revenue.",
            }
        ],
    }


def test_lossless_git_db_roundtrip_for_l1_and_l2(tmp_path: Path):
    # 1. Tier L2 full round-trip (queries, blocks view, sandbox assets, workflow markdown)
    raw_spec = validate_spec(_sample_l2_spec())
    pkg_dir = tmp_path / "ent_pulse"
    spec_to_dir(
        raw_spec,
        name="ent_pulse",
        version="v1",
        out_dir=pkg_dir,
        context_yaml="methodology: Enterprise 25/30/45 bookings curve.\n",
        agent_md="# Enterprise Pulse Authoring Guide\n",
    )

    assert (pkg_dir / "forkops.yaml").is_file()
    assert (pkg_dir / "forkops.lock").is_file()
    assert (pkg_dir / "config.yaml").is_file()
    assert (pkg_dir / "queries" / "state_bookings.sql").is_file()
    assert (pkg_dir / "views" / "enterprise_states.yaml").is_file()
    assert (pkg_dir / "views" / "sandbox" / "custom_summary" / "index.html").is_file()
    assert (pkg_dir / "views" / "sandbox" / "custom_summary" / "style.css").is_file()
    assert (pkg_dir / "views" / "sandbox" / "custom_summary" / "script.js").is_file()
    assert (pkg_dir / "workflows" / "monday_review.md").is_file()

    compiled = dir_to_spec(pkg_dir)
    assert compiled.tier == "L2"
    assert compiled.spec == raw_spec
    assert_cloud_push_allowed(compiled)  # L2 allowed on Cloud

    # Re-exporting and re-compiling produces byte-identical SHA-256!
    pkg_dir_2 = tmp_path / "ent_pulse_2"
    spec_to_dir(compiled.spec, name="ent_pulse", version="v1", out_dir=pkg_dir_2, context_yaml=compiled.context_yaml)
    compiled_2 = dir_to_spec(pkg_dir_2)
    assert compiled_2.compiled_spec_sha256 == compiled.compiled_spec_sha256

    # 2. Tier L1 config-only fork
    l1_spec = validate_spec({
        "schema_version": 2,
        "title": "Back-End Loaded Pulse",
        "summary": "Uses 20/30/50 pacing curve.",
        "extends": "sales_analytics@v1",
        "config": {"pacing": {"curve": {"type": "monthly_weights", "weights": [0.20, 0.30, 0.50]}}},
    })
    l1_dir = tmp_path / "l1_pulse"
    spec_to_dir(l1_spec, name="l1_pulse", version="v1", out_dir=l1_dir)
    l1_compiled = dir_to_spec(l1_dir)
    assert l1_compiled.tier == "L1"
    assert l1_compiled.spec == l1_spec


def test_tier_l3_blocks_cloud_push_and_rejects_duplicate_yaml_keys(tmp_path: Path):
    l1_spec = validate_spec({
        "schema_version": 2,
        "title": "Custom XGBoost Forecast",
        "summary": "Self-hosted L3 custom Python model.",
        "extends": "sales_forecast@v1",
    })
    l3_dir = tmp_path / "xgb_forecast"
    spec_to_dir(l1_spec, name="xgb_forecast", version="v1", out_dir=l3_dir)
    (l3_dir / "engine").mkdir()
    (l3_dir / "engine" / "compute.py").write_text("def compute(reader):\n    return {'status': 'ok'}\n", encoding="utf-8")

    compiled = dir_to_spec(l3_dir)
    assert compiled.tier == "L3"
    assert compiled.engine_files == ("engine/compute.py",)
    with pytest.raises(CompileError, match="Tier L3"):
        assert_cloud_push_allowed(compiled)

    # Duplicate YAML key fails closed
    (l3_dir / "config.yaml").write_text("a: 1\na: 2\n", encoding="utf-8")
    with pytest.raises(CompileError, match="duplicate key"):
        dir_to_spec(l3_dir)


def test_retired_starter_extends_rejected_and_surgical_patch_works():
    for retired in ("quota_pacing@v1", "pipeline_coverage@v1"):
        with pytest.raises(PackageError):
            validate_spec({
                "schema_version": 2,
                "title": "Legacy Fork",
                "summary": "Should not extend retired wrapper.",
                "extends": retired,
            })

    base = validate_spec({
        "schema_version": 2,
        "title": "Starter Fork",
        "summary": "Clean Revenue Pulse fork.",
        "extends": "sales_analytics@v1",
    })
    patched = apply_patch_ops(
        base,
        [
            {
                "op": "upsert_view",
                "view": {
                    "id": "geo_tab",
                    "title": "Geo",
                    "mode": "blocks",
                    "blocks": [],
                },
            },
            {"op": "add_recipe", "recipe": "us_state_heatmap", "view_id": "geo_tab"},
        ],
    )
    geo_view = next(v for v in patched["views"] if v["id"] == "geo_tab")
    assert "us_state_bookings" in geo_view["datasets"]
    assert any(b["id"] == "us_state_heatmap" for b in geo_view["blocks"])


def test_safe_upgrade_preview_overlay_merge_and_decimal_numeric_diff():
    base_up = {
        "schema_version": 2,
        "title": "Revenue Pulse",
        "summary": "Official v1",
        "extends": "sales_analytics@v1",
        "config": {
            "pacing": {"curve": {"type": "linear"}},
            "thresholds": {"on_track": 1.0, "watch": 0.90},
        },
    }
    # Customer L1 fork overrides pacing curve to back-end loaded
    current_fork = {
        **base_up,
        "title": "My Custom Pulse",
        "config": {
            "pacing": {"curve": {"type": "monthly_weights", "weights": [0.25, 0.30, 0.45]}},
            "thresholds": {"on_track": 1.0, "watch": 0.90},
        },
    }
    # Upstream v2 tightens watch threshold to 0.92 and adds coverage_target
    target_up = {
        **base_up,
        "summary": "Official v2",
        "config": {
            "pacing": {"curve": {"type": "linear"}},
            "thresholds": {"on_track": 1.0, "watch": 0.92, "coverage_target": 3.2},
        },
    }

    def eval_on_pinned_snapshot(spec):
        watch = Decimal(str(spec["config"]["thresholds"]["watch"]))
        return [
            {
                "id": "pacing_summary",
                "rows": [
                    {"result_key": "team", "closed_won": Decimal("113000"), "watch_floor": watch}
                ],
            }
        ]

    preview = preview_upgrade(
        base_upstream=base_up,
        current_fork=current_fork,
        target_upstream=target_up,
        evaluate_fn=eval_on_pinned_snapshot,
    )
    assert preview.clean_merge is True
    assert preview.conflicts == ()
    # Preserved customer's pacing curve while picking up upstream threshold update!
    assert preview.candidate_spec["config"]["pacing"]["curve"]["weights"] == [0.25, 0.30, 0.45]
    assert preview.candidate_spec["config"]["thresholds"]["watch"] == 0.92
    assert preview.candidate_spec["config"]["thresholds"]["coverage_target"] == 3.2
    # Exact Decimal diff captures the single changed metric (watch_floor +0.02) and ignores unchanged closed_won!
    assert len(preview.numeric_diffs) == 1
    diff = preview.numeric_diffs[0]
    assert (diff.output_id, diff.row_key, diff.field_name) == ("pacing_summary", "team", "watch_floor")
    assert diff.before == Decimal("0.90")
    assert diff.after == Decimal("0.92")
    assert diff.delta == Decimal("0.02")
