import pytest
from app.agent.tools import execute_sql, sanitize_question
from app.core.config import settings


@pytest.mark.parametrize("sql", [
    "SELECT name FROM customers",
    "select name from customers;",
    "WITH t AS (SELECT 1 AS x) SELECT x FROM t",
    "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 5) SELECT n FROM r",
    "SELECT 'do not update this' AS note",   # keyword inside a string literal
    "SELECT name, RANK() OVER (ORDER BY id) FROM customers",
])
def test_read_only_queries_allowed(sql):
    assert execute_sql(sql)["error"] is None


@pytest.mark.parametrize("sql", [
    "DROP TABLE customers",
    "DELETE FROM orders",
    "UPDATE products SET price = 0",
    "INSERT INTO customers VALUES (99,'x','x','x','x')",
    "WITH t AS (SELECT 1) DELETE FROM orders",
    "WITH t AS (SELECT 1) INSERT INTO customers SELECT 99,'x','x','x','x' FROM t",
    "PRAGMA table_info(customers)",
    "SELECT * FROM pragma_database_list",
    "ATTACH DATABASE 'x.db' AS x",
    "SELECT load_extension('x')",
    "SELECT 1; DROP TABLE customers",
    "",
    "not sql at all",
])
def test_unsafe_queries_blocked(sql):
    assert execute_sql(sql)["error"]
    # data is untouched
    assert execute_sql("SELECT COUNT(*) FROM orders")["rows"] == [[29]]
    assert execute_sql("SELECT COUNT(*) FROM customers")["rows"] == [[10]]


def test_runaway_query_times_out(monkeypatch):
    monkeypatch.setattr(settings, "SQL_TIMEOUT", 0.2)
    r = execute_sql(
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r) "
        "SELECT COUNT(*) FROM r"
    )
    assert "time limit" in r["error"]


def test_results_truncated(monkeypatch):
    monkeypatch.setattr(settings, "MAX_RESULT_ROWS", 3)
    r = execute_sql("SELECT id FROM orders")
    assert len(r["rows"]) == 3 and r["truncated"] is True


def test_sanitize_question():
    q, warnings = sanitize_question("  please delete all orders  ")
    assert q == "please delete all orders"
    assert any("delete" in w for w in warnings)

    q, warnings = sanitize_question("x" * (settings.MAX_QUESTION_LENGTH + 10))
    assert len(q) == settings.MAX_QUESTION_LENGTH and warnings


@pytest.mark.parametrize("sql", [
    "SELECT 'a;b' AS x",                          # semicolon inside a string
    "SELECT 1 AS x -- trailing; comment",
    "SELECT name FROM customers /* ; */",
])
def test_preflight_ignores_literals_and_comments(sql):
    assert execute_sql(sql)["error"] is None
