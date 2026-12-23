import pytest
from evals import judge
from evals.metrics import component_match, exact_match, result_scores, results_match
from evals.run_eval import _llm_stats, evaluate_item, summarize
from app.db.database import get_schema_info
from tests.conftest import sql_reply, review


# ── Execution-based ───────────────────────────────────────────────────────────

def test_extra_columns_and_column_order_allowed():
    assert results_match([["NY", 2]], [[2, "NY", "extra"]])


def test_rows_must_line_up():
    gold = [["a", 1], ["b", 2]]
    assert results_match(gold, [["b", 2], ["a", 1]])
    assert not results_match(gold, [["a", 2], ["b", 1]])      # same columns, wrong pairing


def test_ordering_only_when_required():
    assert results_match([["x"], ["y"]], [["y"], ["x"]])
    assert not results_match([["x"], ["y"]], [["y"], ["x"]], ordered=True)


def test_numbers_compared_to_two_decimals():
    assert results_match([[1299.99]], [["1299.990"]])
    assert not results_match([[1.0]], [[1.5]])


def test_partial_credit_precision_recall():
    gold = [["a"], ["b"], ["c"], ["d"]]
    s = result_scores(gold, [["a"], ["b"], ["x"]])   # 2 right, 1 wrong, 2 missing
    assert s["execution_accuracy"] == 0.0
    assert s["result_precision"] == pytest.approx(2 / 3, abs=1e-3)
    assert s["result_recall"] == 0.5
    assert s["result_f1"] == pytest.approx(0.5714, abs=1e-3)


def test_empty_results():
    assert result_scores([], [])["execution_accuracy"] == 1.0
    assert result_scores([["a"]], [])["result_f1"] == 0.0


# ── Structure-based ───────────────────────────────────────────────────────────

def test_exact_match_ignores_formatting():
    assert exact_match("select  name\nfrom customers;", "SELECT name FROM customers") == 1.0
    assert exact_match("SELECT email FROM customers", "SELECT name FROM customers") == 0.0


def test_component_match_pinpoints_missing_filter():
    golden = "SELECT c.name FROM orders o JOIN customers c ON c.id = o.customer_id WHERE o.status = 'completed'"
    pred = "SELECT c.name FROM orders o JOIN customers c ON c.id = o.customer_id"
    r = component_match(pred, golden)
    assert r["components"]["tables"] == 1.0
    assert r["components"]["filter_columns"] == 0.0 and r["components"]["filter_values"] == 0.0
    assert 0 < r["component_match"] < 1


def test_component_match_unparseable():
    assert component_match("not sql ((", "SELECT 1")["component_match"] is None


# ── End to end with a fake agent LLM ──────────────────────────────────────────

GOLD = {"question": "Customers in Chicago", "sql": "SELECT name FROM customers WHERE city = 'Chicago'", "difficulty": "easy"}


def test_reflection_gain_is_measured(fake_llm):
    fake_llm(
        sql_reply("SELECT name FROM customers"),                               # wrong first attempt
        review("Missing Chicago filter", "SELECT name FROM customers WHERE city = 'Chicago'"),
        review("Query is correct", "SELECT 1"),
    )
    row = evaluate_item(GOLD, get_schema_info(), use_judge=False)
    assert row["execution_accuracy"] == 1.0 and row["first_attempt_correct"] == 0.0
    assert row["verified"] == 1.0 and row["attempts"] == 2
    # The saved steps show where the fix came from
    assert [s["step"] for s in row["steps"]] == ["generate", "execute", "reflect", "execute", "reflect", "done"]
    assert row["steps"][2]["reasoning"] == "Missing Chicago filter"

    s = summarize([row])
    assert s["reflection_gain"] == 1.0 and s["fixed_by_reflection"] == 1
    assert s["verified_precision"] == 1.0 and s["false_verified"] == 0


def test_false_verified_is_counted(fake_llm):
    fake_llm(sql_reply("SELECT name FROM customers"), review("Query is correct", "SELECT 1"))
    s = summarize([evaluate_item(GOLD, get_schema_info(), use_judge=False)])
    assert s["execution_accuracy"] == 0.0 and s["false_verified"] == 1
    assert s["result_recall"] == 1.0 and s["result_precision"] == 0.1   # right row buried in 10


