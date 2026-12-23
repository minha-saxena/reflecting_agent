import pytest
from pydantic import SecretStr, ValidationError
from app.agent.examples import load_examples, select_examples, static_examples
from app.core.config import Settings, settings
from app import llm


def test_azure_requires_credentials():
    with pytest.raises(ValidationError, match="AZURE_OPENAI_ENDPOINT"):
        Settings(_env_file=None, LLM_PROVIDER="azure_openai")


def test_postgres_requires_url():
    with pytest.raises(ValidationError, match="POSTGRES_URL"):
        Settings(_env_file=None, DB_BACKEND="postgres")


def test_legacy_ollama_env_names_still_work(monkeypatch):
    monkeypatch.setenv("OLLAMA_MAX_RETRIES", "7")
    monkeypatch.setenv("DATABASE_PATH", "x.db")
    s = Settings(_env_file=None)
    assert s.LLM_MAX_RETRIES == 7 and s.SQLITE_PATH == "x.db"


@pytest.mark.parametrize("provider, cls_name", [("ollama", "ChatOllama"), ("azure_openai", "AzureChatOpenAI")])
def test_provider_switch(monkeypatch, provider, cls_name):
    monkeypatch.setattr(settings, "LLM_PROVIDER", provider)
    monkeypatch.setattr(settings, "AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com")
    monkeypatch.setattr(settings, "AZURE_OPENAI_API_KEY", SecretStr("k"))
    monkeypatch.setattr(settings, "AZURE_OPENAI_DEPLOYMENT", "gpt-4o")
    llm.get_chat_model.cache_clear()
    try:
        assert type(llm.get_chat_model()).__name__ == cls_name
    finally:
        llm.get_chat_model.cache_clear()


def test_examples_retrieved_by_similarity():
    load_examples.cache_clear()
    top = select_examples("How much revenue did each customer generate?", k=1)
    assert top and top[0]["question"] == "Total revenue per customer"
    assert select_examples("zzz qqq", k=3) == []


def test_small_example_sets_go_in_the_prompt_whole(monkeypatch):
    load_examples.cache_clear()
    every = load_examples()
    assert every and len(static_examples()) == len(every)
    monkeypatch.setattr(settings, "FEW_SHOT_STATIC_MAX", len(every) - 1)
    assert static_examples() == []          # too many: retrieved per question instead


def test_few_shot_can_be_disabled(monkeypatch):
    monkeypatch.setattr(settings, "FEW_SHOT_K", 0)
    load_examples.cache_clear()
    assert static_examples() == [] and select_examples("revenue per customer") == []


def test_new_settings_have_safe_defaults():
    s = Settings(_env_file=None)
    assert s.REFLECT_ON_SUCCESS is True                  # review stays on unless switched off
    assert s.LLM_WARMUP and s.LLM_WARMUP_TIMEOUT > s.LLM_TIMEOUT
    assert 0 < s.LLM_WARMUP_INTERVAL < 30 * 60           # re-warm before the 30m keep-alive expires
    assert s.OLLAMA_KEEP_ALIVE == "30m"
