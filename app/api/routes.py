import asyncio
import json
import secrets
import uuid
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Security
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field
from app.agent.graph import reflection_graph
from app.agent.nodes import LLMUnavailableError
from app.agent.state import AgentState, initial_state
from app.agent.tools import sanitize_question
from app.core.config import settings
from app.db.database import DatabaseUnavailableError, dialect, get_schema_info, get_tables, is_demo, ping
from app.llm import check_llm_ready
from app.utils.logger import get_logger

logger = get_logger(__name__)

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_api_key(key: Optional[str] = Security(_api_key_header)) -> None:
    """No-op when API_KEY is unset; otherwise the X-API-Key header must match."""
    if not settings.API_KEY:
        return
    if not key or not secrets.compare_digest(key, settings.API_KEY):
        raise HTTPException(status_code=401, detail="Invalid or missing API key.")


public_router = APIRouter()
router = APIRouter(dependencies=[Depends(require_api_key)])


class QueryRequest(BaseModel):
    # Hard ceiling on raw input; sanitize_question trims to MAX_QUESTION_LENGTH
    question: str = Field(..., min_length=1, max_length=5000)
    max_attempts: Optional[int] = Field(default=None, ge=1, le=settings.MAX_ATTEMPTS_LIMIT)


def _prepare(request: QueryRequest) -> tuple[AgentState, list[str], str]:
    question, warnings = sanitize_question(request.question)
    if not question:
        raise HTTPException(status_code=422, detail="Question must not be blank.")
    request_id = uuid.uuid4().hex[:12]
    for w in warnings:
        logger.warning("[%s] Input warning: %s", request_id, w)
    max_attempts = request.max_attempts or settings.MAX_ATTEMPTS
    logger.info("[%s] Query | max_attempts=%d | chars=%d", request_id, max_attempts, len(question))
    return initial_state(question, get_schema_info(), max_attempts), warnings, request_id


def _result(state: AgentState, warnings: list[str], request_id: str) -> dict:
    return {
        "request_id": request_id,
        "success": state.get("success", False),
        "verified": state.get("verified", False),
        "reviewed": state.get("reviewed", False),
        "question": state.get("question"),
        "sql": state.get("sql"),
        "columns": state.get("result_columns", []),
        "rows": state.get("result_rows", []),
        "truncated": state.get("truncated", False),
        "attempts": state.get("attempt", 0),
        "error": state.get("error"),
        "warnings": warnings,
    }


def _public_error(e: BaseException) -> tuple[int, str]:
    """Map internal failures to a status + message safe to show clients."""
    if isinstance(e, LLMUnavailableError):
        return 503, str(e)
    if isinstance(e, DatabaseUnavailableError):
        return 503, "The database is currently unavailable."
    if isinstance(e, TimeoutError):
        return 504, f"The agent did not finish within {settings.AGENT_TIMEOUT:g}s."
    return 500, "Internal error while running the agent."


# ── Health ────────────────────────────────────────────────────────────────────

@public_router.get("/health")
def health():
    """Liveness: the process is up."""
    return {"status": "ok"}


@public_router.get("/ready")
async def ready():
    """Readiness: the database is queryable and the configured LLM is reachable."""
    checks = {}
    try:
        await asyncio.to_thread(ping)
        checks["database"] = {"ok": True, "detail": "reachable"}
    except Exception as e:
        logger.warning("Readiness: database check failed: %s", e)
        checks["database"] = {"ok": False, "detail": "unreachable"}

    llm_ok, llm_detail = await check_llm_ready()
    if not llm_ok:
        logger.warning("Readiness: LLM check failed: %s", llm_detail)
    checks["llm"] = {"ok": llm_ok, "detail": llm_detail}

    ok = all(c["ok"] for c in checks.values())
    return JSONResponse(status_code=200 if ok else 503, content={"status": "ready" if ok else "not_ready", "checks": checks})


# ── Info ──────────────────────────────────────────────────────────────────────

@router.get("/info")
def info():
    """Non-secret runtime configuration, for the UI header."""
    return {
        "llm_provider": settings.LLM_PROVIDER,
        "model": settings.llm_model_name,
        "db_backend": settings.DB_BACKEND,
        "dialect": dialect(),
        "demo_data": is_demo(),
        "max_attempts": settings.MAX_ATTEMPTS,
        "max_attempts_limit": settings.MAX_ATTEMPTS_LIMIT,
        "reflect_on_success": settings.REFLECT_ON_SUCCESS,
    }


# ── Schema ────────────────────────────────────────────────────────────────────

@router.get("/schema")
def schema():
    try:
        return {"tables": get_tables(), "schema_info": get_schema_info()}
    except DatabaseUnavailableError:
        raise HTTPException(status_code=503, detail="The database is currently unavailable.")


# ── Query (streaming SSE) ─────────────────────────────────────────────────────

def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, default=str)}\n\n"


@router.post("/query/stream")
async def query_stream(request: QueryRequest):
    state, warnings, request_id = _prepare(request)

    async def event_generator():
        seen_steps = 0
        last_state = state
        failure = None

        try:
            async with asyncio.timeout(settings.AGENT_TIMEOUT):
                async for snapshot in reflection_graph.astream(state, stream_mode="values"):
                    last_state = snapshot
                    step_log = snapshot.get("step_log", [])
                    while seen_steps < len(step_log):
                        yield _sse({"type": "step", "step": step_log[seen_steps]})
                        seen_steps += 1

        except Exception as e:
            logger.exception("[%s] Agent error during streaming", request_id)
            _, message = _public_error(e)
            failure = message
            yield _sse({"type": "step", "step": {"step": "error", "title": "Agent error", "error": message}})

        result = _result(last_state, warnings, request_id)
        if failure:
            # A partial state from an aborted run must not look like a success
            result.update(success=False, verified=False, error=failure)
        logger.info(
            "[%s] Stream complete | success=%s | verified=%s | rows=%d | attempts=%d",
            request_id, result["success"], result["verified"], len(result["rows"]), result["attempts"],
        )
        yield _sse({"type": "result", **result})
        yield _sse({"type": "done"})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Request-ID": request_id},
    )


# ── Query (non-streaming) ─────────────────────────────────────────────────────

@router.post("/query")
async def query(request: QueryRequest):
    state, warnings, request_id = _prepare(request)

    try:
        async with asyncio.timeout(settings.AGENT_TIMEOUT):
            final_state = await reflection_graph.ainvoke(state)
    except Exception as e:
        logger.exception("[%s] Agent error", request_id)
        status, message = _public_error(e)
        raise HTTPException(status_code=status, detail=message, headers={"X-Request-ID": request_id})

    result = _result(final_state, warnings, request_id)
    logger.info(
        "[%s] Query complete | success=%s | verified=%s | attempts=%d",
        request_id, result["success"], result["verified"], result["attempts"],
    )
    return {**result, "step_log": final_state.get("step_log", [])}
