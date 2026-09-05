#!/usr/bin/env bash
set -euo pipefail

# Reproduce the Chinook-backed Oda demo without committing the generated SQL.
# Default mode starts/reuses a local pgvector PostgreSQL container and loads
# the checksum-pinned Chinook dataset into it.

readonly CHINOOK_VERSION="v1.4.5"
readonly CHINOOK_URL="https://github.com/lerocha/chinook-database/releases/download/${CHINOOK_VERSION}/Chinook_PostgreSql.sql"
readonly CHINOOK_SHA256="e3fde5c1a5b51a2a91429a702c9ca6e69ba56e6c7f5e112724d70c3d03db695e"

readonly DEFAULT_CONTAINER="oda-pg"
readonly DEFAULT_IMAGE="pgvector/pgvector:pg18"
readonly DEFAULT_PORT="55433"
readonly DEFAULT_USER="postgres"
readonly DEFAULT_PASSWORD="oda"
readonly CHINOOK_SCHEMA="chinook"

skip_docker=0
skip_oda_checks=0

usage() {
  cat <<'EOF'
Usage: bash examples/chinook/bootstrap.sh [options]

Download the checksum-pinned Chinook PostgreSQL dataset, load it into a
local pgvector PostgreSQL database, and print commands for running Oda demo.

Options:
  --skip-docker       Do not start a Docker container; use PGHOST/PGPORT/PGUSER/PGPASSWORD.
                      This is intended for CI or an already-running PostgreSQL.
  --skip-oda-checks   Skip `uv run oda validate` and `uv run oda drift-check` smoke checks.
  -h, --help          Show this help.

Environment:
  ODA_CHINOOK_CONTAINER   Container name in Docker mode (default: oda-pg)
  ODA_CHINOOK_IMAGE       PostgreSQL image in Docker mode (default: pgvector/pgvector:pg18)
  PGHOST                  PostgreSQL host in --skip-docker mode (default: 127.0.0.1)
  PGPORT                  Host port (default: 55433; use 5432 in CI service mode)
  PGUSER                  PostgreSQL user (default: postgres)
  PGPASSWORD              PostgreSQL password (default: oda)
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --skip-docker)
      skip_docker=1
      ;;
    --skip-oda-checks)
      skip_oda_checks=1
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
  shift
done

require_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "missing required command: $1" >&2
    exit 1
  fi
}

verify_checksum() {
  local file="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    printf '%s  %s\n' "$CHINOOK_SHA256" "$file" | sha256sum --check --status
    return
  fi
  if command -v shasum >/dev/null 2>&1; then
    local actual
    actual="$(shasum -a 256 "$file" | awk '{print $1}')"
    if [[ "$actual" != "$CHINOOK_SHA256" ]]; then
      echo "checksum mismatch for $file" >&2
      echo "expected: $CHINOOK_SHA256" >&2
      echo "actual:   $actual" >&2
      exit 1
    fi
    return
  fi
  echo "missing checksum tool: install sha256sum or shasum" >&2
  exit 1
}

wait_for_container_postgres() {
  local container="$1"
  local user="$2"
  for _ in {1..60}; do
    if docker exec "$container" pg_isready -U "$user" -d postgres >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  echo "PostgreSQL container did not become ready in time" >&2
  exit 1
}

require_cmd curl

container="${ODA_CHINOOK_CONTAINER:-$DEFAULT_CONTAINER}"
image="${ODA_CHINOOK_IMAGE:-$DEFAULT_IMAGE}"
pg_host="${PGHOST:-127.0.0.1}"
pg_port="${PGPORT:-$DEFAULT_PORT}"
pg_user="${PGUSER:-$DEFAULT_USER}"
pg_password="${PGPASSWORD:-$DEFAULT_PASSWORD}"
export PGPASSWORD="$pg_password"

if [[ "$skip_docker" -eq 0 ]]; then
  require_cmd docker
  if docker ps --format '{{.Names}}' | grep -qx "$container"; then
    echo "✓ using running PostgreSQL container: $container"
  elif docker ps -a --format '{{.Names}}' | grep -qx "$container"; then
    echo "→ starting existing PostgreSQL container: $container"
    docker start "$container" >/dev/null
  else
    echo "→ creating PostgreSQL container: $container ($image)"
    docker run \
      --name "$container" \
      --detach \
      --publish "127.0.0.1:${pg_port}:5432" \
      --env POSTGRES_DB=postgres \
      --env POSTGRES_USER="$pg_user" \
      --env POSTGRES_PASSWORD="$pg_password" \
      "$image" >/dev/null
  fi
  wait_for_container_postgres "$container" "$pg_user"
