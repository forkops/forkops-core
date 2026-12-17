"""Unit tests for Ticket 1: AWS/ALB, container, RDS TLS, and worker resilience hardening."""

from __future__ import annotations

import io
import json
import logging
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from starlette.testclient import TestClient

from forkops_core.connectors.sync.schedule import (
    WorkerHealthState,
    _compute_backoff_seconds,
    _parse_health_port,
    run_polling_loop,
    start_worker_health_server,
)
from forkops_core.mcp import __main__ as mcp_cli
from forkops_core.mcp.transport import (
    MIN_BEARER_TOKEN_LENGTH,
    create_http_app,
    validate_bearer_token,
)
from forkops_core.observability.db_tls import resolve_postgres_tls

REPO_ROOT = Path(__file__).resolve().parents[2]
STRONG_TOKEN = "a9f8e7d6c5b4a39281706f5e4d3c2b1a0987654321fedcba"

_INIT_REQ = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "alb-test", "version": "1"},
    },
}


# =============================================================================
# 1. AWS ALB / Reverse-Proxy Host, Resource URL & Discovery Metadata
# =============================================================================


def test_alb_public_host_and_resource_url_allowlisting_and_discovery():
    app = create_http_app(
        demo=False,
        bearer_token=STRONG_TOKEN,
        public_host="mcp.internal.example.com,alb-123.us-east-1.elb.amazonaws.com",
        resource="https://mcp.internal.example.com/mcp",
        issuer="https://idp.example.com/oauth2/default",
    )

    with TestClient(app, base_url="https://mcp.internal.example.com") as client:
        # Discovery card & RFC 9728 Protected Resource Metadata derive from resource_url
        card = client.get("/.well-known/mcp.json")
        assert card.status_code == 200
        card_json = card.json()
        assert card_json["mcp_endpoint"] == "https://mcp.internal.example.com/mcp"
        assert (
            card_json["authentication"]["protected_resource_metadata"]
            == "https://mcp.internal.example.com/.well-known/oauth-protected-resource/mcp"
        )
        assert card_json["authentication"]["authorization_servers"] == ["https://idp.example.com/oauth2/default"]

        for prm_path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            prm = client.get(prm_path)
            assert prm.status_code == 200
            prm_json = prm.json()
            assert prm_json["resource"] == "https://mcp.internal.example.com/mcp"
            assert prm_json["authorization_servers"] == ["https://idp.example.com/oauth2/default"]
            assert prm_json["bearer_methods_supported"] == ["header"]

        # Unauthenticated 401 advertises derived resource_metadata URL
        unauth = client.post("/mcp", json=_INIT_REQ, headers={"Accept": "application/json, text/event-stream"})
        assert unauth.status_code == 401
        assert (
            'resource_metadata="https://mcp.internal.example.com/.well-known/oauth-protected-resource/mcp"'
            in unauth.headers["www-authenticate"]
        )

        # ALB custom Host and secondary ALB DNS Host both pass DNS-rebinding allowlist
        for allowed_host in (
            "mcp.internal.example.com",
            "mcp.internal.example.com:443",
            "alb-123.us-east-1.elb.amazonaws.com",
        ):
            resp = client.post(
                "/mcp",
                json=_INIT_REQ,
                headers={
                    "Host": allowed_host,
                    "Origin": "https://mcp.internal.example.com",
                    "Authorization": f"Bearer {STRONG_TOKEN}",
                    "Accept": "application/json, text/event-stream",
                },
            )
            assert resp.status_code == 200, f"Expected 200 for Host={allowed_host}, got {resp.status_code}"

        # Spoofed Host header rejected with 421
        bad_host = client.post(
            "/mcp",
            json=_INIT_REQ,
            headers={
                "Host": "evil.attacker.invalid",
                "Authorization": f"Bearer {STRONG_TOKEN}",
                "Accept": "application/json, text/event-stream",
            },
        )
        assert bad_host.status_code == 421

        # Spoofed Origin header rejected with 403
        bad_origin = client.post(
            "/mcp",
            json=_INIT_REQ,
            headers={
                "Host": "mcp.internal.example.com",
                "Origin": "https://evil.attacker.invalid",
                "Authorization": f"Bearer {STRONG_TOKEN}",
                "Accept": "application/json, text/event-stream",
            },
        )
        assert bad_origin.status_code == 403

        # AWS ALB target health checks send private task IP in Host header -> /healthz & /readyz stay 200
        assert client.get("/healthz", headers={"Host": "10.0.1.42:8080"}).status_code == 200
        assert client.get("/readyz", headers={"Host": "10.0.1.42:8080"}).status_code == 200


