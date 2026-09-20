#!/usr/bin/env bash
set -euo pipefail

# Download the checksum-pinned BIRD Mini-Dev PostgreSQL package and import it
# without changing its database layout. The upstream dump has ownership metadata
# for an unavailable source role; PostgreSQL otherwise retains all source objects.

readonly BIRD_PACKAGE_URL="https://drive.usercontent.google.com/download?id=13VLWIwpw5E3d5DUkMvzw7hvHE67a4XkG&export=download&confirm=t"
readonly BIRD_PACKAGE_SHA256="aeb211c0e39010bbdae3838bb5e8bd27dc446ed77495b1709f85ccc9bf67f2be"
readonly BIRD_DUMP_SHA256="31b1da211849d24a57c9af7636da46a5b82fc8a3ca1542bb3ebd8775e9a31cec"
readonly BIRD_QUESTIONS_SHA256="3569beae23b80cb647024f56ee5e10ff51858322175f7634890d865add47e2a2"
readonly BIRD_GOLD_SHA256="8cb1bedb9f6c6723d209b3036a00009470416f6d698c5cabda61dc60e9783eeb"
readonly BIRD_TABLES_SHA256="48aa9febe7282d1690f3ed1f222dc040c182df83812ba4e9bee956084d99c8ff"
readonly DEFAULT_CONTAINER="oda-pg"
readonly DEFAULT_IMAGE="pgvector/pgvector:pg18"
readonly DEFAULT_PORT="55433"
readonly DEFAULT_USER="postgres"
readonly DEFAULT_PASSWORD="oda"
readonly DEFAULT_DATABASE="bird_mini"
readonly SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly ASSET_DIR="${SCRIPT_DIR}/assets"

reset_database=0
skip_docker=0

usage() {
  cat <<'EOF'
Usage: bash examples/bird-mini/bootstrap.sh [options]

Download the checksum-pinned BIRD Mini-Dev PostgreSQL package, retain its
PostgreSQL data, questions, gold SQL, and table metadata under assets/, then
create and load the bird_mini database.

Options:
  --reset          Drop and recreate the target database before import.
  --skip-docker    Use an already-running PostgreSQL instance described by PG* variables.
  -h, --help       Show this help.

Environment:
  ODA_BIRD_MINI_CONTAINER  PostgreSQL container name in Docker mode (default: oda-pg)
  ODA_BIRD_MINI_IMAGE      PostgreSQL image in Docker mode (default: pgvector/pgvector:pg18)
  ODA_BIRD_MINI_DATABASE   Target database name (default: bird_mini)
  ODA_BIRD_MINI_ARCHIVE    Optional previously downloaded official package; its checksum is verified.
  PGHOST, PGPORT, PGUSER, PGPASSWORD  Connection values in --skip-docker mode.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --reset) reset_database=1 ;;
    --skip-docker) skip_docker=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || { echo "missing required command: $1" >&2; exit 1; }
}