else
  require_cmd psql
  : "${PGHOST:=$pg_host}"
  : "${PGPORT:=$pg_port}"
  : "${PGUSER:=$pg_user}"
  export PGHOST PGPORT PGUSER
fi

sql_file="$(mktemp)"
trap 'rm -f "$sql_file"' EXIT

echo "→ downloading Chinook ${CHINOOK_VERSION}"
curl --fail --location --proto '=https' --tlsv1.2 --silent --show-error \
  --output "$sql_file" "$CHINOOK_URL"

echo "→ verifying checksum"
verify_checksum "$sql_file"

echo "→ loading Chinook database"
if [[ "$skip_docker" -eq 0 ]]; then
  docker exec -i "$container" psql -U "$pg_user" -d postgres -v ON_ERROR_STOP=1 < "$sql_file"
  docker exec -i "$container" psql -U "$pg_user" -d chinook -v ON_ERROR_STOP=1 <<SQL
CREATE SCHEMA IF NOT EXISTS ${CHINOOK_SCHEMA};
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.playlist_track CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.invoice_line CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.invoice CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.track CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.playlist CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.media_type CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.genre CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.album CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.artist CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.customer CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.employee CASCADE;
ALTER TABLE IF EXISTS public.artist SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.album SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.track SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.genre SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.media_type SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.playlist SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.playlist_track SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.customer SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.invoice SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.invoice_line SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.employee SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.artist_artist_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.album_album_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.track_track_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.genre_genre_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.media_type_media_type_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.playlist_playlist_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.customer_customer_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.invoice_invoice_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.invoice_line_invoice_line_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.employee_employee_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
SQL
  docker exec "$container" psql -U "$pg_user" -d chinook -v ON_ERROR_STOP=1 \
    -c "CREATE EXTENSION IF NOT EXISTS vector"
else
  psql --dbname=postgres --set=ON_ERROR_STOP=1 --file="$sql_file"
  psql --dbname=chinook --set=ON_ERROR_STOP=1 <<SQL
CREATE SCHEMA IF NOT EXISTS ${CHINOOK_SCHEMA};
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.playlist_track CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.invoice_line CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.invoice CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.track CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.playlist CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.media_type CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.genre CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.album CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.artist CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.customer CASCADE;
DROP TABLE IF EXISTS ${CHINOOK_SCHEMA}.employee CASCADE;
ALTER TABLE IF EXISTS public.artist SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.album SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.track SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.genre SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.media_type SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.playlist SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.playlist_track SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.customer SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.invoice SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.invoice_line SET SCHEMA ${CHINOOK_SCHEMA};
ALTER TABLE IF EXISTS public.employee SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.artist_artist_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.album_album_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.track_track_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.genre_genre_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.media_type_media_type_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.playlist_playlist_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.customer_customer_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.invoice_invoice_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.invoice_line_invoice_line_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
ALTER SEQUENCE IF EXISTS public.employee_employee_id_seq SET SCHEMA ${CHINOOK_SCHEMA};
SQL
  psql --dbname=chinook --set=ON_ERROR_STOP=1 --command="CREATE EXTENSION IF NOT EXISTS vector"
fi

abox_dsn="postgresql+psycopg://${pg_user}:${pg_password}@${pg_host}:${pg_port}/chinook"

if [[ "$skip_oda_checks" -eq 0 ]]; then
  require_cmd uv
  echo "→ validating Chinook T-Box"
  uv run oda validate examples/chinook/tbox.yaml
  echo "→ checking T-Box mappings against the database"
  uv run oda drift-check --tbox examples/chinook/tbox.yaml --abox "$abox_dsn" >/dev/null
fi

cat <<EOF

✓ Chinook demo database is ready.

A-Box DSN:
  $abox_dsn

Chinook business tables:
  schema: ${CHINOOK_SCHEMA}

Run the Web demo:
  uv run oda demo --tbox examples/chinook/tbox.yaml --abox "$abox_dsn"

Run the CLI demo:
  uv run oda demo --cli --tbox examples/chinook/tbox.yaml --abox "$abox_dsn" -v

Evaluate recall:
  uv run oda eval-recall --tbox examples/chinook/tbox.yaml --abox "$abox_dsn" --golden examples/chinook/recall_golden.yaml

Verify the non-mutating Action lifecycle:
  uv run python examples/chinook/action_demo.py --tbox examples/chinook/tbox.yaml --abox "$abox_dsn"

Note: demo needs chat + embedding settings; eval-recall only needs embedding
settings. The Action lifecycle demo needs neither; configure demo/evaluation
settings in oda.config.yaml, .env, or ODA_* environment variables.
EOF
