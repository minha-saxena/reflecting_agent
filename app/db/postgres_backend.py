"""PostgreSQL backend. Every query runs in a READ ONLY transaction that is always rolled back."""
from typing import Optional
import psycopg
from psycopg import errors, sql as pgsql
from psycopg_pool import ConnectionPool, PoolTimeout
from app.core.config import settings
from app.db.errors import QueryError, DatabaseUnavailableError
from app.utils.logger import get_logger

logger = get_logger(__name__)

DIALECT = "PostgreSQL"

_pool: Optional[ConnectionPool] = None
_schema_info: Optional[str] = None


def _configure(conn: psycopg.Connection) -> None:
    conn.execute(pgsql.SQL("SET search_path TO {}").format(pgsql.Identifier(settings.POSTGRES_SCHEMA)))


def init() -> None:
    global _pool, _schema_info
    if _pool is not None:
        return
    _pool = ConnectionPool(
        settings.POSTGRES_URL.get_secret_value(),
        min_size=settings.POSTGRES_POOL_MIN,
        max_size=settings.POSTGRES_POOL_MAX,
        # Defence in depth: the session default is read-only too, on top of the
        # per-transaction READ ONLY below. Use a SELECT-only role in production.
        kwargs={"autocommit": True, "options": "-c default_transaction_read_only=on"},
        configure=_configure,
        name="sql-agent",
        open=True,
    )
    try:
        _pool.wait(timeout=10)
        _schema_info = _introspect_schema()
        logger.info("Database: PostgreSQL (schema=%s, read-only).", settings.POSTGRES_SCHEMA)
    except Exception as e:
        # Start anyway; /ready reports the DB as down until it's reachable
        logger.error("PostgreSQL not reachable at startup: %s", e)


def close() -> None:
    global _pool, _schema_info
    if _pool is not None:
        _pool.close()
    _pool, _schema_info = None, None


def _connection():
    init()
    try:
        return _pool.connection(timeout=5)
    except PoolTimeout as e:
        raise DatabaseUnavailableError("Database is busy or unreachable.") from e


def ping() -> None:
    with _connection() as conn:
        conn.execute("SELECT 1").fetchone()


def schema_info() -> str:
    global _schema_info
    if _schema_info is None:
        _schema_info = _introspect_schema()
    return _schema_info


def _to_jsonable(v):
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    from decimal import Decimal
    if isinstance(v, Decimal):
        return float(v)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if isinstance(v, (bytes, memoryview)):
        return bytes(v).hex()
    if isinstance(v, (list, dict)):
        return v
    return str(v)


def execute(query: str, timeout: float, max_rows: int) -> tuple[list[str], list[list]]:
    try:
        with _connection() as conn:
            with conn.transaction(force_rollback=True):
                conn.execute("SET TRANSACTION READ ONLY")
                conn.execute(f"SET LOCAL statement_timeout = {int(timeout * 1000)}")
                # prepare=True forces the extended protocol, which rejects
                # multiple statements (e.g. "SELECT 1; COMMIT; DELETE ...")
                cur = conn.execute(query, prepare=True)
                columns = [d.name for d in cur.description] if cur.description else []
                rows = [[_to_jsonable(v) for v in r] for r in cur.fetchmany(max_rows + 1)]
                return columns, rows

    except errors.QueryCanceled as e:
        raise QueryError(f"Query exceeded the {timeout:g}s time limit. Write a more efficient query.") from e
    except (errors.ReadOnlySqlTransaction, errors.InsufficientPrivilege) as e:
        raise QueryError(f"[Safety] {e.diag.message_primary}. Only read-only SELECT queries are permitted.") from e
    except errors.SyntaxError as e:
        if "multiple commands" in str(e):
            raise QueryError("[Safety] Only a single SQL statement is allowed.") from e
        raise QueryError(str(e).strip()) from e
    except psycopg.OperationalError as e:
        raise DatabaseUnavailableError("Database connection failed.") from e
    except psycopg.Error as e:
        raise QueryError(str(e).strip()) from e