def test_mcp_cli_passes_public_host_resource_url_and_disables_access_log(monkeypatch):
    captured: dict[str, Any] = {}

    def fake_create_http_app(**kwargs: Any) -> str:
        captured["app_kwargs"] = kwargs
        return "fake-asgi-app"

    def fake_uvicorn_run(app: Any, **kwargs: Any) -> None:
        captured["uvicorn_app"] = app
        captured["uvicorn_kwargs"] = kwargs

    monkeypatch.setattr(mcp_cli, "create_http_app", fake_create_http_app)
    monkeypatch.setattr(mcp_cli.uvicorn, "run", fake_uvicorn_run)
    monkeypatch.setenv("FORKOPS_PUBLIC_HOST", "mcp.internal.example.com")
    monkeypatch.setenv("FORKOPS_MCP_RESOURCE_URL", "https://mcp.internal.example.com/mcp")
    monkeypatch.setenv("FORKOPS_MCP_BEARER_TOKEN", STRONG_TOKEN)

    rc = mcp_cli.main(["--transport", "http", "--host", "0.0.0.0", "--port", "8080"])
    assert rc == 0
    assert captured["app_kwargs"]["public_host"] == "mcp.internal.example.com"
    assert captured["app_kwargs"]["resource"] == "https://mcp.internal.example.com/mcp"
    assert captured["app_kwargs"]["bearer_token"] == STRONG_TOKEN
    assert captured["uvicorn_kwargs"] == {"host": "0.0.0.0", "port": 8080, "access_log": False}

    # When only --public-host is provided, canonical resource derives https://{public_host}/mcp
    resource, pub = mcp_cli.resolve_http_resource(
        host="0.0.0.0",
        port=8080,
        public_host="mcp.example.org",
        resource_url=None,
    )
    assert resource == "https://mcp.example.org/mcp"
    assert pub == "mcp.example.org"


def test_invalid_public_host_and_resource_url_fail_closed():
    with pytest.raises(ValueError, match="public_host"):
        create_http_app(demo=False, bearer_token=STRONG_TOKEN, public_host="bad host/inject")
    with pytest.raises(ValueError, match="resource"):
        create_http_app(demo=False, bearer_token=STRONG_TOKEN, resource="ftp://mcp.example.com/mcp")


# =============================================================================
# 2. Placeholder / Short Bearer Token Rejection & Container / Compose Hardening
# =============================================================================


@pytest.mark.parametrize(
    "bad_token",
    [
        "",
        "   ",
        "change-me-before-exposing",
        "CHANGE-ME-BEFORE-EXPOSING",
        "change-me-before-exposing-padded-past-32-chars",
        "replace-me-with-a-real-secret-over-32-characters",
        "your-super-secret-token-over-thirty-two-chars",
        "placeholder-secret-token-longer-than-32-chars",
        "short-token",
        "x" * (MIN_BEARER_TOKEN_LENGTH - 1),
    ],
)
def test_transport_rejects_missing_placeholder_and_short_bearer_tokens(bad_token: str):
    with pytest.raises(ValueError):
        validate_bearer_token(bad_token)
    with pytest.raises(ValueError):
        create_http_app(demo=False, bearer_token=bad_token)


def test_transport_allows_weak_bearer_only_with_explicit_test_opt_in():
    assert validate_bearer_token(STRONG_TOKEN) == STRONG_TOKEN
    assert validate_bearer_token("short-test-token", allow_weak=True) == "short-test-token"
    app = create_http_app(demo=False, bearer_token="short-test-token", allow_weak_bearer_token=True)
    assert app is not None


