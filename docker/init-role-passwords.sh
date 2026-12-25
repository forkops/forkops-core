#!/bin/sh
# Configures LOGIN passwords for the 3 least-privilege NOBYPASSRLS roles during
# PostgreSQL Docker Compose cluster initialization (zero hardcoded passwords).
set -eu

validate_password() {
  var_name="$1"
  val="$2"
  if [ -z "$val" ]; then
    echo "ERROR: $var_name must be set to a strong password." >&2
    exit 1
  fi
  lower="$(printf '%s' "$val" | tr '[:upper:]' '[:lower:]')"
  case "$lower" in
    forkops|postgres|password|changeme|change-me|change-me-before-exposing|default|admin|root|secret)
      echo "ERROR: $var_name must not use a weak or placeholder password." >&2
      exit 1
      ;;
  esac
}

validate_password "FORKOPS_MIGRATOR_PASSWORD" "${FORKOPS_MIGRATOR_PASSWORD:-}"
validate_password "FORKOPS_WORKER_PASSWORD" "${FORKOPS_WORKER_PASSWORD:-}"
validate_password "FORKOPS_MCP_PASSWORD" "${FORKOPS_MCP_PASSWORD:-}"

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  -v db="$POSTGRES_DB" \
  -v migrator_pw="$FORKOPS_MIGRATOR_PASSWORD" \
  -v worker_pw="$FORKOPS_WORKER_PASSWORD" \
  -v mcp_pw="$FORKOPS_MCP_PASSWORD" <<'SQL'
ALTER ROLE forkops_migrator
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS
  PASSWORD :'migrator_pw';

ALTER ROLE forkops_worker
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS
  PASSWORD :'worker_pw';

ALTER ROLE forkops_mcp_server
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS
  PASSWORD :'mcp_pw';

GRANT CONNECT, CREATE ON DATABASE :"db" TO forkops_migrator;
GRANT CONNECT ON DATABASE :"db" TO forkops_worker, forkops_mcp_server;
SQL
