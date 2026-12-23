"""
LLM-as-judge SQL equivalence (the RAGAS LLMSQLEquivalence idea).

Execution accuracy only checks today's data: a query missing a filter can
still return the right rows by coincidence. The judge reasons about the SQL
itself, so it catches that — at the cost of an LLM call per question.

A model judging its own SQL tends to agree with itself, so the judge can use a
different (ideally stronger) model than the agent:

    EVAL_JUDGE_PROVIDER=azure_openai   # default: LLM_PROVIDER
    EVAL_JUDGE_MODEL=gpt-4o            # Ollama model or Azure deployment; default: the agent's
"""
import json
import os
import re
from functools import lru_cache

from langchain_core.messages import HumanMessage

from app.core.config import settings
from app.llm import build_chat_model


@lru_cache(maxsize=1)
def judge_model():
    provider = os.getenv("EVAL_JUDGE_PROVIDER", settings.LLM_PROVIDER)
    model = os.getenv("EVAL_JUDGE_MODEL", settings.llm_model_name)
    return provider, model, build_chat_model(provider, model)


def _ask(prompt: str) -> str:
    return judge_model()[2].invoke([HumanMessage(content=prompt)]).content


_PROMPT = """You are an expert SQL reviewer judging whether two {dialect} queries are semantically equivalent.

Database schema:
{schema}

Question:
{question}

Reference SQL (known correct):
```sql
{golden}
```

Candidate SQL:
```sql
{candidate}
```

Two queries are equivalent if they return the same answer to the question for ANY
data consistent with the schema — not just the current data. Ignore formatting,
aliases, column order and extra descriptive columns. Differences in filters, joins,
grouping, aggregation, NULL handling, ranking ties or LIMIT make them NOT equivalent,
unless the schema rules make the difference impossible.

Reply with JSON only: {{"equivalent": true or false, "reason": "<one sentence>"}}"""


def sql_equivalence(question: str, candidate_sql: str, golden_sql: str, schema: str, dialect: str) -> dict:
    """Returns {"sql_equivalence": 1.0|0.0|None, "judge_reason": str}."""
    if not candidate_sql:
        return {"sql_equivalence": 0.0, "judge_reason": "No SQL produced."}

    prompt = _PROMPT.format(
        dialect=dialect, schema=schema, question=question, golden=golden_sql, candidate=candidate_sql,
    )
    try:
        reply = _ask(prompt)
    except Exception as e:
        return {"sql_equivalence": None, "judge_reason": f"judge failed: {e}"}

    match = re.search(r"\{.*\}", reply, re.DOTALL)
    try:
        verdict = json.loads(match.group(0)) if match else None
    except json.JSONDecodeError:
        verdict = None
    if not isinstance(verdict, dict) or not isinstance(verdict.get("equivalent"), bool):
        # Unparseable verdicts are excluded from the average rather than counted as wrong
        return {"sql_equivalence": None, "judge_reason": f"unparseable judge reply: {reply[:200]}"}
    return {
        "sql_equivalence": 1.0 if verdict["equivalent"] else 0.0,
        "judge_reason": str(verdict.get("reason", "")).strip(),
    }
