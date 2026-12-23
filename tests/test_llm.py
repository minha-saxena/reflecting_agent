"""The LLM call layer: streaming + timing, retries, warm-up and keep-warm."""
import asyncio
import pytest
from langchain_core.messages import AIMessageChunk
from pydantic import SecretStr
from app import llm
from app import main
from app.agent import nodes
from app.agent.graph import reflection_graph
from app.agent.state import initial_state
from app.core.config import settings
from app.db.database import get_schema_info
from tests.conftest import sql_reply, review


def chunks(text, usage=None):
    """A streamed reply: the text in two pieces, then token usage (as providers send it)."""
    half = len(text) // 2
    parts = [AIMessageChunk(content=text[:half]), AIMessageChunk(content=text[half:])]
    if usage:
        prompt, output = usage
        parts.append(AIMessageChunk(content="", usage_metadata={
            "input_tokens": prompt, "output_tokens": output, "total_tokens": prompt + output,
        }))
    return parts


class FakeModel:
    """Replies are played in order; an Exception inside a reply is raised at that point."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def _next(self, messages, kwargs):
        self.calls.append((messages, kwargs))
        return self.replies.pop(0) if self.replies else []

    def stream(self, messages, **kwargs):
        for item in self._next(messages, kwargs):
            if isinstance(item, Exception):
                raise item
            yield item

    def invoke(self, messages, **kwargs):
        reply = self._next(messages, kwargs)
        if isinstance(reply, Exception):
            raise reply

    async def ainvoke(self, messages, **kwargs):
        return self.invoke(messages, **kwargs)


@pytest.fixture
def fast_retries(monkeypatch):
    monkeypatch.setattr(settings, "LLM_RETRY_DELAY", 0)
    monkeypatch.setattr(settings, "LLM_MAX_RETRIES", 3)


# ── Streaming, timing, retries ───────────────────────────────────────────────

def test_llm_call_is_streamed_and_timed(monkeypatch):
    model = FakeModel(chunks("```sql\nSELECT 1\n```", usage=(1500, 12)))
    monkeypatch.setattr(nodes, "get_chat_model", lambda: model)
    timing = {}
    assert nodes._invoke_llm_with_retry([], timing) == "```sql\nSELECT 1\n```"
    assert 0 <= timing["ttft_s"] <= timing["llm_s"]
    assert timing["prompt_tokens"] == 1500 and timing["output_tokens"] == 12


def test_timing_is_optional_and_tokens_may_be_missing(monkeypatch):
    model = FakeModel(chunks("SELECT 1"), chunks("SELECT 2"))
    monkeypatch.setattr(nodes, "get_chat_model", lambda: model)
    assert nodes._invoke_llm_with_retry([]) == "SELECT 1"
    timing = {}
    nodes._invoke_llm_with_retry([], timing)
    assert "ttft_s" in timing and "prompt_tokens" not in timing


def test_retry_restarts_a_broken_stream(monkeypatch, fast_retries):
    model = FakeModel(
        [AIMessageChunk(content="SELECT 1 FR"), ConnectionError("connection dropped")],
        chunks("SELECT 2"),
    )
    monkeypatch.setattr(nodes, "get_chat_model", lambda: model)
    timing = {}
    # Text from the broken attempt must not leak into the answer
    assert nodes._invoke_llm_with_retry([], timing) == "SELECT 2"
    assert len(model.calls) == 2
    assert timing["ttft_s"] <= timing["llm_s"]


def test_llm_unavailable_after_all_retries(monkeypatch, fast_retries):
    monkeypatch.setattr(settings, "LLM_MAX_RETRIES", 2)
    model = FakeModel([ConnectionError("down")], [TimeoutError("still down")])
    monkeypatch.setattr(nodes, "get_chat_model", lambda: model)
    with pytest.raises(nodes.LLMUnavailableError):
        nodes._invoke_llm_with_retry([])
    assert len(model.calls) == 2


def test_llm_steps_record_timing_and_tokens(monkeypatch):
    model = FakeModel(
        chunks(sql_reply("SELECT name FROM customers"), usage=(1500, 12)),
        chunks(review("Query is correct", "SELECT 1"), usage=(1600, 7)),
    )
    monkeypatch.setattr(nodes, "get_chat_model", lambda: model)
    state = reflection_graph.invoke(initial_state("q", get_schema_info(), 3))
    llm_steps = [s for s in state["step_log"] if s["step"] in ("generate", "reflect")]
    assert [s["step"] for s in llm_steps] == ["generate", "reflect"]
    assert all(0 <= s["ttft_s"] <= s["llm_s"] for s in llm_steps)
    assert [s["output_tokens"] for s in llm_steps] == [12, 7]


# ── Warm-up ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("provider, one_token", [
    ("ollama", {"options": {"num_predict": 1}}),
    ("azure_openai", {"max_tokens": 1}),
])
def test_warm_up_asks_for_a_single_token(monkeypatch, provider, one_token):
    monkeypatch.setattr(settings, "LLM_PROVIDER", provider)
    model = FakeModel(None)
    monkeypatch.setattr(nodes, "get_warmup_model", lambda: model)
    assert nodes.warm_up_llm() >= 0
    assert model.calls[0][1] == one_token


def test_warm_up_primes_the_agents_exact_system_prompt(monkeypatch):
    # The server caches by prefix, so the warm-up must send the very same system prompt
    model = FakeModel(None)
    monkeypatch.setattr(nodes, "get_warmup_model", lambda: model)
    nodes.warm_up_llm()
    sent = model.calls[0][0][0].content
    assert sent == nodes._system_message({"schema_info": get_schema_info()}).content


def test_warm_up_failure_is_not_fatal(monkeypatch):
    monkeypatch.setattr(nodes, "get_warmup_model", lambda: FakeModel(TimeoutError("cold start")))
    assert nodes.warm_up_llm() is None


def test_async_warm_up(monkeypatch):
    model = FakeModel(None, TimeoutError("cold start"))
    monkeypatch.setattr(nodes, "get_warmup_model", lambda: model)
    assert asyncio.run(nodes.awarm_up_llm()) >= 0
    assert asyncio.run(nodes.awarm_up_llm()) is None


def test_warmup_model_gets_its_own_timeout(monkeypatch):
    monkeypatch.setattr(settings, "LLM_TIMEOUT", 120.0)
    monkeypatch.setattr(settings, "LLM_WARMUP_TIMEOUT", 600.0)
    llm.get_chat_model.cache_clear()
    llm.get_warmup_model.cache_clear()
    try:
        assert llm.get_chat_model().client_kwargs["timeout"] == 120.0
        assert llm.get_warmup_model().client_kwargs["timeout"] == 600.0
        assert llm.get_chat_model().keep_alive == settings.OLLAMA_KEEP_ALIVE
    finally:
        llm.get_chat_model.cache_clear()
        llm.get_warmup_model.cache_clear()


def test_azure_timeout_is_passed_through(monkeypatch):
    monkeypatch.setattr(settings, "AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com")
    monkeypatch.setattr(settings, "AZURE_OPENAI_API_KEY", SecretStr("k"))
    model = llm.build_chat_model("azure_openai", "gpt-4o", timeout=600.0)
    assert model.request_timeout == 600.0


# ── Keep-warm loop (API) ─────────────────────────────────────────────────────

def _run_keep_warm(monkeypatch, provider, interval):
    warmups, sleeps = [], []

    async def fake_warm_up():
        warmups.append(1)

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise asyncio.CancelledError   # stands in for the API shutting down

    monkeypatch.setattr(settings, "LLM_PROVIDER", provider)
    monkeypatch.setattr(settings, "LLM_WARMUP_INTERVAL", interval)
    monkeypatch.setattr(main, "awarm_up_llm", fake_warm_up)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    try:
        asyncio.run(main.keep_warm())
    except asyncio.CancelledError:
        pass
    return len(warmups), sleeps


def test_ollama_is_rewarmed_until_shutdown(monkeypatch):
    assert _run_keep_warm(monkeypatch, "ollama", 900) == (2, [900, 900])


def test_warm_up_runs_once_when_interval_is_zero(monkeypatch):
    assert _run_keep_warm(monkeypatch, "ollama", 0) == (1, [])


def test_azure_is_warmed_once(monkeypatch):
    # No cold start to prevent, and pings would cost money
    assert _run_keep_warm(monkeypatch, "azure_openai", 900) == (1, [])
