-- Bootstrap script for local Docker Compose PostgreSQL initialization (F-07).
-- Provisions the 3 least-privilege runtime roles alongside the migrator role:
--   1. forkops_migrator   (deploy-time DDL / migrations; NOSUPERUSER NOBYPASSRLS)
--   2. forkops_worker     (DML-only CRM sync worker; NOSUPERUSER NOBYPASSRLS)
--   3. forkops_mcp_server (non-owner MCP runtime + forkops_package_reader member; NOSUPERUSER NOBYPASSRLS)
--
-- Login passwords are attached out-of-band by 02-init-role-passwords.sh from
-- required environment variables (zero hardcoded fallback passwords). For AWS RDS /
-- Cloud SQL / self-hosted production, run the equivalent role provisioning with
-- strong Secrets Manager passwords out-of-band (see docs/self-hosting.md).

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_package_reader') THEN
    CREATE ROLE forkops_package_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_migrator') THEN
    CREATE ROLE forkops_migrator NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_worker') THEN
    CREATE ROLE forkops_worker NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'forkops_mcp_server') THEN
    CREATE ROLE forkops_mcp_server NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
  END IF;

  GRANT forkops_package_reader TO forkops_mcp_server;

  BEGIN
    GRANT SET ON PARAMETER temp_file_limit TO forkops_mcp_server;
    ALTER ROLE forkops_package_reader SET temp_file_limit = '64MB';
  EXCEPTION WHEN insufficient_privilege OR undefined_object THEN
    NULL;
  END;
END $$;

REVOKE ALL ON SCHEMA public FROM PUBLIC;
ALTER SCHEMA public OWNER TO forkops_migrator;
