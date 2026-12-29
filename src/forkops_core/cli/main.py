"""Main dispatcher for the `forkops` CLI (`init`, `up`, `pull`, `test`, `push`, `export`, `upgrade`, `feedback`)."""

from __future__ import annotations

import argparse
import sys
from uuid import UUID

from forkops_core import ABI_VERSION, __version__
from forkops_core.cli.export_cmd import run_export
from forkops_core.cli.feedback_cmd import run_feedback
from forkops_core.cli.init_cmd import run_init
from forkops_core.cli.sync_cmds import run_pull, run_push, run_test
from forkops_core.cli.up_cmd import run_up
from forkops_core.cli.upgrade_cmd import run_upgrade


def _opt_uuid(raw: str | None) -> UUID | None:
    if not raw or not raw.strip():
        return None
    return UUID(raw.strip())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="forkops",
        description=f"ForkOps Core v{__version__} (ABI v{ABI_VERSION}) — Open-source, agent-first GTM operational engine.",
    )
    parser.add_argument("--version", action="version", version=f"forkops-core {__version__} (ABI v{ABI_VERSION})")
    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", help="Initialize a local ForkOps workspace (instant zero-Docker --demo or --postgres).")
    p_init.add_argument("--demo", action="store_true", help="Initialize with synthetic FairHarbor demo data.")
    p_init.add_argument("--postgres", action="store_true", help="Apply 0001_core_v1.sql onto PostgreSQL 16+.")
    p_init.add_argument("--database-url", default=None, help="PostgreSQL connection string.")
    p_init.add_argument("--team-id", default=None, help="Workspace UUID.")
    p_init.add_argument("--dir", default=".", help="Workspace directory (default: current directory).")

    # up
    p_up = sub.add_parser("up", help="Scaffold and launch single-tenant Docker Compose stack.")
    p_up.add_argument("--dir", default=".", help="Directory for docker-compose.yml and .env.example.")
    p_up.add_argument("-d", "--detach", action="store_true", help="Run containers in background.")
    p_up.add_argument("--write-only", action="store_true", help="Write Docker Compose files without starting containers.")

    # pull
    p_pull = sub.add_parser("pull", help="Pull an official package or workspace fork into a Git directory.")
    p_pull.add_argument("package", help="Package slug (e.g. sales_analytics, sales_forecast, or fork slug).")
    p_pull.add_argument("--version", default=None, help="Specific immutable version (e.g. v2).")
    p_pull.add_argument(
        "--fork",
        default=None,
        help="Scaffold a clean Cloud-pushable L1/L2 fork under this slug (omits engine/*.py).",
    )
    p_pull.add_argument("--dir", default=".", help="Parent directory to place <package>/ into.")
    p_pull.add_argument("--database-url", default=None, help="Local PostgreSQL connection string.")
    p_pull.add_argument("--team-id", default=None, help="Workspace UUID.")
    p_pull.add_argument("--api-url", default=None, help="Optional ForkOps Cloud API base URL.")
    p_pull.add_argument("--force", action="store_true", help="Overwrite an existing target directory.")

    # test
    p_test = sub.add_parser("test", help="Run 4-Gate Compile-Verify and package unit tests.")
    p_test.add_argument("dir", nargs="?", default=".", help="Package directory (default: current directory).")
    p_test.add_argument("--database-url", default=None, help="Optional PostgreSQL URL for live Gate-2 EXPLAIN.")
    p_test.add_argument("--team-id", default=None, help="Workspace UUID.")
    p_test.add_argument("--visual", action="store_true", help="Run optional Playwright visual check ([renderer] extra).")
    p_test.add_argument(
        "--run-package-tests",
        action="store_true",
        help="Opt in to executing Python tests under <dir>/tests/ (runs with credential env vars scrubbed).",
    )
    p_test.add_argument(
        "--pytest",
        action="store_true",
        help="Opt in to executing <dir>/tests/ and fail if pytest is not installed.",
    )
    p_test.add_argument(
        "--no-pytest",
        action="store_true",
        help="Skip pytest discovery inside <dir>/tests/ (default behavior).",
    )
    p_test.add_argument(
        "--verify-lock",
        action="store_true",
        help="Fail closed if forkops.lock compiled_spec_sha256 does not match the compiled spec.",
    )

    # push
    p_push = sub.add_parser("push", help="Verify and push an L1/L2 package (blocks L3 locally with exit code 2).")
    p_push.add_argument("dir", nargs="?", default=".", help="Package directory (default: current directory).")
    p_push.add_argument("--note", default=None, help="Version release note.")
    p_push.add_argument("--draft", action="store_true", help="Stage as private draft instead of publishing vN+1.")
    p_push.add_argument("--database-url", default=None, help="Local PostgreSQL connection string.")
    p_push.add_argument("--team-id", default=None, help="Workspace UUID.")
    p_push.add_argument("--api-url", default=None, help="Optional ForkOps Cloud API base URL.")
    p_push.add_argument(
        "--verify-lock",
        action="store_true",
        help="Fail closed if forkops.lock compiled_spec_sha256 does not match the compiled spec.",
    )

    # export
    p_exp = sub.add_parser("export", help="Zero-lock-in export of workspace packages, snapshots, goals, and forecasts.")
    p_exp.add_argument("--out", default="./export", help="Output directory (default: ./export).")
    p_exp.add_argument("--format", choices=("sql", "parquet"), default="sql", help="Data export format (default: sql).")
    p_exp.add_argument("--database-url", default=None, help="PostgreSQL connection string.")
    p_exp.add_argument("--team-id", default=None, help="Workspace UUID.")

    # upgrade
    p_upg = sub.add_parser("upgrade", help="Preview or apply safe upstream package upgrade with single-snapshot numeric diff.")
    p_upg.add_argument("dir", nargs="?", default=".", help="Forked package directory.")
    p_upg.add_argument("--preview", action="store_true", help="Preview merge + numeric diffs without modifying files (default).")
    p_upg.add_argument("--apply", action="store_true", help="Apply clean merge and update forkops.lock.")
    p_upg.add_argument("--yes", action="store_true", help="Skip interactive confirmation prompt on --apply.")
    p_upg.add_argument("--database-url", default=None, help="Optional PostgreSQL URL for live single-snapshot diff.")
    p_upg.add_argument("--team-id", default=None, help="Workspace UUID.")
    p_upg.add_argument("--base-spec", default=None, help="Optional path to upstream baseline YAML spec for 3-way merge.")

    # feedback
    p_fb = sub.add_parser("feedback", help="Generate a locally PII-scrubbed feedback payload (Show Before Send; default off).")
    p_fb.add_argument("--kind", choices=("bug", "feature", "crm_quirk"), default="bug")
    p_fb.add_argument("--title", required=True, help="Short summary of the bug, feature, or CRM quirk.")
    p_fb.add_argument("--body", required=True, help="Detailed description (emails, URLs, tokens, SQL, amounts scrubbed locally).")
    p_fb.add_argument("--package", default=None, help="Optional related package slug.")
    p_fb.add_argument("--send", action="store_true", help="Prompt for interactive SEND confirmation before transmitting.")
    p_fb.add_argument("--endpoint", default=None, help="Optional feedback receiver URL.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "init":
        use_demo = bool(args.demo) or (not args.postgres and not args.database_url)
        return run_init(
            demo=use_demo,
            postgres=bool(args.postgres),
            database_url=args.database_url,
            target_dir=args.dir,
            team_id=_opt_uuid(args.team_id),
        )
    if args.command == "up":
        return run_up(target_dir=args.dir, detach=bool(args.detach), write_only=bool(args.write_only))
    if args.command == "pull":
        return run_pull(
            package=args.package,
            version=args.version,
            fork=args.fork,
            out_dir=args.dir,
            database_url=args.database_url,
            team_id=_opt_uuid(args.team_id),
            api_url=args.api_url,
            force=bool(args.force),
        )
    if args.command == "test":
        run_pkg_pytest = bool(args.run_package_tests or args.pytest) and not bool(args.no_pytest)
        return run_test(
            pkg_dir=args.dir,
            database_url=args.database_url,
            team_id=_opt_uuid(args.team_id),
            visual=bool(args.visual),
            run_pytest=run_pkg_pytest,
            require_pytest=bool(args.pytest),
            verify_lock=bool(args.verify_lock),
        )
    if args.command == "push":
        return run_push(
            pkg_dir=args.dir,
            note=args.note,
            draft=bool(args.draft),
            database_url=args.database_url,
            team_id=_opt_uuid(args.team_id),
            api_url=args.api_url,
            verify_lock=bool(args.verify_lock),
        )
    if args.command == "export":
        return run_export(
            out_dir=args.out,
            fmt=args.format,
            database_url=args.database_url,
            team_id=_opt_uuid(args.team_id),
        )
    if args.command == "upgrade":
        return run_upgrade(
            pkg_dir=args.dir,
            apply_changes=bool(args.apply),
            database_url=args.database_url,
            team_id=_opt_uuid(args.team_id),
            yes=bool(args.yes),
            base_spec_path=args.base_spec,
        )
    if args.command == "feedback":
        return run_feedback(
            kind=args.kind,
            title=args.title,
            body=args.body,
            package=args.package,
            send=bool(args.send),
            endpoint=args.endpoint,
        )
    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
