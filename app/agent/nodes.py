import re
import time
from langchain_core.messages import SystemMessage, HumanMessage
from app.agent.examples import format_examples, select_examples, static_examples
from app.agent.state import AgentState
from app.agent.tools import execute_sql
from app.core.config import settings
from app.db.database import dialect, get_schema_info
from app.llm import get_chat_model, get_warmup_model
from app.utils.logger import get_logger

logger = get_logger(__name__)


class LLMUnavailableError(RuntimeError):
    """Raised when the LLM cannot be reached after all retries."""


#  LLM with retry

def _invoke_llm_with_retry(messages: list, timing: dict | None = None) -> str:
    """
    Invoke the LLM, retrying with exponential backoff. The response is streamed
    so time-to-first-token can be measured; if `timing` is given it receives
    ttft_s / llm_s (from the first attempt, so retries count) and token counts.
    Raises LLMUnavailableError if all retries are exhausted.
    """
    last_error = None
    start = time.perf_counter()

    for attempt in range(1, settings.LLM_MAX_RETRIES + 1):
        try:
            parts, ttft, usage = [], None, None
            for chunk in get_chat_model().stream(messages):
                if ttft is None and chunk.content:
                    ttft = time.perf_counter() - start
                parts.append(chunk.content)
                if chunk.usage_metadata:
                    usage = chunk.usage_metadata
            if attempt > 1:
                logger.info("LLM responded successfully on attempt %d.", attempt)
            if timing is not None:
                timing["llm_s"] = round(time.perf_counter() - start, 3)
                timing["ttft_s"] = round(ttft, 3) if ttft is not None else timing["llm_s"]
                if usage:
                    timing["prompt_tokens"] = usage.get("input_tokens")
                    timing["output_tokens"] = usage.get("output_tokens")
            return "".join(parts)

        except Exception as e:
            last_error = e
            logger.warning(
                "LLM call failed (%s) — attempt %d/%d. Error: %s",
                settings.LLM_PROVIDER, attempt, settings.LLM_MAX_RETRIES, e,
            )
            if attempt < settings.LLM_MAX_RETRIES:
                time.sleep(settings.LLM_RETRY_DELAY * 2 ** (attempt - 1))

    logger.error(
        "LLM (%s) failed after %d attempt(s). Last error: %s",
        settings.LLM_PROVIDER, settings.LLM_MAX_RETRIES, last_error,
    )
    raise LLMUnavailableError("The language model is currently unavailable.") from last_error


def _warm_up_request() -> tuple[list, dict]:
    """
    A call that loads the model and makes the server cache the shared system
    prompt. The server only needs to process the prompt, so one output token
    is enough.
    """
    messages = [_system_message({"schema_info": get_schema_info()}), HumanMessage(content="Reply with OK.")]
    kwargs = {"options": {"num_predict": 1}} if settings.LLM_PROVIDER == "ollama" else {"max_tokens": 1}
    return messages, kwargs


def warm_up_llm() -> float | None:
    """Warm up before the first question. Returns the seconds it took, or None on failure."""
    start = time.perf_counter()
    messages, kwargs = _warm_up_request()
    try:
        get_warmup_model().invoke(messages, **kwargs)
    except Exception as e:
        logger.warning("LLM warm-up failed: %s", e)
        return None
    elapsed = time.perf_counter() - start
    logger.info("LLM warm-up done in %.1fs.", elapsed)
    return elapsed


async def awarm_up_llm() -> float | None:
    """Async warm_up_llm: cancelling it aborts the request, so shutdown never waits on a cold start."""
    start = time.perf_counter()
    messages, kwargs = _warm_up_request()
    try:
        await get_warmup_model().ainvoke(messages, **kwargs)
    except Exception as e:
        logger.warning("LLM warm-up failed: %s", e)
        return None
    elapsed = time.perf_counter() - start
    logger.info("LLM warm-up done in %.1fs.", elapsed)
    return elapsed


#  Helpers ─

