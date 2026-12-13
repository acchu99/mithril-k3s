#!/bin/sh
# 10-app-roles.sh - per-app roles and databases on the shared Postgres (openwebui, gitea). Idempotent.
# Runs automatically once, on first initdb (docker-entrypoint-initdb.d). On an existing data dir, `lab bootstrap`
# re-runs it to create missing roles/DBs or rotate passwords:
#   kubectl -n lab exec postgres-0 -- /docker-entrypoint-initdb.d/10-app-roles.sh
# Passwords come from the pod env (Secrets postgres-openwebui / postgres-gitea, key PASSWORD) and never reach argv:
# they are fed to psql on stdin. They must be token_urlsafe output ([A-Za-z0-9_-]), which also makes them safe
# inside a psql quoted variable and inside a URL without escaping.
set -eu

need() { # name value
  case $2 in
    ''|*[!A-Za-z0-9_-]*) echo "10-app-roles: $1 is empty or has characters outside [A-Za-z0-9_-]" >&2; exit 1 ;;
  esac
}
need OPENWEBUI_DB_PASSWORD "${OPENWEBUI_DB_PASSWORD:-}"
need GITEA_DB_PASSWORD "${GITEA_DB_PASSWORD:-}"

# local unix socket (trust for local connections inside the pod; TCP is scram-sha-256 only)
psql -v ON_ERROR_STOP=1 --no-psqlrc -q -U "${POSTGRES_USER:-postgres}" -d postgres <<EOSQL
\set ow_pw '${OPENWEBUI_DB_PASSWORD}'
\set gt_pw '${GITEA_DB_PASSWORD}'
SELECT format('CREATE ROLE %I LOGIN', r) FROM unnest(ARRAY['openwebui', 'gitea']) AS r
  WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) \gexec
ALTER ROLE openwebui WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION CONNECTION LIMIT 20 PASSWORD :'ow_pw';
ALTER ROLE gitea WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION CONNECTION LIMIT 20 PASSWORD :'gt_pw';
SELECT format('CREATE DATABASE %I OWNER %I ENCODING %L TEMPLATE template0', d, d, 'UTF8')
  FROM unnest(ARRAY['openwebui', 'gitea']) AS d
  WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = d) \gexec
REVOKE ALL ON DATABASE openwebui FROM PUBLIC;
REVOKE ALL ON DATABASE gitea FROM PUBLIC;
GRANT ALL ON DATABASE openwebui TO openwebui;
GRANT ALL ON DATABASE gitea TO gitea;
EOSQL
echo "10-app-roles: roles and databases openwebui, gitea ok"
