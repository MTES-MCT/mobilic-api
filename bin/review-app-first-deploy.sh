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

DUMP_FILE="/tmp/parent-db.pgsql"

echo "Dumping parent database..."
pg_dump --format=custom --no-owner --no-privileges --no-comments \
  --dbname "${PARENT_DATABASE_URL}" \
  --file "${DUMP_FILE}"

echo "Restoring into review app database..."
# Errors on objects the addon user may not own (extensions...) are reported
# but must not abort the deploy.
pg_restore --clean --if-exists --no-owner --no-privileges --no-comments \
  --dbname "${TARGET_DATABASE_URL}" \
  "${DUMP_FILE}" || echo "pg_restore reported errors (see above), continuing"

rm -f "${DUMP_FILE}"

flask db upgrade
