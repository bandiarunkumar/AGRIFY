#!/usr/bin/env python3
"""
Wait for PostgreSQL to be ready before schema init / app startup.

Reads DATABASE_URL from the environment and repeatedly attempts a raw
connection until the database accepts connections or a timeout elapses.

Designed to run as a single process in docker-entrypoint.sh before
init_db.py and gunicorn, so Gunicorn workers start only after the database
is reachable.
"""

import os
import sys
import time

import psycopg  # psycopg[binary] is a project dependency


def wait_for_db(timeout: int = 60, interval: float = 2.0) -> bool:
    """Block until DATABASE_URL accepts a connection. Returns True on success."""
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        print("[wait_for_db] DATABASE_URL not set; skipping database wait.")
        return True

    deadline = time.time() + timeout
    attempt = 0
    while time.time() < deadline:
        attempt += 1
        try:
            conn = psycopg.connect(database_url, connect_timeout=3)
            conn.close()
            print(
                f"[wait_for_db] Database reachable after {attempt} attempt(s)."
            )
            return True
        except Exception as exc:  # psycopg.OperationalError, etc.
            print(f"[wait_for_db] Waiting for database... ({exc})")
            time.sleep(interval)

    print(f"[wait_for_db] Timed out after {timeout}s waiting for database.", file=sys.stderr)
    return False


if __name__ == "__main__":
    ok = wait_for_db()
    sys.exit(0 if ok else 1)