def test_docker_files_enforce_non_root_user_and_fail_closed_bearer():
    dockerfile = (REPO_ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    assert "useradd --create-home --uid 10001 forkops" in dockerfile
    assert "\nUSER forkops\n" in dockerfile

    compose = (REPO_ROOT / "docker" / "docker-compose.yml").read_text(encoding="utf-8")
    assert "change-me-before-exposing" not in compose
    assert "${FORKOPS_MCP_BEARER_TOKEN:?" in compose

    env_example = (REPO_ROOT / "docker" / ".env.example").read_text(encoding="utf-8")
    assert "change-me-before-exposing" not in env_example
    assert "FORKOPS_MCP_BEARER_TOKEN=" in env_example


# =============================================================================
# 3. AWS RDS TLS verify-full Default when FORKOPS_PG_SSLROOTCERT Is Set
# =============================================================================


def test_rds_tls_defaults_to_verify_full_when_sslrootcert_configured(tmp_path: Path):
    bundle = tmp_path / "rds-global-bundle.pem"
    bundle.write_text("-----BEGIN CERTIFICATE-----\nFAKE\n-----END CERTIFICATE-----\n", encoding="utf-8")

    # FORKOPS_PG_SSLROOTCERT set, FORKOPS_PG_SSLMODE unset -> defaults to verify-full
    clean, tls = resolve_postgres_tls(
        "postgresql://forkops@prod.abcdef.us-east-1.rds.amazonaws.com:5432/forkops",
        env={"FORKOPS_PG_SSLROOTCERT": str(bundle)},
    )
    assert tls["sslmode"] == "verify-full"
    assert tls["sslrootcert"] == str(bundle)
    assert "sslrootcert" not in clean

    # Explicit sslmode override still respected
    _, tls_override = resolve_postgres_tls(
        "postgresql://forkops@prod.abcdef.us-east-1.rds.amazonaws.com:5432/forkops",
        env={"FORKOPS_PG_SSLROOTCERT": str(bundle), "FORKOPS_PG_SSLMODE": "verify-ca"},
    )
    assert tls_override["sslmode"] == "verify-ca"
    assert tls_override["sslrootcert"] == str(bundle)

    # libpq system trust store also defaults to verify-full
    _, tls_sys = resolve_postgres_tls(
        "postgresql://forkops@prod.abcdef.us-east-1.rds.amazonaws.com:5432/forkops",
        env={"FORKOPS_PG_SSLROOTCERT": "system"},
    )
    assert tls_sys == {"sslrootcert": "system", "sslmode": "verify-full"}

    # Missing cert path fails closed
    with pytest.raises(FileNotFoundError):
        resolve_postgres_tls(
            "postgresql://forkops@prod.abcdef.us-east-1.rds.amazonaws.com:5432/forkops",
            env={"FORKOPS_PG_SSLROOTCERT": str(tmp_path / "missing.pem")},
        )


# =============================================================================
# 4. Resilient Worker Backoff Loop & Optional ECS /healthz + /readyz Probe
# =============================================================================


def test_worker_polling_loop_recovers_from_transient_errors_with_bounded_backoff():
    assert _compute_backoff_seconds(0) == 0.0
    assert _compute_backoff_seconds(1, base_seconds=10.0, max_seconds=60.0) == 10.0
    assert _compute_backoff_seconds(2, base_seconds=10.0, max_seconds=60.0) == 20.0
    assert _compute_backoff_seconds(3, base_seconds=10.0, max_seconds=60.0) == 40.0
    assert _compute_backoff_seconds(4, base_seconds=10.0, max_seconds=60.0) == 60.0
    assert _compute_backoff_seconds(20, base_seconds=10.0, max_seconds=60.0) == 60.0

    buf = io.StringIO()
    logger = logging.getLogger(f"forkops_core.worker_test_{uuid4().hex}")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.addHandler(logging.StreamHandler(buf))

    outcomes: list[Any] = [
        httpx.ConnectTimeout("secret-token-should-never-log"),
        psycopg.OperationalError("password=supersecret"),
        RuntimeError("transient-3"),
        None,  # recovery!
        httpx.ReadTimeout("transient-after-recovery"),
    ]
    call_idx = {"n": 0}
    sleeps: list[float] = []
    state = WorkerHealthState(max_consecutive_failures_for_ready=3)

    def fake_sync(*, database_url: str, team_id: Any, reconcile: bool) -> None:
        outcome = outcomes[call_idx["n"]]
        call_idx["n"] += 1
        if isinstance(outcome, Exception):
            raise outcome

    run_polling_loop(
        database_url="postgresql://forkops@127.0.0.1:5432/forkops",
        team_id=uuid4(),
        interval_seconds=120,
        sync_fn=fake_sync,
        sleep_fn=sleeps.append,
        backoff_base_seconds=5.0,
        backoff_max_seconds=15.0,
        health_state=state,
        max_cycles=len(outcomes),
        logger=logger,
    )

    # Backoff escalates 5 -> 10 -> 15 (capped), resets to normal interval 120 on success, then restarts at 5
    assert sleeps == [5.0, 10.0, 15.0, 120.0, 5.0]
    snap = state.snapshot()
    assert snap["cycles_completed"] == 1
    assert snap["consecutive_failures"] == 1
    assert snap["last_error_type"] == "ReadTimeout"
    assert snap["last_success_at"] is not None

    raw_logs = buf.getvalue()
    assert "secret-token-should-never-log" not in raw_logs
    assert "password=supersecret" not in raw_logs
    events = [json.loads(line) for line in raw_logs.strip().splitlines()]
    assert [e["event"] for e in events] == [
        "worker_sync_failed",
        "worker_sync_failed",
        "worker_sync_failed",
        "worker_sync_completed",
        "worker_sync_failed",
    ]
    assert events[0]["error_category"] == "http_error"
    assert events[0]["backoff_seconds"] == 5.0
    assert events[1]["error_category"] == "database_error"
    assert events[2]["backoff_seconds"] == 15.0


def _http_get_json(url: str) -> tuple[int, dict[str, Any]]:
    try:
        with urllib.request.urlopen(url, timeout=3) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def test_worker_health_http_server_healthz_and_readyz():
    assert _parse_health_port(None) is None
    assert _parse_health_port("") is None
    assert _parse_health_port("8081") == 8081
    with pytest.raises(ValueError):
        _parse_health_port("0")

    state = WorkerHealthState(max_consecutive_failures_for_ready=2)
    db_ok = {"val": True}
    srv = start_worker_health_server(
        port=0,
        state=state,
        host="127.0.0.1",
        db_check=lambda: db_ok["val"],
    )
    try:
        base = f"http://127.0.0.1:{srv.port}"

        code, body = _http_get_json(f"{base}/healthz")
        assert code == 200
        assert body["status"] == "ok"
        assert body["service"] == "forkops-core-worker"

        code, body = _http_get_json(f"{base}/readyz")
        assert code == 200
        assert body["status"] == "ready"

        # DB failure flips /readyz to 503 while /healthz stays 200
        db_ok["val"] = False
        code, body = _http_get_json(f"{base}/readyz")
        assert code == 503
        assert body["database"] == "unavailable"
        assert _http_get_json(f"{base}/healthz")[0] == 200

        # DB recovers, but consecutive sync failures >= threshold flips /readyz to 503
        db_ok["val"] = True
        state.record_failure(error_type="ConnectTimeout", consecutive_failures=2)
        code, body = _http_get_json(f"{base}/readyz")
        assert code == 503
        assert body["reason"] == "consecutive_sync_failures"

        # Successful sync restores /readyz to 200
        state.record_success()
        code, body = _http_get_json(f"{base}/readyz")
        assert code == 200
        assert body["status"] == "ready"

        # Unknown path returns 404
        assert _http_get_json(f"{base}/unknown")[0] == 404
    finally:
        srv.close()
