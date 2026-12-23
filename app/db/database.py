"""
Backend dispatcher. DB_BACKEND in .env selects the implementation:
  sandbox  → app.db.sqlite_backend   (demo data, or SQLITE_PATH read-only)
  postgres → app.db.postgres_backend (POSTGRES_URL, read-only transactions)
"""
from types import ModuleType
from app.core.config import settings
from app.db.errors import QueryError, DatabaseUnavailableError  # noqa: F401 (re-export)


def backend() -> ModuleType:
    if settings.DB_BACKEND == "postgres":
        from app.db import postgres_backend
        return postgres_backend
    else:
        from app.db import sqlite_backend
        return sqlite_backend


def init_db() -> None:
    backend().init()


def close_db() -> None:
    backend().close()


def ping() -> None:
    backend().ping()


def dialect() -> str:
    return backend().DIALECT


def get_schema_info() -> str:
    return backend().schema_info()


def get_tables() -> dict[str, list[dict]]:
    return backend().get_tables()


def execute_readonly(sql: str) -> tuple[list[str], list[list]]:
    """Returns (columns, rows) with up to MAX_RESULT_ROWS + 1 rows."""
    return backend().execute(sql, settings.SQL_TIMEOUT, settings.MAX_RESULT_ROWS)


def is_demo() -> bool:
    return settings.DB_BACKEND == "sandbox" and not settings.SQLITE_PATH
