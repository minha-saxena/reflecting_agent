import json
import pytest
from fastapi.testclient import TestClient
from app.agent.nodes import LLMUnavailableError
from app.core.config import settings
from app.main import app
from tests.conftest import sql_reply, review


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_schema(client):
    body = client.get("/api/schema").json()
    assert set(body["tables"]) == {"customers", "orders", "products"}


def test_query(client, fake_llm):
    fake_llm(sql_reply("SELECT COUNT(*) AS n FROM customers"), review("Query is correct", "SELECT 1"))
    body = client.post("/api/query", json={"question": "how many customers?"}).json()
    assert body["success"] and body["verified"] and body["reviewed"]
    assert body["rows"] == [[10]] and body["attempts"] == 1
    assert body["request_id"]


@pytest.mark.parametrize("payload", [
    {"question": ""},
    {"question": "   "},
    {"question": "x", "max_attempts": 0},
    {"question": "x", "max_attempts": 999},
    {},
])
def test_query_validation(client, payload):
    assert client.post("/api/query", json=payload).status_code == 422


def test_llm_down_returns_503_without_internals(client, fake_llm):
    fake_llm(LLMUnavailableError("The language model is currently unavailable."))
    r = client.post("/api/query", json={"question": "q"})
    assert r.status_code == 503
    assert "localhost" not in r.text


def test_unexpected_error_is_generic_500(client, fake_llm):
    fake_llm(ValueError("secret internal detail"))
    r = client.post("/api/query", json={"question": "q"})
    assert r.status_code == 500 and "secret" not in r.text


def test_api_key_required_when_configured(client, monkeypatch):
    monkeypatch.setattr(settings, "API_KEY", "s3cret")
    assert client.get("/api/schema").status_code == 401
    assert client.get("/api/schema", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/api/schema", headers={"X-API-Key": "s3cret"}).status_code == 200
    assert client.get("/api/health").status_code == 200   # probes stay public


def _events(response):
    return [json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data: ")]


def test_stream(client, fake_llm):
    fake_llm(sql_reply("SELECT name FROM customers"), review("Query is correct", "SELECT 1"))
    with client.stream("POST", "/api/query/stream", json={"question": "names"}) as r:
        events = _events(r)
    kinds = [e["type"] for e in events]
    assert kinds == ["step"] * 4 + ["result", "done"]
    result = events[-2]
    assert result["success"] and result["verified"] and len(result["rows"]) == 10


def test_stream_error_marks_result_failed(client, fake_llm):
    # First query executes fine, then the reviewer call blows up
    fake_llm(sql_reply("SELECT name FROM customers"), RuntimeError("boom"))
    with client.stream("POST", "/api/query/stream", json={"question": "names"}) as r:
        events = _events(r)
    result = next(e for e in events if e["type"] == "result")
    assert result["success"] is False
    assert "boom" not in json.dumps(events)


def test_info(client):
    body = client.get("/api/info").json()
    assert body["llm_provider"] == "ollama"
    assert body["db_backend"] == "sandbox" and body["dialect"] == "SQLite" and body["demo_data"]


def test_query_without_review_is_marked_unreviewed(client, fake_llm, monkeypatch):
    monkeypatch.setattr(settings, "REFLECT_ON_SUCCESS", False)
    calls = fake_llm(sql_reply("SELECT name FROM customers"))
    body = client.post("/api/query", json={"question": "names"}).json()
    assert body["success"] and not body["reviewed"] and not body["verified"]
    assert body["step_log"][-1]["title"].endswith("(review skipped)")
    assert len(calls) == 1


def test_stream_result_says_whether_it_was_reviewed(client, fake_llm):
    fake_llm(sql_reply("SELECT name FROM customers"), review("Missing filter", "SELECT name FROM customers"))
    with client.stream("POST", "/api/query/stream", json={"question": "names", "max_attempts": 1}) as r:
        result = next(e for e in _events(r) if e["type"] == "result")
    # Reviewed but rejected: the UI shows "Review suggested", not "Not reviewed"
    assert result["reviewed"] and not result["verified"]


def test_info_reports_review_setting(client, monkeypatch):
    assert client.get("/api/info").json()["reflect_on_success"] is True
    monkeypatch.setattr(settings, "REFLECT_ON_SUCCESS", False)
    assert client.get("/api/info").json()["reflect_on_success"] is False