verify_checksum() {
  local file="$1"
  local expected="$2"
  local actual
  actual="$(shasum -a 256 "$file" | awk '{print $1}')"
  if [[ "$actual" != "$expected" ]]; then
    echo "checksum mismatch for $file" >&2
    echo "expected: $expected" >&2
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

assets_ready() {
  [[ -f "$ASSET_DIR/BIRD_dev.sql" ]] &&
    [[ -f "$ASSET_DIR/mini_dev_postgresql.json" ]] &&
    [[ -f "$ASSET_DIR/mini_dev_postgresql_gold.sql" ]] &&
    [[ -f "$ASSET_DIR/dev_tables.json" ]]
}

ensure_assets() {
  if assets_ready; then
    echo "→ verifying downloaded BIRD Mini-Dev assets"
    verify_checksum "$ASSET_DIR/BIRD_dev.sql" "$BIRD_DUMP_SHA256"
    verify_checksum "$ASSET_DIR/mini_dev_postgresql.json" "$BIRD_QUESTIONS_SHA256"
    verify_checksum "$ASSET_DIR/mini_dev_postgresql_gold.sql" "$BIRD_GOLD_SHA256"
    verify_checksum "$ASSET_DIR/dev_tables.json" "$BIRD_TABLES_SHA256"
    return
  fi

  local archive
  archive="$(mktemp)"

  if [[ -n "${ODA_BIRD_MINI_ARCHIVE:-}" ]]; then
    [[ -f "$ODA_BIRD_MINI_ARCHIVE" ]] || { echo "ODA_BIRD_MINI_ARCHIVE does not name a file: $ODA_BIRD_MINI_ARCHIVE" >&2; exit 1; }
    echo "→ using supplied BIRD Mini-Dev package"
    cp "$ODA_BIRD_MINI_ARCHIVE" "$archive"
  else
    echo "→ downloading BIRD Mini-Dev complete package"
    curl --fail --location --proto '=https' --tlsv1.2 --silent --show-error --output "$archive" "$BIRD_PACKAGE_URL"
  fi

  echo "→ verifying package checksum"
  verify_checksum "$archive" "$BIRD_PACKAGE_SHA256"
  mkdir -p "$ASSET_DIR"
  unzip -p "$archive" minidev/MINIDEV_postgresql/BIRD_dev.sql > "$ASSET_DIR/BIRD_dev.sql"
  unzip -p "$archive" minidev/MINIDEV/mini_dev_postgresql.json > "$ASSET_DIR/mini_dev_postgresql.json"
  unzip -p "$archive" minidev/MINIDEV/mini_dev_postgresql_gold.sql > "$ASSET_DIR/mini_dev_postgresql_gold.sql"
  unzip -p "$archive" minidev/MINIDEV/dev_tables.json > "$ASSET_DIR/dev_tables.json"

  echo "→ verifying extracted assets"
  verify_checksum "$ASSET_DIR/BIRD_dev.sql" "$BIRD_DUMP_SHA256"
  verify_checksum "$ASSET_DIR/mini_dev_postgresql.json" "$BIRD_QUESTIONS_SHA256"
  verify_checksum "$ASSET_DIR/mini_dev_postgresql_gold.sql" "$BIRD_GOLD_SHA256"
  verify_checksum "$ASSET_DIR/dev_tables.json" "$BIRD_TABLES_SHA256"
  rm -f "$archive"
}

require_cmd curl
require_cmd shasum
require_cmd unzip

container="${ODA_BIRD_MINI_CONTAINER:-$DEFAULT_CONTAINER}"
image="${ODA_BIRD_MINI_IMAGE:-$DEFAULT_IMAGE}"
database="${ODA_BIRD_MINI_DATABASE:-$DEFAULT_DATABASE}"
pg_host="${PGHOST:-127.0.0.1}"
pg_port="${PGPORT:-$DEFAULT_PORT}"
pg_user="${PGUSER:-$DEFAULT_USER}"
pg_password="${PGPASSWORD:-$DEFAULT_PASSWORD}"
export PGPASSWORD="$pg_password"

ensure_assets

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

  if docker exec "$container" psql -U "$pg_user" -d postgres -tAc \
    "SELECT 1 FROM pg_database WHERE datname = '$database'" | grep -qx 1; then
    if [[ "$reset_database" -eq 0 ]]; then
      echo "database already exists: $database (pass --reset to recreate it)" >&2
      exit 1
    fi
    echo "→ dropping PostgreSQL database: $database"
    docker exec "$container" dropdb -U "$pg_user" --force "$database"
  fi
  echo "→ creating PostgreSQL database: $database"
  docker exec "$container" createdb -U "$pg_user" "$database"
  docker exec "$container" psql -U "$pg_user" -d "$database" -v ON_ERROR_STOP=1 \
    -c "CREATE EXTENSION IF NOT EXISTS vector" >/dev/null
  echo "→ loading BIRD Mini-Dev PostgreSQL data"
  sed -E '/^ALTER (TABLE|SEQUENCE).* OWNER TO xiaolongli;$/d' "$ASSET_DIR/BIRD_dev.sql" | \
    docker exec -i "$container" psql -q -U "$pg_user" -d "$database" -v ON_ERROR_STOP=1
else
  require_cmd psql
  require_cmd createdb
  require_cmd dropdb
  if psql -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = '$database'" | grep -qx 1; then
    if [[ "$reset_database" -eq 0 ]]; then
      echo "database already exists: $database (pass --reset to recreate it)" >&2
      exit 1
    fi
    echo "→ dropping PostgreSQL database: $database"
    dropdb --force "$database"
  fi
  echo "→ creating PostgreSQL database: $database"
  createdb "$database"
  psql -d "$database" -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS vector" >/dev/null
  echo "→ loading BIRD Mini-Dev PostgreSQL data"
  sed -E '/^ALTER (TABLE|SEQUENCE).* OWNER TO xiaolongli;$/d' "$ASSET_DIR/BIRD_dev.sql" | \
    psql -q -d "$database" -v ON_ERROR_STOP=1
fi

cat <<EOF

✓ BIRD Mini-Dev A-Box is ready.

A-Box DSN:
  postgresql+psycopg://${pg_user}:${pg_password}@${pg_host}:${pg_port}/${database}

Benchmark assets:
  data:      $ASSET_DIR/BIRD_dev.sql
  questions: $ASSET_DIR/mini_dev_postgresql.json
  gold SQL:  $ASSET_DIR/mini_dev_postgresql_gold.sql
  metadata:  $ASSET_DIR/dev_tables.json

The database contains 11 source domains and 500 PostgreSQL question/SQL pairs.
EOF
