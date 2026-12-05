"""Numbered SQL migration runner. Runs once in entrypoint.sh before uvicorn.

Applies migrations/NNN_*.sql in order, each in its own transaction, under a
Postgres advisory lock so concurrent starters cannot race.
"""
import sys
import time
from pathlib import Path

import psycopg

from app.settings import settings

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
LOCK_KEY = 7_274_270_001


def _connect(deadline_s: float = 45.0) -> psycopg.Connection:
    deadline = time.monotonic() + deadline_s
    while True:
        try:
            return psycopg.connect(settings.psycopg_dsn, autocommit=True, connect_timeout=3)
        except psycopg.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


def run() -> None:
    files = sorted(p for p in MIGRATIONS_DIR.glob("*.sql") if p.name[:3].isdigit())
    with _connect() as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_KEY,))
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                " version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
            )
            applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
            for path in files:
                if path.name in applied:
                    continue
                with conn.transaction():
                    conn.execute(path.read_text(encoding="utf-8"))
                    conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (path.name,))
                print(f"migrate: applied {path.name}", flush=True)
            # A crash mid-delivery leaves leases behind; clear them so retries resume now.
            conn.execute(
                "UPDATE webhook_deliveries SET locked_until = NULL"
                " WHERE state = 'pending' AND locked_until IS NOT NULL"
            )
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:  # report the class only; messages may carry connection details
        print(f"migrate: failed ({type(exc).__name__})", file=sys.stderr, flush=True)
        sys.exit(1)
