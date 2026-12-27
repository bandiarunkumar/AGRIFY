#!/usr/bin/env python3
"""
Safe database initialization for AGRIFY.

Runs schema creation exactly once, only when the target database has no
user tables. Never drops, truncates, recreates, or resets existing tables,
sequences, or volumes.

Usage (single process, before gunicorn workers start):
    python backend/init_db.py

Designed to be invoked once from docker-entrypoint.sh so Gunicorn workers
never execute schema DDL concurrently.
"""

import os
import sys

# Ensure the backend package is importable regardless of CWD.
_BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

from api import app, USE_DB  # noqa: E402  (api no longer calls create_all on import)
from models.database import db  # noqa: E402
from sqlalchemy import inspect  # noqa: E402


def init_db_safe() -> bool:
    """Initialize schema if absent; return True if schema was created."""
    if not USE_DB:
        print("[init_db] DATABASE_URL not set; database disabled, skipping schema init.")
        return False

    with app.app_context():
        inspector = inspect(db.engine)
        existing_tables = inspector.get_table_names()

        if existing_tables:
            print(
                f"[init_db] {len(existing_tables)} table(s) already exist "
                f"({', '.join(sorted(existing_tables))}); skipping create_all()."
            )
            return False

        print("[init_db] No tables found; creating schema...")
        db.create_all()
        print("[init_db] Schema created successfully.")
        return True


if __name__ == "__main__":
    init_db_safe()
