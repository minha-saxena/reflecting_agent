from langgraph.graph import StateGraph, END
from app.agent.state import AgentState
from app.core.config import settings
from app.agent.nodes import (
    node_generate_sql,
    node_execute_sql,
    node_reflect,
    node_done,
)


def _after_execute(state: AgentState) -> str:
    """
    After execute:
    - Failed and out of attempts → done (nothing left to try)
    - Failed → reflect (debug the error)
    - Returned rows and REFLECT_ON_SUCCESS is off → done, unreviewed
    - Otherwise → reflect. On the last attempt a successful query is still
      reviewed, but only to set `verified`; no further revision runs.
      Empty results are always reviewed: they're the usual sign of a wrong filter.
    """
    if state.get("error"):
        return "done" if state["attempt"] >= state["max_attempts"] else "reflect"
    if not settings.REFLECT_ON_SUCCESS and state.get("result_rows"):
        return "done"
    return "reflect"


def _after_reflect(state: AgentState) -> str:
    """
    After reflect:
    - Reviewer approved → done
    - Out of attempts → done (last executed SQL + results are kept)
    - Reviewer supplied corrected SQL → execute it directly
    - Otherwise → regenerate from the reflection
    """
    if state.get("verified"):
        return "done"
    if state["attempt"] >= state["max_attempts"]:
        return "done"
    if state.get("revised"):
        return "execute"
    return "generate"


def build_graph():
    graph = StateGraph(AgentState)

    graph.add_node("generate_sql", node_generate_sql)
    graph.add_node("execute_sql",  node_execute_sql)
    graph.add_node("reflect",      node_reflect)
    graph.add_node("done",         node_done)

    graph.set_entry_point("generate_sql")
    graph.add_edge("generate_sql", "execute_sql")

    graph.add_conditional_edges(
        "execute_sql",
        _after_execute,
        {"reflect": "reflect", "done": "done"},
    )
    graph.add_conditional_edges(
        "reflect",
        _after_reflect,
        {"done": "done", "execute": "execute_sql", "generate": "generate_sql"},
    )
    graph.add_edge("done", END)

    return graph.compile()


reflection_graph = build_graph()
