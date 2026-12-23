import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.agent.nodes import awarm_up_llm
from app.api.routes import router, public_router
from app.core.config import settings
from app.db.database import close_db, init_db
from app.utils.logger import configure_logging, get_logger

configure_logging(settings.LOG_LEVEL)
logger = get_logger(__name__)


async def keep_warm() -> None:
    """
    Warm the model up at startup. With Ollama, warm it again every
    LLM_WARMUP_INTERVAL seconds: an idle Ollama unloads the model after
    OLLAMA_KEEP_ALIVE, and a cold start on a CPU can outlast LLM_TIMEOUT.
    """
    while True:
        await awarm_up_llm()
        if settings.LLM_PROVIDER != "ollama" or settings.LLM_WARMUP_INTERVAL <= 0:
            return
        await asyncio.sleep(settings.LLM_WARMUP_INTERVAL)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    logger.info("LLM: %s (%s) | DB: %s", settings.LLM_PROVIDER, settings.llm_model_name, settings.DB_BACKEND)
    logger.info(
        "Limits: max_attempts=%d (cap %d), llm_timeout=%.0fs, sql_timeout=%.1fs, max_rows=%d",
        settings.MAX_ATTEMPTS, settings.MAX_ATTEMPTS_LIMIT,
        settings.LLM_TIMEOUT, settings.SQL_TIMEOUT, settings.MAX_RESULT_ROWS,
    )
    if not settings.API_KEY:
        logger.warning("API_KEY is not set — app-level auth is off (fine behind Kong, not if exposed directly).")
    # In the background: startup and /health shouldn't wait on a model load
    warmup = asyncio.create_task(keep_warm()) if settings.LLM_WARMUP else None
    yield
    if warmup:
        warmup.cancel()
    close_db()


app = FastAPI(
    title="SQL Reflection Agent",
    description="LangGraph-powered reflection agent for natural language SQL queries",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-API-Key"],
)

app.include_router(public_router, prefix="/api")
app.include_router(router, prefix="/api")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host=settings.API_HOST, port=settings.API_PORT)
