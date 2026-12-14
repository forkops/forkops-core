"""Single-workspace local polling runner (`forkops-worker` CLI entrypoint)."""

from __future__ import annotations

import argparse
import os
import time
from uuid import UUID

from psycopg.rows import dict_row

from forkops_core.auth.local import DEFAULT_LOCAL_TEAM_ID
from forkops_core.connectors.hubspot import HubSpotConnector, HubSpotPrivateAppAuth
from forkops_core.connectors.sync.engine import SyncEngine
from forkops_core.db.migrate import apply_core_schema
from forkops_core.db.store import Store
from forkops_core.observability import configure_logging, connect_postgres


def run_once(
    *,
    database_url: str,
    team_id: UUID,
    reconcile: bool = False,
) -> None:
    auth = HubSpotPrivateAppAuth()
    with HubSpotConnector(team_id, auth) as connector:
        with connect_postgres(database_url, autocommit=True, row_factory=dict_row, connect_timeout=15) as conn:
            apply_core_schema(conn)
            store = Store(conn, team_id)
            with store.sync_lock():
                SyncEngine(store, connector).run_sync(reconcile=reconcile)


def cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="forkops-worker", description="ForkOps Core single-workspace sync worker")
    parser.add_argument("--once", action="store_true", help="Run a single sync pass and exit")
    parser.add_argument("--reconcile", action="store_true", help="Run deletion reconciliation during sync")
    parser.add_argument("--interval-seconds", type=int, default=300, help="Seconds between polling cycles")
    args = parser.parse_args(argv)

    configure_logging()
    database_url = os.environ["DATABASE_URL"]
    raw_tid = (os.environ.get("FORKOPS_TEAM_ID") or "").strip()
    team_id = UUID(raw_tid) if raw_tid else DEFAULT_LOCAL_TEAM_ID

    if args.once:
        run_once(database_url=database_url, team_id=team_id, reconcile=args.reconcile)
        return 0

    cycle_num = 0
    while True:
        cycle_num += 1
        do_reconcile = args.reconcile or (cycle_num % 12 == 0)
        run_once(database_url=database_url, team_id=team_id, reconcile=do_reconcile)
        time.sleep(max(10, args.interval_seconds))
