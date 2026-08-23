#!/usr/bin/env bash
set -euo pipefail

# Keep CI data reproducible without committing the generated 586 KB SQL file.
readonly CHINOOK_VERSION="v1.4.5"
readonly CHINOOK_URL="https://github.com/lerocha/chinook-database/releases/download/${CHINOOK_VERSION}/Chinook_PostgreSql.sql"
readonly CHINOOK_SHA256="e3fde5c1a5b51a2a91429a702c9ca6e69ba56e6c7f5e112724d70c3d03db695e"

: "${PGHOST:=127.0.0.1}"
: "${PGPORT:=5432}"
: "${PGUSER:=postgres}"
: "${PGPASSWORD:?PGPASSWORD must be set}"
export PGHOST PGPORT PGUSER

sql_file="$(mktemp)"
trap 'rm -f "$sql_file"' EXIT

curl --fail --location --proto '=https' --tlsv1.2 --silent --show-error \
  --output "$sql_file" "$CHINOOK_URL"
printf '%s  %s\n' "$CHINOOK_SHA256" "$sql_file" | sha256sum --check --status

psql --dbname=postgres --set=ON_ERROR_STOP=1 --file="$sql_file"
psql --dbname=chinook --set=ON_ERROR_STOP=1 --command="CREATE EXTENSION IF NOT EXISTS vector"
