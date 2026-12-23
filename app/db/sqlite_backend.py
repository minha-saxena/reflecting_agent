"""SQLite sandbox backend: built-in demo data, or a SQLite file opened read-only."""
import os
import sqlite3
import time
from pathlib import Path
from typing import Optional
from app.core.config import settings
from app.db.errors import QueryError
from app.db.seed import seed_demo_db, DEMO_SCHEMA_INFO
from app.utils.logger import get_logger

logger = get_logger(__name__)

DIALECT = "SQLite"

# Shared-cache in-memory DB: every connection opened with this URI sees the
# same data, as long as at least one connection stays open (the keeper).
_DEMO_URI = "file:sql_agent_demo?mode=memory&cache=shared"

_keeper: Optional[sqlite3.Connection] = None
_schema_info: Optional[str] = None


def is_demo() -> bool:
    return not settings.SQLITE_PATH


def _uri() -> str:
    if is_demo():
        return _DEMO_URI
    return f"{Path(settings.SQLITE_PATH).resolve().as_uri()}?mode=ro"


def init() -> None:
    """Prepare the database once at startup. Safe to call repeatedly."""
    global _keeper, _schema_info
    if _schema_info is not None:
        return

    if is_demo():
        _keeper = sqlite3.connect(_DEMO_URI, uri=True, check_same_thread=False)
        exists = _keeper.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='customers'"
        ).fetchone()
        if not exists:
            seed_demo_db(_keeper)
        _schema_info = DEMO_SCHEMA_INFO
        logger.info("Database: SQLite sandbox (in-memory demo data).")
    else:
        if not os.path.isfile(settings.SQLITE_PATH):
            raise FileNotFoundError(f"SQLITE_PATH not found: {settings.SQLITE_PATH}")
        _schema_info = _introspect_schema()
        logger.info("Database: SQLite file (read-only): %s", settings.SQLITE_PATH)


def close() -> None:
    global _keeper, _schema_info
    if _keeper is not None:
        _keeper.close()
    _keeper, _schema_info = None, None


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_uri(), uri=True, check_same_thread=False)
    conn.execute("PRAGMA query_only = ON")
    return conn


def ping() -> None:
    conn = _connect()
    try:
        conn.execute("SELECT 1").fetchone()
    finally:
        conn.close()


def schema_info() -> str:
    init()
    return _schema_info


# ── Sandboxed execution ───────────────────────────────────────────────────────

# Engine-level allowlist: anything not listed (INSERT, UPDATE, DELETE, PRAGMA,
# ATTACH, CREATE, transactions, ...) is denied by SQLite before it runs.
_ALLOWED_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    sqlite3.SQLITE_RECURSIVE,
}

_BLOCKED_FUNCTIONS = {"load_extension"}


def _authorizer(action, arg1, arg2, db_name, trigger):
    if action not in _ALLOWED_ACTIONS:
        return sqlite3.SQLITE_DENY
    # Table-valued pragma functions (e.g. pragma_database_list) surface as READs
    if action == sqlite3.SQLITE_READ and arg1 and arg1.lower().startswith("pragma_"):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and arg2 and arg2.lower() in _BLOCKED_FUNCTIONS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def execute(sql: str, timeout: float, max_rows: int) -> tuple[list[str], list[list]]:
    """
    Run one read-only query. Returns (columns, rows) with up to max_rows + 1 rows
    so the caller can detect truncation. Raises QueryError on failure.
    """
    conn = _connect()
    deadline = time.monotonic() + timeout
    # Called every N VM instructions; a non-zero return aborts the query
    conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
    conn.set_authorizer(_authorizer)
    try:
        cursor = conn.execute(sql)
        columns = [d[0] for d in cursor.description] if cursor.description else []
        rows = [list(r) for r in cursor.fetchmany(max_rows + 1)]
        return columns, rows
    except sqlite3.DatabaseError as e:
        msg = str(e)
        if msg == "interrupted":
            raise QueryError(f"Query exceeded the {timeout:g}s time limit. Write a more efficient query.") from e
        if "not authorized" in msg:
            raise QueryError(f"[Safety] {msg}. Only read-only SELECT queries are permitted.") from e
        raise QueryError(msg) from e
    except (sqlite3.Error, sqlite3.Warning) as e:
        # e.g. ProgrammingError / Warning for multiple statements
        raise QueryError(str(e)) from e
    finally:
        conn.close()


# ── Introspection ─────────────────────────────────────────────────────────────

def get_tables() -> dict[str, list[dict]]:
    conn = _connect()
    try:
        tables = {}
        names = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        for (table,) in names:
            cols = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
            tables[table] = [
                {"name": c[1], "type": c[2], "notnull": bool(c[3]), "pk": bool(c[5])}
                for c in cols
            ]
        return tables
    finally:
        conn.close()


def _introspect_schema() -> str:
    conn = _connect()
    try:
        lines = ["DATABASE SCHEMA (SQLite)", "========================"]
        for table, cols in get_tables().items():
            lines.append(f"\nTABLE: {table}")
            for c in cols:
                flags = " PRIMARY KEY" if c["pk"] else (" NOT NULL" if c["notnull"] else "")
                lines.append(f"  - {c['name']}  {c['type']}{flags}")
            for fk in conn.execute(f'PRAGMA foreign_key_list("{table}")').fetchall():
                lines.append(f"  - FOREIGN KEY {fk[3]} → {fk[2]}({fk[4]})")
        return "\n".join(lines) + "\n"
    finally:
        conn.close()
