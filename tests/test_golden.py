"""
The golden set is only useful if its answers are right and its questions can
tell a right answer from a wrong one. These checks run on the demo DB.
"""
import json
from pathlib import Path
import pytest
from app.agent.tools import execute_sql
from evals.metrics import result_scores
from evals.run_eval import DEFAULT_GOLDEN

GOLDEN = json.loads(DEFAULT_GOLDEN.read_text(encoding="utf-8"))
EXAMPLES = json.loads(
    (Path(__file__).parents[1] / "app" / "agent" / "examples" / "demo.json").read_text(encoding="utf-8")
)
LEVELS = {"easy", "medium", "hard", "extra"}
MISTAKES = [(item, sql) for item in GOLDEN for sql in item.get("mistakes", [])]


def _id(value):
    return value["question"][:60] if isinstance(value, dict) else value[:60]


@pytest.mark.parametrize("item", GOLDEN, ids=_id)
def test_golden_sql_runs(item):
    result = execute_sql(item["sql"])
    assert result["error"] is None
    assert not result["truncated"]


@pytest.mark.parametrize("item", GOLDEN, ids=_id)
def test_golden_item_is_well_formed(item):
    assert item["question"].strip() and item["sql"].strip()
    assert item.get("difficulty") in LEVELS
    assert item.get("tags"), "tag every question so failures can be grouped"
    if item.get("ordered"):
        assert "order by" in item["sql"].lower()


def test_questions_are_unique():
    questions = [i["question"].strip().lower() for i in GOLDEN]
    assert len(questions) == len(set(questions))


def test_no_golden_question_is_a_few_shot_example():
    # The examples are in the agent's prompt; a copied question would test memory, not SQL skill
    examples = {e["question"].strip().lower() for e in EXAMPLES}
    assert not examples & {i["question"].strip().lower() for i in GOLDEN}


def test_every_difficulty_is_covered():
    assert {i["difficulty"] for i in GOLDEN} == LEVELS


@pytest.mark.parametrize("item, mistake", MISTAKES, ids=lambda v: _id(v))
def test_known_mistakes_are_caught(item, mistake):
    # Each "mistake" is a plausible wrong query; the golden answer must expose it
    gold = execute_sql(item["sql"])
    wrong = execute_sql(mistake)
    if wrong["error"]:
        return   # a query that fails is caught too
    scores = result_scores(gold["rows"], wrong["rows"], item.get("ordered", False))
    assert scores["execution_accuracy"] == 0.0


def test_empty_answers_are_scored():
    # A question whose right answer is empty: only an empty result is correct
    item = next(i for i in GOLDEN if "empty-result" in i["tags"])
    assert execute_sql(item["sql"])["rows"] == []
    assert result_scores([], [])["execution_accuracy"] == 1.0
    assert result_scores([], [["Alice Johnson"]])["execution_accuracy"] == 0.0
