#!/usr/bin/env bash
# Strict full backend validation: every test must run, none may skip.
#
#   export DATABASE_URL_TEST="postgresql+psycopg://<local-role>@localhost:5432/patchproof_test"
#   scripts/full_suite.sh            # extra arguments are passed to pytest
#
# DB_SSLMODE defaults to "disable" (local PostgreSQL has no TLS). The database must already be at the head
# migration (DATABASE_URL="$DATABASE_URL_TEST" alembic upgrade head). Unit tests alone: python -m pytest tests/unit
set -euo pipefail
cd "$(dirname "$0")/.."
export DB_SSLMODE="${DB_SSLMODE:-disable}"
exec "${PYTHON:-python3}" -m pytest --require-db -q "$@"
