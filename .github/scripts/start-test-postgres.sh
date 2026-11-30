#!/usr/bin/env bash
# Starts a THROWAWAY PostgreSQL cluster for the database tests and creates the
# databases and role they expect, with the same privileges as a local setup:
#
#   role aether_x_app       LOGIN, not superuser, cannot create databases or roles
#   aether_x_dev            empty; read-only connection checks only
#   aether_x_test           tests rebuild its schema with the Alembic migrations
#
# Usage: start-test-postgres.sh <pg bin dir> <data dir> <port>
# Needs CI_PG_ADMIN_PASSWORD and AETHER_DB_PASSWORD in the environment. Both are
# CI-only values for a cluster that exists for one job; never a real password.
#
# The cluster listens on localhost only, uses password (SCRAM) authentication
# for every connection, and lives entirely in <data dir>.
set -euo pipefail

bin=$1 data=$2 port=$3
: "${CI_PG_ADMIN_PASSWORD:?}" "${AETHER_DB_PASSWORD:?}"

if [[ -e "$data" ]]; then
  echo "refusing to use existing directory $data" >&2
  exit 1
fi

pwfile=$(mktemp)
trap 'rm -f "$pwfile"' EXIT
printf '%s\n' "$CI_PG_ADMIN_PASSWORD" > "$pwfile"
"$bin/initdb" --pgdata="$data" --username=postgres --pwfile="$pwfile" \
  --auth=scram-sha-256 --encoding=UTF8 --locale=C >/dev/null
"$bin/pg_ctl" --pgdata="$data" --log="$data/server.log" --wait \
  --options="-c listen_addresses=localhost -c port=$port -c unix_socket_directories=''" start

admin() { PGPASSWORD=$CI_PG_ADMIN_PASSWORD "$bin/psql" -X -q -v ON_ERROR_STOP=1 \
  -h localhost -p "$port" -U postgres "$@"; }

admin -d postgres -v app_password="$AETHER_DB_PASSWORD" <<'SQL'
CREATE ROLE aether_x_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'app_password';
CREATE DATABASE aether_x_dev;
CREATE DATABASE aether_x_test;
GRANT CONNECT, TEMPORARY ON DATABASE aether_x_dev, aether_x_test TO aether_x_app;
SQL
for db in aether_x_dev aether_x_test; do
  admin -d "$db" -c "GRANT USAGE, CREATE ON SCHEMA public TO aether_x_app;"
done
echo "PostgreSQL $("$bin/postgres" --version | awk '{print $3}') ready on localhost:$port"