def _extract_sql(text: str) -> str:
    """Pull SQL out of markdown code blocks, or accept raw text that is SQL."""
    m = re.search(r"```sql\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    m = re.search(r"```\s*(.*?)```", text, re.DOTALL)
    if m:
        return m.group(1).strip()
    stripped = text.strip()
    # Never hand prose to the executor
    if re.match(r"^\(?\s*(SELECT|WITH)\b", stripped, re.IGNORECASE):
        return stripped
    return ""


def _normalize_sql(sql: str | None) -> str:
    return re.sub(r"\s+", " ", (sql or "").strip().rstrip(";")).lower()


_APPROVAL_RE = re.compile(r"^\W*(the\s+)?query\s+is\s+correct\b", re.IGNORECASE)


def _system_message(state: AgentState) -> SystemMessage:
    """
    One system prompt holds everything that is the same for every call and
    every question: role, schema, examples and the instructions for all three
    tasks. Generate and reflect calls alternate, and model servers reuse the
    prompt prefix shared with recent requests (Ollama's KV cache, OpenAI/Azure
    prompt caching), so a single shared prefix means each call only processes
    its short task message. Keep anything that varies out of here.
    """
    db = dialect()
    text = f"""You are a {db} SQL expert working on the database below.
Queries must be read-only {db}, use ONLY the tables and columns in this schema,
and follow the business definitions in the schema notes exactly.

Schema:
{state['schema_info']}"""

    examples = static_examples()
    if examples:
        text += f"""

Verified examples for this database (follow their conventions):

{format_examples(examples)}"""

    return SystemMessage(content=text + f"""

Each user message starts with one of these tasks. Do only that task.

TASK: GENERATE
Write a correct, read-only query that answers the question.
Return ONLY the SQL inside a ```sql``` block. No explanation, no prose.
If the question asks to modify data, still return only a SELECT query.

TASK: REVIEW
Act as an extremely strict senior SQL reviewer of the given question, SQL and results.
Assume the query is wrong unless you can prove it satisfies every requirement.
You must verify:
1. Every filter mentioned in the question is present
2. The correct aggregation is used (SUM vs COUNT vs AVG)
3. Grouping and ordering are correct
4. Ranking/limits are applied correctly
5. Date conditions are correct
6. The query is not missing joins or HAVING clauses
7. The SQL matches the meaning of the question, not just part of it
8. The business definitions in the schema notes are applied (e.g. which statuses count)
9. The result shape makes sense ('top 3' returns at most 3 rows; empty results are suspicious)
If ANY requirement is missing, even slightly, the query is incorrect.
If the query is correct, return exactly:
REFLECTION: Query is correct
Otherwise return EXACTLY in this format:
REFLECTION: <one short sentence explaining what is wrong>
SQL:
```sql
<correct SQL>
```

TASK: DEBUG
The given SQL raised an error. Explain briefly why it failed and provide corrected, read-only SQL.
Return exactly:
REFLECTION: ...
SQL: ```sql ... ```""")


def _step(state: AgentState, step: str, title: str, **kwargs) -> list[dict]:
    """A single-item list — step_log uses an append reducer."""
    return [{"step": step, "title": title, "attempt": state.get("attempt", 0), **kwargs}]


#  Node 1: Generate SQL

def node_generate_sql(state: AgentState) -> dict:
    attempt = state.get("attempt", 0)
    last_error = state.get("error")
    reflection = state.get("reflection")

    logger.info("Node: generate_sql | attempt=%d", attempt)

    parts = ["TASK: GENERATE"]
    # Few-shot examples are in the cached system prompt when the set is small;
    # otherwise retrieve the ones closest to this question
    examples = [] if static_examples() else select_examples(state["question"])
    if examples:
        parts.append(f"Verified examples similar to this question (follow their conventions):\n\n{format_examples(examples)}")

    if reflection:
        parts.append(f"""Previous attempt failed or was flagged for revision.
Previous SQL: {state.get('sql') or '(none)'}
Error: {last_error or 'No execution error — query was logically incorrect.'}
Reflection: {reflection}

Using ONLY the tables and columns in the schema, fix the query based on the reflection.""")

    parts.append(f"Question: {state['question']}")
    messages = [
        _system_message(state),
        HumanMessage(content="\n\n".join(parts)),
    ]

    timing = {}
    sql = _extract_sql(_invoke_llm_with_retry(messages, timing))

    if reflection:
        reasoning = f"Regenerated SQL after reflection on: {last_error or 'logical review'}"
    else:
        reasoning = f'Translating: "{state["question"]}"'
        if examples:
            reasoning += f" using {len(examples)} similar verified example(s)"
        elif static_examples():
            reasoning += f" using {len(static_examples())} verified example(s)"

    logger.info("Generated SQL: %s", sql.replace("\n", " "))

    return {
        "sql": sql,
        "step_log": _step(state, "generate", "Generated SQL", reasoning=reasoning, sql=sql, **timing),
    }


#  Node 2: Execute SQL ─

def node_execute_sql(state: AgentState) -> dict:
    attempt = state.get("attempt", 0) + 1
    logger.info("Node: execute_sql | attempt=%d", attempt)

    result = execute_sql(state.get("sql") or "")
    logged = {**state, "attempt": attempt}

    if result["error"]:
        return {
            "attempt": attempt,
            "result_columns": [],
            "result_rows": [],
            "truncated": False,
            "error": result["error"],
            "success": False,
            "verified": False,
            "reviewed": False,
            "step_log": _step(
                logged, "error", "Execution failed",
                sql=state.get("sql"), error=result["error"],
            ),
        }

    n = len(result["rows"])
    title = f"Executed — {n} row(s) returned" + (" (truncated)" if result["truncated"] else "")
    return {
        "attempt": attempt,
        "result_columns": result["columns"],
        "result_rows": result["rows"],
        "truncated": result["truncated"],
        "error": None,
        "success": True,
        "verified": False,
        "reviewed": False,
        "step_log": _step(logged, "execute", title, sql=state.get("sql")),
    }


#  Node 3: Reflect ─

def node_reflect(state: AgentState) -> dict:
    attempt = state.get("attempt", 0)
    has_error = bool(state.get("error"))
    budget_left = attempt < state.get("max_attempts", settings.MAX_ATTEMPTS)
    logger.info("Node: reflect | attempt=%d | has_error=%s", attempt, has_error)

    if has_error:
        task = "TASK: DEBUG"
        details = f"Error:\n{state['error']}"
    else:
        task = "TASK: REVIEW"
        details = (
            f"Returned columns:\n{state['result_columns']}\n\n"
            f"Rows returned: {len(state['result_rows'])}"
            f"{' (truncated)' if state.get('truncated') else ''}\n"
            f"Sample rows:\n{state['result_rows'][:5]}"
        )
    prompt = f"{task}\n\nUser question:\n{state['question']}\n\nGenerated SQL:\n```sql\n{state['sql']}\n```\n\n{details}"

    timing = {}
    content = _invoke_llm_with_retry([_system_message(state), HumanMessage(content=prompt)], timing).strip()

    reflection_match = re.search(r"REFLECTION:\s*(.*?)(?=\bSQL:|$)", content, re.DOTALL | re.IGNORECASE)
    reflection = reflection_match.group(1).strip() if reflection_match else content
    sql_part = content[reflection_match.end():] if reflection_match else content
    proposed_sql = _extract_sql(sql_part)

    approved = not has_error and bool(_APPROVAL_RE.match(reflection))
    has_new_sql = bool(proposed_sql) and _normalize_sql(proposed_sql) != _normalize_sql(state.get("sql"))
    # Only swap in a revision we still have budget to execute, so the final
    # state never pairs results with SQL that produced them.
    apply_revision = not approved and has_new_sql and budget_left

    logger.info(
        "Reflection complete | approved=%s | revised=%s",
        approved, apply_revision,
    )

    update = {
        "reflection": reflection,
        "needs_revision": not approved,
        "verified": approved,
        "reviewed": not has_error,
        "revised": apply_revision,
        "step_log": _step(
            state, "reflect", "Reflection",
            reasoning=reflection,
            sql=proposed_sql if apply_revision else state.get("sql"),
            **timing,
        ),
    }
    if apply_revision:
        update["sql"] = proposed_sql
    return update


#  Node 4: Done

def node_done(state: AgentState) -> dict:
    rows = state.get("result_rows", [])
    success = state.get("error") is None and state.get("attempt", 0) > 0
    logger.info(
        "Node: done | success=%s | reviewed=%s | verified=%s | rows=%d | attempts=%d",
        success, state.get("reviewed"), state.get("verified"), len(rows), state.get("attempt", 0),
    )
    title = f"Done — {len(rows)} row(s) returned" if success else "Stopped — no successful query"
    if success and not state.get("reviewed"):
        title += " (review skipped)"
    return {
        "success": success,
        "step_log": _step(state, "done", title, sql=state.get("sql")),
    }
