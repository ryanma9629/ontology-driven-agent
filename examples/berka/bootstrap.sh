#!/usr/bin/env bash
set -euo pipefail

# Load the PKDD'99/Berka financial dataset into a dedicated PostgreSQL database.
# The source archive is pinned to an immutable Git commit and verified by SHA-256.

readonly BERKA_COMMIT="77e9972a1ead107e5f42a91dd989d587bff055a4"
readonly BERKA_URL="https://github.com/jlacko/berka-dataset/archive/${BERKA_COMMIT}.tar.gz"
readonly BERKA_SHA256="b2ed1d6eb09691c60da3985fa97089c3b930919d4717bdac23706f869ec617f4"
readonly DEFAULT_CONTAINER="oda-pg"
readonly DEFAULT_IMAGE="pgvector/pgvector:pg18"
readonly DEFAULT_PORT="55433"
readonly DEFAULT_USER="postgres"
readonly DEFAULT_PASSWORD="oda"
readonly DEFAULT_DATABASE="berka"
readonly BERKA_SCHEMA="berka"
readonly SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

skip_docker=0
skip_oda_checks=0

usage() {
  cat <<'EOF'
Usage: bash examples/berka/bootstrap.sh [options]

Download the checksum-pinned PKDD'99/Berka source archive, create or reuse a
dedicated PostgreSQL database, and load the A-Box into the berka schema.

Options:
  --skip-docker       Use an already-running PostgreSQL instance described by PG* variables.
  --skip-oda-checks   Skip T-Box validation and schema-drift checks after import.
  -h, --help          Show this help.

Environment:
  ODA_BERKA_CONTAINER  PostgreSQL container name in Docker mode (default: oda-pg)
  ODA_BERKA_IMAGE      PostgreSQL image in Docker mode (default: pgvector/pgvector:pg18)
  ODA_BERKA_DATABASE   Target database name (default: berka)
  ODA_BERKA_ARCHIVE    Optional previously downloaded source archive; its checksum is still verified.
  PGHOST, PGPORT, PGUSER, PGPASSWORD  Connection values in --skip-docker mode.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --skip-docker) skip_docker=1 ;;
    --skip-oda-checks) skip_oda_checks=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || { echo "missing required command: $1" >&2; exit 1; }
}

verify_checksum() {
  local archive="$1"
  local actual
  actual="$(shasum -a 256 "$archive" | awk '{print $1}')"
  if [[ "$actual" != "$BERKA_SHA256" ]]; then
    echo "checksum mismatch for Berka source archive" >&2
    echo "expected: $BERKA_SHA256" >&2
    echo "actual:   $actual" >&2
    exit 1
  fi
}

wait_for_postgres() {
  local container="$1"
  local user="$2"
  for _ in {1..60}; do
    docker exec "$container" pg_isready -U "$user" -d postgres >/dev/null 2>&1 && return 0
    sleep 1
  done
  echo "PostgreSQL container did not become ready in time" >&2
  exit 1
}

require_cmd curl
require_cmd tar
require_cmd shasum

container="${ODA_BERKA_CONTAINER:-$DEFAULT_CONTAINER}"
image="${ODA_BERKA_IMAGE:-$DEFAULT_IMAGE}"
database="${ODA_BERKA_DATABASE:-$DEFAULT_DATABASE}"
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
    docker run --name "$container" --detach --publish "127.0.0.1:${pg_port}:5432" \
      --env POSTGRES_DB=postgres --env POSTGRES_USER="$pg_user" \
      --env POSTGRES_PASSWORD="$pg_password" "$image" >/dev/null
  fi
  wait_for_postgres "$container" "$pg_user"
else
  require_cmd psql
fi

archive="$(mktemp)"
data_dir="$(mktemp -d)"
container_data_dir="/tmp/oda-berka-data"
trap 'rm -f "$archive"; rm -rf "$data_dir"' EXIT

provided_archive="${ODA_BERKA_ARCHIVE:-}"
if [[ -n "$provided_archive" ]]; then
  [[ -f "$provided_archive" ]] || { echo "ODA_BERKA_ARCHIVE does not name a file: $provided_archive" >&2; exit 1; }
  echo "→ using supplied Berka source archive"
  cp "$provided_archive" "$archive"
else
  echo "→ downloading Berka source at ${BERKA_COMMIT}"
  curl --fail --location --proto '=https' --tlsv1.2 --silent --show-error --output "$archive" "$BERKA_URL"
fi
echo "→ verifying checksum"
verify_checksum "$archive"
tar --extract --gzip --file "$archive" --strip-components=1 --directory "$data_dir"

if [[ "$skip_docker" -eq 0 ]]; then
  if ! docker exec "$container" psql -U "$pg_user" -d postgres -tAc \
    "SELECT 1 FROM pg_database WHERE datname = '$database'" | grep -qx 1; then
    echo "→ creating PostgreSQL database: $database"
    docker exec "$container" createdb -U "$pg_user" "$database"
  fi
  docker exec "$container" psql -U "$pg_user" -d "$database" -v ON_ERROR_STOP=1 \
    -c "CREATE EXTENSION IF NOT EXISTS vector" >/dev/null
  docker exec "$container" rm -rf "$container_data_dir"
  docker exec "$container" mkdir -p "$container_data_dir"
  docker cp "$data_dir/." "$container:$container_data_dir"
  echo "→ loading Berka A-Box into ${database}.${BERKA_SCHEMA}"
  docker exec -i --workdir "$container_data_dir" "$container" psql -U "$pg_user" -d "$database" \
    -v ON_ERROR_STOP=1 -f - < "$SCRIPT_DIR/import.sql"
  docker exec "$container" rm -rf "$container_data_dir"
else
  if ! psql -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = '$database'" | grep -qx 1; then
    echo "→ creating PostgreSQL database: $database"
    createdb "$database"
  fi
  psql -d "$database" -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS vector" >/dev/null
  echo "→ loading Berka A-Box into ${database}.${BERKA_SCHEMA}"
  (cd "$data_dir" && psql -d "$database" -v ON_ERROR_STOP=1 -f "$SCRIPT_DIR/import.sql")
fi

abox_dsn="postgresql+psycopg://${pg_user}:${pg_password}@${pg_host}:${pg_port}/${database}"
if [[ "$skip_oda_checks" -eq 0 ]]; then
  require_cmd uv
  echo "→ validating Berka T-Box"
  uv run oda validate examples/berka/tbox.yaml --strict
  echo "→ checking T-Box mappings against the database"
  uv run oda drift-check --tbox examples/berka/tbox.yaml --abox "$abox_dsn" >/dev/null
fi

cat <<EOF

✓ Berka A-Box is ready.

A-Box DSN:
  $abox_dsn

Business tables:
  database: $database
  schema:   $BERKA_SCHEMA

Run the Web demo:
  uv run oda demo --tbox examples/berka/tbox.yaml --abox "$abox_dsn"
EOF
