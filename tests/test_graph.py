from app.agent.graph import reflection_graph
from app.agent.state import initial_state
from app.core.config import settings
from app.db.database import get_schema_info
from tests.conftest import sql_reply, review


def run(max_attempts=3):
    return reflection_graph.invoke(initial_state("q", get_schema_info(), max_attempts))


def steps(state):
    return [s["step"] for s in state["step_log"]]


def test_happy_path_verified_in_one_attempt(fake_llm):
    calls = fake_llm(
        sql_reply("SELECT name FROM customers"),
        review("Query is correct", "SELECT name FROM customers"),
    )
    s = run()
    assert s["success"] and s["verified"] and s["reviewed"]
    assert s["attempt"] == 1
    assert len(s["result_rows"]) == 10
    assert steps(s) == ["generate", "execute", "reflect", "done"]
    assert len(calls) == 2


def test_reviewer_revision_is_executed_directly(fake_llm):
    calls = fake_llm(
        sql_reply("SELECT name FROM customers"),
        review("Missing Chicago filter", "SELECT name FROM customers WHERE city = 'Chicago'"),
        review("Query is correct", "SELECT name FROM customers WHERE city = 'Chicago'"),
    )
    s = run()
    assert s["success"] and s["verified"]
    assert s["sql"] == "SELECT name FROM customers WHERE city = 'Chicago'"
    assert s["result_rows"] == [["Carol White"]]
    assert s["attempt"] == 2
    # No regeneration: the reviewer's SQL goes straight to execute
    assert steps(s) == ["generate", "execute", "reflect", "execute", "reflect", "done"]
    assert len(calls) == 3


def test_execution_error_is_fixed(fake_llm):
    fake_llm(
        sql_reply("SELECT nme FROM customers"),
        review("Column is 'name'", "SELECT name FROM customers"),
        review("Query is correct", "SELECT name FROM customers"),
    )
    s = run()
    assert s["success"] and s["verified"] and s["attempt"] == 2
    assert steps(s)[:2] == ["generate", "error"]


def test_budget_exhausted_keeps_sql_paired_with_results(fake_llm):
    fake_llm(
        sql_reply("SELECT name FROM customers"),
        review("Missing Chicago filter", "SELECT name FROM customers WHERE city = 'Chicago'"),
    )
    s = run(max_attempts=1)
    # The unexecuted revision must not be reported as the final SQL
    assert s["sql"] == "SELECT name FROM customers"
    assert len(s["result_rows"]) == 10
    assert s["success"] and not s["verified"]
    assert s["attempt"] == 1


def test_all_attempts_fail(fake_llm):
    fake_llm(
        sql_reply("SELECT nope FROM customers"),
        review("Try again", "SELECT still_nope FROM customers"),
    )
    s = run(max_attempts=2)
    assert not s["success"] and not s["verified"]
    assert s["error"] and s["attempt"] == 2
    assert steps(s)[-1] == "done"


def test_no_usable_revision_regenerates(fake_llm):
    fake_llm(
        sql_reply("SELECT name FROM customers"),
        "REFLECTION: Wrong, but I have no fix",          # no SQL → regenerate
        sql_reply("SELECT name FROM customers WHERE city = 'Chicago'"),
        review("Query is correct", "SELECT name FROM customers WHERE city = 'Chicago'"),
    )
    s = run()
    assert s["verified"] and s["attempt"] == 2
    assert steps(s) == ["generate", "execute", "reflect", "generate", "execute", "reflect", "done"]


def test_prose_is_never_executed(fake_llm):
    fake_llm(
        "I think you should look at the customers table.",
        review("No SQL was produced", "SELECT name FROM customers"),
        review("Query is correct", "SELECT name FROM customers"),
    )
    s = run()
    assert s["step_log"][1]["error"] == "[Safety] Empty SQL statement."
    assert s["verified"]


def test_review_can_be_skipped_for_successful_queries(fake_llm, monkeypatch):
    monkeypatch.setattr(settings, "REFLECT_ON_SUCCESS", False)
    calls = fake_llm(sql_reply("SELECT name FROM customers"))
    s = run()
    assert s["success"] and not s["reviewed"] and not s["verified"]
    assert steps(s) == ["generate", "execute", "done"]
    assert s["step_log"][-1]["title"].endswith("(review skipped)")
    assert len(calls) == 1