# ── Introspection ─────────────────────────────────────────────────────────────

_COLUMNS_SQL = """
SELECT c.table_name, c.column_name, c.data_type, c.is_nullable = 'NO',
       col_description(format('%%I.%%I', c.table_schema, c.table_name)::regclass, c.ordinal_position)
FROM information_schema.columns c
JOIN information_schema.tables t
  ON t.table_schema = c.table_schema AND t.table_name = c.table_name
WHERE c.table_schema = %s AND t.table_type IN ('BASE TABLE', 'VIEW')
ORDER BY c.table_name, c.ordinal_position
"""

_TABLE_COMMENTS_SQL = """
SELECT cl.relname, obj_description(cl.oid, 'pg_class')
FROM pg_class cl JOIN pg_namespace ns ON ns.oid = cl.relnamespace
WHERE ns.nspname = %s AND cl.relkind IN ('r', 'v', 'p')
"""

_PK_SQL = """
SELECT kcu.table_name, kcu.column_name
FROM information_schema.table_constraints tc
JOIN information_schema.key_column_usage kcu
  ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
WHERE tc.constraint_type = 'PRIMARY KEY' AND tc.table_schema = %s
"""

_FK_SQL = """
SELECT cl.relname, att.attname, fcl.relname, fatt.attname
FROM pg_constraint con
JOIN pg_class cl ON cl.oid = con.conrelid
JOIN pg_namespace ns ON ns.oid = cl.relnamespace
JOIN pg_class fcl ON fcl.oid = con.confrelid
JOIN LATERAL unnest(con.conkey, con.confkey) AS k(col, fcol) ON true
JOIN pg_attribute att ON att.attrelid = con.conrelid AND att.attnum = k.col
JOIN pg_attribute fatt ON fatt.attrelid = con.confrelid AND fatt.attnum = k.fcol
WHERE con.contype = 'f' AND ns.nspname = %s
"""


def _fetch_metadata():
    schema = settings.POSTGRES_SCHEMA
    with _connection() as conn:
        cols = conn.execute(_COLUMNS_SQL, (schema,)).fetchall()
        table_comments = dict(conn.execute(_TABLE_COMMENTS_SQL, (schema,)).fetchall())
        pks = set(conn.execute(_PK_SQL, (schema,)).fetchall())
        fks = conn.execute(_FK_SQL, (schema,)).fetchall()
    return cols, table_comments, pks, fks


def get_tables() -> dict[str, list[dict]]:
    cols, _, pks, _ = _fetch_metadata()
    tables: dict[str, list[dict]] = {}
    for table, column, dtype, notnull, _comment in cols:
        tables.setdefault(table, []).append(
            {"name": column, "type": dtype, "notnull": notnull, "pk": (table, column) in pks}
        )
    return tables


def _introspect_schema() -> str:
    """Schema text for the LLM. COMMENT ON TABLE/COLUMN notes are included — use them."""
    cols, table_comments, pks, fks = _fetch_metadata()
    lines = [f"DATABASE SCHEMA (PostgreSQL, schema '{settings.POSTGRES_SCHEMA}')", "=" * 48]
    current = None
    for table, column, dtype, notnull, comment in cols:
        if table != current:
            current = table
            lines.append(f"\nTABLE: {table}")
            if table_comments.get(table):
                lines.append(f"  -- {table_comments[table]}")
        flags = " PRIMARY KEY" if (table, column) in pks else (" NOT NULL" if notnull else "")
        note = f"  -- {comment}" if comment else ""
        lines.append(f"  - {column}  {dtype}{flags}{note}")

    if fks:
        lines.append("\nRELATIONSHIPS")
        for table, column, ref_table, ref_column in fks:
            lines.append(f"  {table}.{column}  →  {ref_table}.{ref_column}")
    return "\n".join(lines) + "\n"
