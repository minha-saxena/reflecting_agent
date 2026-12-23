from typing import Literal
from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", populate_by_name=True)

    # ── LLM ───────────────────────────────────────────────────────────────────
    # "ollama" (local) or "azure_openai". Switch in .env; no code changes needed.
    LLM_PROVIDER: Literal["ollama", "azure_openai"] = "ollama"

    # Shared by both providers (OLLAMA_* names still accepted for old .env files)
    LLM_MAX_RETRIES: int = Field(default=3, ge=1, validation_alias=AliasChoices("LLM_MAX_RETRIES", "OLLAMA_MAX_RETRIES"))
    LLM_RETRY_DELAY: float = Field(default=0.5, ge=0, validation_alias=AliasChoices("LLM_RETRY_DELAY", "OLLAMA_RETRY_DELAY"))
    LLM_TIMEOUT: float = Field(default=120.0, gt=0, validation_alias=AliasChoices("LLM_TIMEOUT", "OLLAMA_TIMEOUT"))  # seconds per call
    LLM_TEMPERATURE: float = Field(default=0.0, ge=0, validation_alias=AliasChoices("LLM_TEMPERATURE", "OLLAMA_TEMPERATURE"))
    # Load the model (and cache the shared prompt) at API startup, so the
    # first user doesn't pay the cold start
    LLM_WARMUP: bool = True
    # A cold start on a CPU (model load + whole system prompt) can take
    # minutes, far longer than a normal call
    LLM_WARMUP_TIMEOUT: float = Field(default=600.0, gt=0)
    # Ollama only: re-warm this often (seconds) while the API runs, so an idle
    # server keeps the model loaded. Keep it below OLLAMA_KEEP_ALIVE; 0 = startup only.
    LLM_WARMUP_INTERVAL: float = Field(default=900.0, ge=0)

    # Ollama
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "qwen2.5-coder"
    OLLAMA_KEEP_ALIVE: str = "30m"                             # how long the model stays loaded when idle

    # Azure OpenAI
    AZURE_OPENAI_ENDPOINT: str = ""                            # https://<resource>.openai.azure.com
    AZURE_OPENAI_API_KEY: SecretStr = SecretStr("")
    AZURE_OPENAI_API_VERSION: str = "2024-10-21"
    AZURE_OPENAI_DEPLOYMENT: str = ""                          # deployment name, not model name

    # ── Agent ─────────────────────────────────────────────────────────────────
    MAX_ATTEMPTS: int = Field(default=3, ge=1)                 # default when request omits it
    MAX_ATTEMPTS_LIMIT: int = Field(default=5, ge=1)           # hard cap a client may request
    AGENT_TIMEOUT: float = Field(default=300.0, gt=0)          # seconds for a whole agent run
    # Have the reviewer check queries that ran and returned rows. Off ≈ halves
    # LLM calls (faster), but those answers come back unreviewed/unverified.
    # Failed queries and empty results are always reflected on.
    REFLECT_ON_SUCCESS: bool = True
    MAX_QUESTION_LENGTH: int = Field(default=500, ge=1)
    # JSON file of verified {question, sql} pairs used as few-shot examples.
    # Empty → built-in examples for the demo DB, none for other databases.
    EXAMPLES_PATH: str = ""
    FEW_SHOT_K: int = Field(default=3, ge=0)                   # 0 disables few-shot examples
    # Example sets up to this size go entirely into the cached system prompt
    # (fast: no per-question prompt cost); larger ones are retrieved top-K
    FEW_SHOT_STATIC_MAX: int = Field(default=20, ge=0)

    # ── Database ──────────────────────────────────────────────────────────────
    # "sandbox" → SQLite (built-in demo data, or SQLITE_PATH opened read-only)
    # "postgres" → POSTGRES_URL, always in read-only transactions
    DB_BACKEND: Literal["sandbox", "postgres"] = "sandbox"
    SQLITE_PATH: str = Field(default="", validation_alias=AliasChoices("SQLITE_PATH", "DATABASE_PATH"))
    POSTGRES_URL: SecretStr = SecretStr("")                    # postgresql://user:pass@host:5432/db
    POSTGRES_SCHEMA: str = "public"
    POSTGRES_POOL_MIN: int = Field(default=1, ge=0)
    POSTGRES_POOL_MAX: int = Field(default=10, ge=1)
    SQL_TIMEOUT: float = Field(default=5.0, gt=0)              # seconds per SQL execution
    MAX_RESULT_ROWS: int = Field(default=1000, ge=1)

    # ── API ───────────────────────────────────────────────────────────────────
    API_HOST: str = "0.0.0.0"
    API_PORT: int = 8000
    API_KEY: str = ""                                          # empty → app-level auth disabled (e.g. behind Kong)
    CORS_ORIGINS: str = "http://localhost:8501"                # comma-separated
    LOG_LEVEL: str = "INFO"

    # ── UI ────────────────────────────────────────────────────────────────────
    API_BASE: str = "http://localhost:8000/api"

    @model_validator(mode="after")
    def _check_provider_config(self):
        if self.LLM_PROVIDER == "azure_openai":
            missing = [
                name for name, value in (
                    ("AZURE_OPENAI_ENDPOINT", self.AZURE_OPENAI_ENDPOINT),
                    ("AZURE_OPENAI_API_KEY", self.AZURE_OPENAI_API_KEY.get_secret_value()),
                    ("AZURE_OPENAI_DEPLOYMENT", self.AZURE_OPENAI_DEPLOYMENT),
                ) if not value
            ]
            if missing:
                raise ValueError(f"LLM_PROVIDER=azure_openai requires: {', '.join(missing)}")
        if self.DB_BACKEND == "postgres" and not self.POSTGRES_URL.get_secret_value():
            raise ValueError("DB_BACKEND=postgres requires POSTGRES_URL")
        return self

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def llm_model_name(self) -> str:
        return self.OLLAMA_MODEL if self.LLM_PROVIDER == "ollama" else self.AZURE_OPENAI_DEPLOYMENT


settings = Settings()
