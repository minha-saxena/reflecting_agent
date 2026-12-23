import pytest
from app.agent import nodes
from app.core.config import settings
from app.db.database import init_db


@pytest.fixture(autouse=True)
def _test_settings(monkeypatch):
    # Isolate tests from whatever is in the developer's .env
    monkeypatch.setattr(settings, "API_KEY", "")
    monkeypatch.setattr(settings, "DB_BACKEND", "sandbox")
    monkeypatch.setattr(settings, "SQLITE_PATH", "")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")
    monkeypatch.setattr(settings, "EXAMPLES_PATH", "")
    monkeypatch.setattr(settings, "FEW_SHOT_K", 3)
    monkeypatch.setattr(settings, "FEW_SHOT_STATIC_MAX", 20)
    monkeypatch.setattr(settings, "REFLECT_ON_SUCCESS", True)
    monkeypatch.setattr(settings, "SQL_TIMEOUT", 5.0)
    monkeypatch.setattr(settings, "MAX_RESULT_ROWS", 1000)
    monkeypatch.setattr(settings, "MAX_ATTEMPTS", 3)
    monkeypatch.setattr(settings, "LLM_WARMUP", False)
    init_db()


@pytest.fixture
def fake_llm(monkeypatch):
    """Script LLM replies in order: fake_llm("reply1", "reply2", ...)."""
    calls = []

    def install(*replies):
        it = iter(replies)

        def _invoke(messages, timing=None):
            calls.append(messages)
            try:
                reply = next(it)
            except StopIteration:
                raise AssertionError("LLM called more times than scripted")
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(nodes, "_invoke_llm_with_retry", _invoke)
        return calls

    return install


def sql_reply(sql: str) -> str:
    return f"```sql\n{sql}\n```"


def review(reflection: str, sql: str) -> str:
    return f"REFLECTION: {reflection}\nSQL:\n```sql\n{sql}\n```"
