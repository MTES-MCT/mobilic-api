#!/usr/bin/env bash
# First deploy of a Scalingo review app: copy the parent (staging) database
# into the review app's own PostgreSQL addon, then apply the PR migrations.
#
# PARENT_DATABASE_URL must be set on the parent app (mobilic-api-staging) to
# its database URL: Scalingo copies the parent's env vars into review apps.
set -euo pipefail

if [[ -z "${PARENT_DATABASE_URL:-}" ]]; then
  echo "PARENT_DATABASE_URL is not set: cannot copy the staging database" >&2
  exit 1
fi

TARGET_DATABASE_URL="${SCALINGO_POSTGRESQL_URL:?SCALINGO_POSTGRESQL_URL is not set}"

if [[ "${PARENT_DATABASE_URL}" = "${TARGET_DATABASE_URL}" ]]; then
  echo "PARENT_DATABASE_URL and SCALINGO_POSTGRESQL_URL are the same database, aborting" >&2
  exit 1
fi

# flask db upgrade reads DATABASE_URL: it must target the review app database.
if [[ "${DATABASE_URL:-}" != "${TARGET_DATABASE_URL}" ]]; then
  echo "DATABASE_URL does not point to the review app database, aborting" >&2
  exit 1
fi

# pg_dump/pg_restore must match the major version of the staging server.
dbclient-fetcher pgsql "${REVIEW_APP_PG_CLIENT_VERSION:-14}"

# Large tables copied empty (structure only) to speed up the copy.
# No foreign key points to them, so the restore stays consistent.
EMPTY_TABLES=(
  email
  notification
  export
  support_action_log
  platform_health_check_run
  # Anonymized archive, only read by the anonymization crons.
  'anon_*'
  temp_id_mapping
  # Real browsers' push endpoints: never push to them from a review app.
  push_subscription
)
EXCLUDE_TABLE_DATA=()
for table in "${EMPTY_TABLES[@]}"; do
  EXCLUDE_TABLE_DATA+=("--exclude-table-data=public.${table}")
done

echo "Copying parent database into review app database..."
# All or nothing: --single-transaction rolls back on the first error,
# including a truncated stream if pg_dump fails midway.
pg_dump --format=custom --no-owner --no-privileges --no-comments \
  "${EXCLUDE_TABLE_DATA[@]}" \
  --dbname "${PARENT_DATABASE_URL}" \
  | pg_restore --single-transaction --no-owner --no-privileges --no-comments \
      --dbname "${TARGET_DATABASE_URL}"

flask db upgrade
