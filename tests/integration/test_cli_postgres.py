"""PostgreSQL integration tests for `forkops init --demo --postgres`, `test`, `push`, `pull`, `export`, and `upgrade`."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from forkops_core.cli.main import main
from forkops_core.packages.compiler import spec_to_dir


def test_cli_full_postgres_roundtrip_init_push_pull_upgrade_and_export(pg_database_url: str, tmp_path: Path):
    team_id = uuid4()
    ws_dir = tmp_path / "workspace"

    # 1. `forkops init --demo --postgres` applies schema and seeds FairHarbor offline
    rc_init = main(
        [
            "init",
            "--demo",
            "--postgres",
            "--database-url",
            pg_database_url,
            "--team-id",
            str(team_id),
            "--dir",
            str(ws_dir),
        ]
    )
    assert rc_init == 0
    assert (ws_dir / ".forkops" / "config.yaml").is_file()

    # 2. Create a clean L2 fork with a governed SQL query against ABI v1.0 `v_deals`
    l2_dir = tmp_path / "my_rev_l2"
    spec_to_dir(
        {
            "schema_version": 2,
            "title": "My L2 Forecast",
            "summary": "Custom L2 forecast fork with governed SQL",
            "extends": "sales_forecast@v1",
            "parent": "sales_forecast@v1",
            "queries": {
                "pipeline_by_stage": {
                    "sql": "SELECT dealstage, COUNT(*)::int AS deals, COALESCE(SUM(effective_amount), 0) AS total FROM v_deals GROUP BY 1",
                }
            },
            "views": [
                {
                    "id": "overview",
                    "title": "Overview",
                    "mode": "blocks",
                    "blocks": [
                        {
                            "id": "stage_bar",
                            "kind": "bar",
                            "title": "Pipeline by Stage",
                            "dataset": "pipeline_by_stage",
                            "x": "dealstage",
                            "y": "total",
                            "span": 12,
                        }
                    ],
                }
            ],
        },
        name="my_rev_l2",
        version="v1",
        out_dir=l2_dir,
    )

    # 3. `forkops test` runs live PostgreSQL Gate-2 EXPLAIN as `forkops_package_reader`!
    rc_test = main(
        [
            "test",
            str(l2_dir),
            "--database-url",
            pg_database_url,
            "--team-id",
            str(team_id),
            "--no-pytest",
        ]
    )
    assert rc_test == 0

    # 4. `forkops push` publishes L2 fork to PostgreSQL and updates `forkops.lock`
    rc_push = main(
        [
            "push",
            str(l2_dir),
            "--note",
            "Initial L2 publish",
            "--database-url",
            pg_database_url,
            "--team-id",
            str(team_id),
        ]
    )
    assert rc_push == 0
    assert (l2_dir / "forkops.lock").is_file()

    # 5. `forkops pull` retrieves the published fork losslessly into a fresh directory
    pulled_root = tmp_path / "pulled"
    rc_pull = main(
        [
            "pull",
            "my_rev_l2",
            "--dir",
            str(pulled_root),
            "--database-url",
            pg_database_url,
            "--team-id",
            str(team_id),
        ]
    )
    assert rc_pull == 0
    assert (pulled_root / "my_rev_l2" / "queries" / "pipeline_by_stage.sql").is_file()

    # 6. `forkops upgrade --preview` runs single-snapshot REPEATABLE READ numeric diff on live Postgres!
    rc_upg = main(
        [
            "upgrade",
            str(pulled_root / "my_rev_l2"),
            "--preview",
            "--database-url",
            pg_database_url,
            "--team-id",
            str(team_id),
        ]
    )
    assert rc_upg == 0

    # 7. `forkops export --format sql` produces zero-lock-in Git packages + SQL dumps + manifest.json!
    export_dir = tmp_path / "export_out"
    rc_exp = main(
        [
            "export",
            "--out",
            str(export_dir),
            "--format",
            "sql",
            "--database-url",
            pg_database_url,
            "--team-id",
            str(team_id),
        ]
    )
    assert rc_exp == 0
    manifest = json.loads((export_dir / "manifest.json").read_text(encoding="utf-8"))
    assert "my_rev_l2@v1" in manifest["packages"]
    assert manifest["tables"]["snapshots"] >= 2
    assert manifest["tables"]["goal_active"] >= 1
    assert (export_dir / "packages" / "my_rev_l2" / "forkops.yaml").is_file()
    assert (export_dir / "data" / "snapshots.sql").is_file()
    assert (export_dir / "data" / "goal_version_rows.sql").is_file()
