"""`forkops up` — scaffold and launch single-tenant Docker Compose (Postgres 16 + worker + MCP)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from forkops_core.paths import docker_dir


def _copy_if_missing(src: Path, dst: Path) -> bool:
    if dst.exists():
        return False
    dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    return True


def run_up(
    *,
    target_dir: Path | str = ".",
    detach: bool = False,
    write_only: bool = False,
    stream: Any = None,
) -> int:
    """Scaffold self-hosted `docker-compose.yml` + `.env.example` and optionally run `docker compose up`."""
    out = stream or sys.stdout
    root = Path(target_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    src_docker = docker_dir()

    compose_dst = root / "docker-compose.yml"
    env_example_dst = root / ".env.example"
    dockerfile_dst = root / "Dockerfile"
    init_roles_dst = root / "init-roles.sql"
    init_role_pw_dst = root / "init-role-passwords.sh"

    created: list[str] = []
    for src_name, dst, mode in (
        ("docker-compose.yml", compose_dst, None),
        (".env.example", env_example_dst, None),
        ("Dockerfile", dockerfile_dst, None),
        ("init-roles.sql", init_roles_dst, None),
        ("init-role-passwords.sh", init_role_pw_dst, 0o755),
    ):
        src = src_docker / src_name
        if src.is_file() and _copy_if_missing(src, dst):
            if mode is not None:
                try:
                    os.chmod(dst, mode)
                except OSError:
                    pass
            created.append(dst.name)

    if created:
        print(f"Scaffolded {', '.join(created)} in {root}", file=out)
    if write_only:
        print(f"Docker Compose files ready in {root}. Copy .env.example to .env and run `docker compose up`.", file=out)
        return 0

    docker_bin = shutil.which("docker")
    if not docker_bin:
        print(
            "Error: `docker` executable not found on PATH. Install Docker or run `forkops up --write-only`.",
            file=sys.stderr,
        )
        return 2

    cmd = [docker_bin, "compose", "-f", str(compose_dst), "up"]
    if detach:
        cmd.append("-d")
    proc = subprocess.run(cmd, cwd=str(root), check=False)
    return int(proc.returncode)
