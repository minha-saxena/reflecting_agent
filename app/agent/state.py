import operator
from typing import Annotated, Optional, TypedDict


class AgentState(TypedDict, total=False):
    question: str                               # original user question
    schema_info: str                            # DB schema string
    sql: Optional[str]                          # SQL to execute next / last executed
    result_columns: list                        # column names from execution
    result_rows: list                           # rows from execution
    truncated: bool                             # rows capped at MAX_RESULT_ROWS
    error: Optional[str]                        # last execution error
    reflection: Optional[str]                   # LLM's review of the last attempt
    attempt: int                                # number of SQL executions so far
    max_attempts: int                           # max SQL executions allowed
    step_log: Annotated[list[dict], operator.add]   # nodes append; UI timeline
    needs_revision: bool                        # reviewer rejected the last result
    revised: bool                               # reviewer supplied SQL to run next
    reviewed: bool                              # the reviewer saw the latest result
    verified: bool                              # reviewer approved the final result
    success: bool                               # final SQL executed without error


def initial_state(question: str, schema_info: str, max_attempts: int) -> AgentState:
    return {
        "question": question,
        "schema_info": schema_info,
        "sql": None,
        "result_columns": [],
        "result_rows": [],
        "truncated": False,
        "error": None,
        "reflection": None,
        "attempt": 0,
        "max_attempts": max_attempts,
        "step_log": [],
        "needs_revision": False,
        "revised": False,
        "reviewed": False,
        "verified": False,
        "success": False,
    }