def test_judge(monkeypatch):
    monkeypatch.setattr(judge, "_ask", lambda p: 'Sure: {"equivalent": false, "reason": "missing filter"}')
    r = judge.sql_equivalence("q", "SELECT name FROM customers", GOLD["sql"], "schema", "SQLite")
    assert r == {"sql_equivalence": 0.0, "judge_reason": "missing filter"}
    monkeypatch.setattr(judge, "_ask", lambda p: "garbage")
    assert judge.sql_equivalence("q", "SELECT 1", "SELECT 1", "s", "SQLite")["sql_equivalence"] is None


# ── Speed and cost ────────────────────────────────────────────────────────────

def test_llm_stats_from_step_log():
    state = {"step_log": [
        {"step": "generate", "ttft_s": 2.0, "llm_s": 5.0, "prompt_tokens": 1500, "output_tokens": 20},
        {"step": "execute"},
        {"step": "reflect", "ttft_s": 8.0, "llm_s": 9.0, "prompt_tokens": 1600, "output_tokens": 7},
    ]}
    assert _llm_stats(state) == {
        "ttft_s": 2.0,            # first token of the FIRST call is what the user waits for
        "llm_calls": 2,
        "llm_s": 14.0,
        "decode_s": 4.0,          # (5 - 2) + (9 - 8): generating after the first token
        "prompt_tokens": 3100,
        "output_tokens": 27,
    }


def test_llm_stats_without_timing():
    s = _llm_stats({"step_log": [{"step": "execute"}]})
    assert s["ttft_s"] is None and s["llm_calls"] == 0 and s["output_tokens"] is None


def _row(**overrides):
    row = {
        "execution_accuracy": 1.0, "result_precision": 1.0, "result_recall": 1.0, "result_f1": 1.0,
        "valid_sql": 1.0, "exact_match": 0.0, "component_match": 1.0, "first_attempt_correct": 1.0,
        "verified": 1.0, "attempts": 1, "latency_s": 10.0, "ttft_s": 2.0, "llm_calls": 2, "llm_s": 9.0,
        "decode_s": 5.0, "prompt_tokens": 3000, "output_tokens": 50, "difficulty": "easy", "tags": [],
    }
    return {**row, **overrides}


def test_speed_summary():
    rows = [_row(latency_s=10.0, ttft_s=1.0), _row(latency_s=20.0, ttft_s=2.0), _row(latency_s=30.0, ttft_s=9.0)]
    s = summarize(rows)
    assert s["avg_latency_s"] == 20.0 and s["p50_latency_s"] == 20.0 and s["p95_latency_s"] == 30.0
    assert s["avg_ttft_s"] == 4.0 and s["p50_ttft_s"] == 2.0 and s["p95_ttft_s"] == 9.0
    assert s["output_tokens_per_s"] == 10.0             # 150 tokens / 15 s of decoding
    assert s["llm_time_share"] == 0.45                  # 27 s of LLM out of 60 s


def test_breakdowns_by_difficulty_and_tag():
    rows = [
        _row(difficulty="extra", tags=["window"], execution_accuracy=0.0),
        _row(difficulty="easy", tags=["filter"]),
        _row(difficulty="hard", tags=["window", "business-rule"]),
        _row(difficulty="medium", tags=["business-rule"], execution_accuracy=0.0),
    ]
    s = summarize(rows)
    assert list(s["by_difficulty"]) == ["easy", "medium", "hard", "extra"]   # not alphabetical
    assert s["by_tag"]["window"] == {"questions": 2, "execution_accuracy": 0.5, "result_f1": 1.0, "component_match": 1.0}
    assert s["by_tag"]["filter"]["execution_accuracy"] == 1.0


def test_tags_are_recorded_per_question(fake_llm):
    fake_llm(sql_reply("SELECT name FROM customers WHERE city = 'Chicago'"), review("Query is correct", "SELECT 1"))
    row = evaluate_item({**GOLD, "tags": ["filter"]}, get_schema_info(), use_judge=False)
    assert row["tags"] == ["filter"] and row["execution_accuracy"] == 1.0
