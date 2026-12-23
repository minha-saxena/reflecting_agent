from functools import lru_cache
import httpx
from langchain_core.language_models.chat_models import BaseChatModel
from app.core.config import settings
from app.utils.logger import get_logger

logger = get_logger(__name__)


@lru_cache(maxsize=1)
def get_chat_model() -> BaseChatModel:
    """The chat model for the configured LLM_PROVIDER (cached)."""
    return build_chat_model(settings.LLM_PROVIDER, settings.llm_model_name)


@lru_cache(maxsize=1)
def get_warmup_model() -> BaseChatModel:
    """The same model with a timeout long enough for a cold start (cached)."""
    return build_chat_model(settings.LLM_PROVIDER, settings.llm_model_name, timeout=settings.LLM_WARMUP_TIMEOUT)


def build_chat_model(provider: str, model: str, timeout: float | None = None) -> BaseChatModel:
    """
    Build a chat model for a provider. `model` is the Ollama model name or the
    Azure OpenAI deployment name; `timeout` defaults to LLM_TIMEOUT. Retries
    are handled by the caller, so client-side retries are disabled.
    """
    timeout = timeout or settings.LLM_TIMEOUT
    if provider == "azure_openai":
        from langchain_openai import AzureChatOpenAI

        logger.info(
            "LLM provider: Azure OpenAI | deployment=%s | api_version=%s",
            model, settings.AZURE_OPENAI_API_VERSION,
        )
        return AzureChatOpenAI(
            azure_endpoint=settings.AZURE_OPENAI_ENDPOINT,
            api_key=settings.AZURE_OPENAI_API_KEY,
            api_version=settings.AZURE_OPENAI_API_VERSION,
            azure_deployment=model,
            temperature=settings.LLM_TEMPERATURE,
            timeout=timeout,
            max_retries=0,
        )
    else:
        from langchain_ollama import ChatOllama

        logger.info("LLM provider: Ollama | model=%s @ %s", model, settings.OLLAMA_BASE_URL)
        return ChatOllama(
            model=model,
            base_url=settings.OLLAMA_BASE_URL,
            temperature=settings.LLM_TEMPERATURE,
            keep_alive=settings.OLLAMA_KEEP_ALIVE,
            client_kwargs={"timeout": timeout},
        )


async def check_llm_ready() -> tuple[bool, str]:
    """Cheap readiness probe that doesn't spend tokens. Returns (ok, detail)."""
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            if settings.LLM_PROVIDER == "azure_openai":
                # Any HTTP response (even 401/404) proves DNS, TLS and network path
                await client.get(settings.AZURE_OPENAI_ENDPOINT)
                return True, "endpoint reachable"

            r = await client.get(f"{settings.OLLAMA_BASE_URL.rstrip('/')}/api/tags")
            r.raise_for_status()
            names = {m.get("name", "") for m in r.json().get("models", [])}
            model = settings.OLLAMA_MODEL
            if model in names or f"{model}:latest" in names:
                return True, "model available"
            return False, f"model '{model}' is not pulled"
    except Exception as e:
        return False, f"unreachable: {type(e).__name__}"
