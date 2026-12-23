import re
from app.core.config import settings
from app.db.database import execute_readonly, QueryError
from app.utils.logger import get_logger

logger = get_logger(__name__)

# ── Question sanitization ─────────────────────────────────────────────────────

_QUESTION_RISK_KEYWORDS = {
    "drop", "delete", "remove", "truncate", "update",
    "insert", "alter", "modify", "destroy", "wipe",
}


def sanitize_question(question: str) -> tuple[str, list[str]]:
    """
    Sanitize the user's natural language question.
    Returns (sanitized_question, list_of_warnings).
    Purely advisory — the real protection is the read-only execution sandbox.
    """
    warnings = []
    question = question.strip()

    if len(question) > settings.MAX_QUESTION_LENGTH:
        question = question[:settings.MAX_QUESTION_LENGTH]
        warnings.append(f"Question truncated to {settings.MAX_QUESTION_LENGTH} characters.")

    found = sorted(kw for kw in _QUESTION_RISK_KEYWORDS if kw in question.lower().split())
    if found:
        warnings.append(
            f"Question contains potentially risky keywords: {found}. "
            "Only read-only queries are allowed."
        )

    return question, warnings


# ── SQL pre-flight ────────────────────────────────────────────────────────────

# Strings, quoted identifiers, Postgres dollar-quoted bodies, and comments
_LITERALS_AND_COMMENTS = re.compile(
    r"""
      '(?:[^']|'')*'                 # 'string' with '' escapes
    | "(?:[^"]|"")*"                 # "identifier"
    | \$(?P<tag>\w*)\$.*?\$(?P=tag)\$  # $tag$ ... $tag$
    | --[^\n]*                       # line comment
    | /\*.*?\*/                      # block comment
    """,
    re.VERBOSE | re.DOTALL,
)


def _check_sql_safety(sql: str) -> str | None:
    """
    Cheap pre-flight check that gives the LLM a clear message.
    Enforcement happens in the backend (SQLite authorizer / Postgres read-only
    transaction); this only catches the obvious cases early.
    """
    code = _LITERALS_AND_COMMENTS.sub(" ", sql).strip()

    if not code:
        return "Empty SQL statement."

    first = code.lstrip("(").split(None, 1)[0].upper()
    if first not in ("SELECT", "WITH"):
        return f"Only SELECT queries are allowed. Got: '{first}'."

    if ";" in code:
        return "Only a single SQL statement is allowed."

    return None


# ── SQL execution ─────────────────────────────────────────────────────────────

def execute_sql(sql: str) -> dict:
    """
    Execute a read-only query on the configured backend.
    Returns { columns, rows, error, truncated }.
    DatabaseUnavailableError propagates: an outage isn't something the agent can fix.
    """
    sql = (sql or "").strip().rstrip(";").strip()
    logger.info("Executing SQL: %s", sql.replace("\n", " "))

    safety_error = _check_sql_safety(sql)
    if safety_error:
        logger.warning("SQL blocked by pre-flight check: %s", safety_error)
        return {"columns": [], "rows": [], "error": f"[Safety] {safety_error}", "truncated": False}

    try:
        columns, rows = execute_readonly(sql)
    except QueryError as e:
        logger.warning("SQL error: %s", e)
        return {"columns": [], "rows": [], "error": str(e), "truncated": False}

    truncated = len(rows) > settings.MAX_RESULT_ROWS
    rows = rows[:settings.MAX_RESULT_ROWS]
    logger.info("SQL executed — %d row(s)%s.", len(rows), " (truncated)" if truncated else "")
    return {"columns": columns, "rows": rows, "error": None, "truncated": truncated}
