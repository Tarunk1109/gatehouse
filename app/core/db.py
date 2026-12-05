"""Engine, query helpers and transient-error classification.

All SQL is parameterized text(). Never build SQL with f-strings or concatenation.
"""
from functools import lru_cache
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from app.settings import settings

# 16 threadpool tokens + 4 spare per process, so threads never wait on the pool.
engine = create_engine(
    settings.sqlalchemy_url,
    pool_size=16,
    max_overflow=4,
    pool_pre_ping=True,
    pool_recycle=1800,
    hide_parameters=True,  # never put bound values (hashes, emails) in error messages
    connect_args={
        "options": "-c lock_timeout=5s -c statement_timeout=10s -c timezone=UTC",
        "connect_timeout": 5,
    },
)

# SQLSTATEs worth retrying the whole transaction for.
RETRYABLE_SQLSTATES = frozenset({"40001", "40P01"})  # serialization failure, deadlock


@lru_cache(maxsize=2048)
def _sql(statement: str):
    return text(statement)


def one(db: Connection, statement: str, **params: Any) -> dict | None:
    row = db.execute(_sql(statement), params).mappings().first()
    return dict(row) if row is not None else None


def all_rows(db: Connection, statement: str, **params: Any) -> list[dict]:
    return [dict(r) for r in db.execute(_sql(statement), params).mappings().all()]


def scalar(db: Connection, statement: str, **params: Any) -> Any:
    return db.execute(_sql(statement), params).scalar()


def execute(db: Connection, statement: str, **params: Any) -> int:
    """Run a statement and return the affected row count."""
    return db.execute(_sql(statement), params).rowcount


def sqlstate(exc: BaseException) -> str | None:
    if isinstance(exc, DBAPIError):
        return getattr(exc.orig, "sqlstate", None)
    return None


def is_retryable(exc: BaseException) -> bool:
    return sqlstate(exc) in RETRYABLE_SQLSTATES
