#!/usr/bin/env sh
# AGRIFY Docker entrypoint
#
# Runs database readiness + schema initialization exactly once (single
# process) before starting Gunicorn. This prevents multiple Gunicorn workers
# from executing schema DDL concurrently, which caused:
#   sqlalchemy.exc.IntegrityError: duplicate key value violates unique
#   constraint "pg_class_relname_nsp_index" (farm_profiles_id_seq already exists)
#
# Never drops, truncates, recreates, or resets existing tables/volumes.
set -e

echo "[entrypoint] Waiting for PostgreSQL at ${DATABASE_URL:-<unset>}..."
python backend/wait_for_db.py

echo "[entrypoint] Initializing database schema (safe, no-op if tables exist)..."
python backend/init_db.py

echo "[entrypoint] Starting Gunicorn..."
exec gunicorn --config gunicorn.conf.py --pythonpath /app/backend api:app
