"""
Postgres backend tests. Skipped unless TEST_POSTGRES_URL points at a database
loaded with db/postgres/01-schema.sql, e.g.

  docker compose --profile postgres up -d postgres
  TEST_POSTGRES_URL=postgresql://postgres:<password>@localhost:5432/shop pytest tests/test_postgres.py

Connect as the superuser on purpose: it proves the read-only transaction
blocks writes even without the SELECT-only role.
"""
import os
import pytest
from pydantic import SecretStr
from app.agent.tools import execute_sql
from app.core.config import settings
from app.db import database, postgres_backend

PG_URL = os.getenv("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not PG_URL, reason="TEST_POSTGRES_URL not set")


@pytest.fixture(autouse=True)
def _postgres(monkeypatch, _test_settings):
    monkeypatch.setattr(settings, "DB_BACKEND", "postgres")
    monkeypatch.setattr(settings, "POSTGRES_URL", SecretStr(PG_URL or ""))
    monkeypatch.setattr(settings, "POSTGRES_SCHEMA", "public")
    postgres_backend.close()
    database.init_db()
    yield
    postgres_backend.close()


def _counts():
    return execute_sql("SELECT (SELECT COUNT(*) FROM orders), (SELECT COUNT(*) FROM customers)")["rows"]


def test_select_and_types():
    r = execute_sql(
        "SELECT name, price, order_date FROM orders o JOIN products p ON p.id = o.product_id "
        "WHERE o.id = 1"
    )
    assert r["error"] is None
    assert r["rows"] == [["Laptop Pro 15", 1299.99, "2024-01-10"]]   # Decimal/date → JSON-safe


def test_percent_signs_are_not_placeholders():
    r = execute_sql("SELECT name FROM customers WHERE email LIKE '%@example.com' ORDER BY id LIMIT 1")
    assert r["rows"] == [["Alice Johnson"]]


@pytest.mark.parametrize("sql", [
    "DELETE FROM orders",
    "UPDATE products SET price = 0",
    "WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d",
    "SELECT 1; COMMIT; DELETE FROM orders",
    "SELECT set_config('transaction_read_only', 'off', false)",
    "SELECT * INTO copy_of_orders FROM orders",
    "DO $$ BEGIN DELETE FROM orders; END $$",
])
def test_writes_blocked(sql):
    before = _counts()
    assert execute_sql(sql)["error"]
    assert _counts() == before == [[29, 10]]


def test_statement_timeout(monkeypatch):
    monkeypatch.setattr(settings, "SQL_TIMEOUT", 0.3)
    r = execute_sql("SELECT pg_sleep(2)")
    assert "time limit" in r["error"]


def test_schema_includes_comments_and_relationships():
    info = database.get_schema_info()
    assert "PostgreSQL" in info
    assert "completed orders only" in info            # COMMENT ON TABLE orders
    assert "orders.customer_id  →  customers.id" in info
    assert set(database.get_tables()) == {"customers", "orders", "products"}


def test_readonly_role_cannot_write(monkeypatch):
    ro_url = os.getenv("TEST_POSTGRES_RO_URL")
    if not ro_url:
        pytest.skip("TEST_POSTGRES_RO_URL not set")
    import psycopg
    with psycopg.connect(ro_url, autocommit=True) as conn:
        with pytest.raises(psycopg.Error):
            conn.execute("BEGIN READ WRITE; DELETE FROM orders; COMMIT")


def test_golden_sql_gives_the_same_answers_on_postgres():
    # The golden set is written to be portable; prove it against the SQLite answers
    import json
    import sqlite3
    from app.db.seed import seed_demo_db
    from evals.metrics import result_scores
    from evals.run_eval import DEFAULT_GOLDEN

    lite = sqlite3.connect(":memory:")
    seed_demo_db(lite)
    for item in json.loads(DEFAULT_GOLDEN.read_text(encoding="utf-8")):
        pg = execute_sql(item["sql"])
        assert pg["error"] is None, item["question"]
        expected = lite.execute(item["sql"]).fetchall()
        assert result_scores(expected, pg["rows"], item.get("ordered", False))["execution_accuracy"] == 1.0, item["question"]