def test_skipping_review_still_reviews_empty_results(fake_llm, monkeypatch):
    monkeypatch.setattr(settings, "REFLECT_ON_SUCCESS", False)
    fake_llm(
        sql_reply("SELECT name FROM customers WHERE city = 'Atlantis'"),
        review("Query is correct", "SELECT 1"),
    )
    s = run()
    assert s["result_rows"] == []
    assert s["reviewed"] and s["verified"]
    assert steps(s) == ["generate", "execute", "reflect", "done"]


def test_skipping_review_still_fixes_errors(fake_llm, monkeypatch):
    monkeypatch.setattr(settings, "REFLECT_ON_SUCCESS", False)
    calls = fake_llm(
        sql_reply("SELECT nme FROM customers"),
        review("Column is 'name'", "SELECT name FROM customers"),
    )
    s = run()
    assert s["success"] and s["attempt"] == 2
    # The fixed query ran but was never reviewed
    assert not s["reviewed"] and not s["verified"]
    assert steps(s) == ["generate", "error", "reflect", "execute", "done"]
    assert len(calls) == 2


def test_examples_are_injected_into_prompt(fake_llm):
    calls = fake_llm(
        sql_reply("SELECT name FROM customers WHERE city = 'Chicago'"),
        review("Query is correct", "SELECT 1"),
    )
    reflection_graph.invoke(initial_state("Which customers are in Chicago?", get_schema_info(), 3))
    prompt = "\n".join(m.content for m in calls[0])
    assert "Verified examples" in prompt
    assert "Which customers live in Chicago?" in prompt


def test_small_example_set_is_static_in_system_prompt(fake_llm):
    calls = fake_llm(
        sql_reply("SELECT name FROM customers WHERE city = 'Chicago'"),
        review("Query is correct", "SELECT 1"),
    )
    reflection_graph.invoke(initial_state("Which customers are in Chicago?", get_schema_info(), 3))
    generate, review_call = calls
    # Same system prompt for both calls, so the model server can cache it
    assert generate[0].content == review_call[0].content
    assert "Which customers live in Chicago?" in generate[0].content
    assert generate[1].content.startswith("TASK: GENERATE")
    assert review_call[1].content.startswith("TASK: REVIEW")


def test_large_example_set_is_retrieved_per_question(fake_llm, monkeypatch):
    monkeypatch.setattr(settings, "FEW_SHOT_STATIC_MAX", 0)
    calls = fake_llm(
        sql_reply("SELECT name FROM customers WHERE city = 'Chicago'"),
        review("Query is correct", "SELECT 1"),
    )
    reflection_graph.invoke(initial_state("Which customers are in Chicago?", get_schema_info(), 3))
    system, human = calls[0]
    assert "Verified examples" not in system.content
    assert "Which customers live in Chicago?" in human.content


def test_rejection_that_repeats_the_same_sql_regenerates(fake_llm):
    calls = fake_llm(
        sql_reply("SELECT name FROM customers"),
        review("Missing Chicago filter", "SELECT  name\nFROM customers;"),   # same query, reformatted
        sql_reply("SELECT name FROM customers WHERE city = 'Chicago'"),
        review("Query is correct", "SELECT 1"),
    )
    s = run()
    # Re-running the same SQL would be pointless, so the generator gets the feedback instead
    assert steps(s) == ["generate", "execute", "reflect", "generate", "execute", "reflect", "done"]
    assert s["verified"] and s["result_rows"] == [["Carol White"]]
    assert "Missing Chicago filter" in calls[2][1].content


def test_approval_text_never_verifies_a_failed_query(fake_llm):
    fake_llm(
        sql_reply("SELECT nme FROM customers"),
        review("Query is correct", "SELECT name FROM customers"),   # nonsense approval of an error
        review("Query is correct", "SELECT 1"),
    )
    s = run()
    assert s["step_log"][2]["step"] == "reflect"
    assert s["attempt"] == 2 and s["sql"] == "SELECT name FROM customers"
    assert s["verified"]   # only the second, successful query was approved


def test_question_never_enters_the_cached_system_prompt(fake_llm):
    calls = fake_llm(
        sql_reply("SELECT name FROM customers WHERE city = 'Chicago'"),
        review("Query is correct", "SELECT 1"),
    )
    reflection_graph.invoke(initial_state("Who lives in Chicago, Illinois?", get_schema_info(), 3))
    for system, human in calls:
        assert "Who lives in Chicago, Illinois?" not in system.content
        assert "Who lives in Chicago, Illinois?" in human.content
    assert all(task in calls[0][0].content for task in ("TASK: GENERATE", "TASK: REVIEW", "TASK: DEBUG"))
