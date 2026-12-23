"""Parsing the model's replies: which text counts as SQL, and which review counts as approval."""
import pytest
from app.agent import nodes


@pytest.mark.parametrize("reply, sql", [
    ("```sql\nSELECT 1\n```", "SELECT 1"),
    ("```SQL\nSELECT 1\n```", "SELECT 1"),
    ("Here it is:\n```sql\nSELECT 2;\n```\nHope that helps.", "SELECT 2;"),
    ("```\nSELECT 3\n```", "SELECT 3"),
    ("SELECT name FROM customers", "SELECT name FROM customers"),
    ("  with x AS (SELECT 1) SELECT * FROM x", "with x AS (SELECT 1) SELECT * FROM x"),
    ("(SELECT 1) UNION (SELECT 2)", "(SELECT 1) UNION (SELECT 2)"),
])
def test_sql_is_extracted(reply, sql):
    assert nodes._extract_sql(reply) == sql


@pytest.mark.parametrize("reply", [
    "",
    "I can't answer that from this schema.",
    "The answer is 42.",
    "DELETE FROM customers",          # not SQL we'd ever run: only SELECT / WITH pass raw
])
def test_prose_and_non_select_text_is_not_sql(reply):
    assert nodes._extract_sql(reply) == ""


def test_first_sql_block_wins():
    reply = "```sql\nSELECT 1\n```\nor maybe\n```sql\nSELECT 2\n```"
    assert nodes._extract_sql(reply) == "SELECT 1"


@pytest.mark.parametrize("reflection", [
    "Query is correct",
    "Query is correct.",
    "The query is correct",
    "query is correct",
    "**Query is correct**",
])
def test_approvals(reflection):
    assert nodes._APPROVAL_RE.match(reflection)


@pytest.mark.parametrize("reflection", [
    "Query is incorrect",
    "The query is wrong: it ignores cancelled orders",
    "Missing the status filter. Query is correct otherwise",
    "",
])
def test_rejections(reflection):
    assert not nodes._APPROVAL_RE.match(reflection)


@pytest.mark.parametrize("a, b", [
    ("SELECT 1;", "select 1"),
    ("SELECT  name\nFROM customers", "select name from customers"),
])
def test_sql_normalization_ignores_formatting(a, b):
    assert nodes._normalize_sql(a) == nodes._normalize_sql(b)
