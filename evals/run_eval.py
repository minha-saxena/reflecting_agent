"""
Text-to-SQL evaluation for the reflection agent. Runs every golden question
through the full agent (real LLM, configured DB) and scores the result.

    python -m evals.run_eval                              # demo golden set
    python -m evals.run_eval --judge                      # + LLM SQL-equivalence judge
    python -m evals.run_eval --label nightly --out evals/runs/today.json --compare evals/runs/yesterday.json
    python -m evals.run_eval --limit 5 --min-accuracy 0.8 # exit 1 below threshold

Golden file: JSON list of {"question", "sql", "ordered"?: bool, "difficulty"?: str,
"tags"?: [str], "mistakes"?: [sql]}. "mistakes" are known-wrong queries the question must
catch; tests/test_golden.py checks they score 0, they're not used here.

Metrics (see evals/metrics.py and evals/judge.py for definitions)
  Answer quality     execution_accuracy, result_precision/recall/f1, valid_sql,
                     exact_match, component_match, sql_equivalence (--judge)
  Reflection         first_attempt_accuracy  — accuracy of the first query executed
                     reflection_gain         — final accuracy minus first-attempt accuracy
                     fixed / broken          — questions reflection fixed / made wrong
  Reviewer trust     verified_precision      — P(correct | verified)
                     verified_recall         — P(verified | correct)
                     false_verified          — wrong answers marked verified (the costly case)
  Cost               avg_attempts, avg_llm_calls, avg_prompt/output_tokens
  Speed              ttft_s                  — time to first token of the first LLM call
                     latency_s               — whole agent run (avg / p50 / p95)
                     llm_time_share          — fraction of latency spent waiting on the LLM
                     output_tokens_per_s (generation speed after the first token),
                     cold_start_s (model load, measured by a warm-up call)
"""
import argparse
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from statistics import mean

from app.agent.graph import reflection_graph
from app.agent.nodes import warm_up_llm
from app.agent.state import initial_state
from app.agent.tools import execute_sql
from app.core.config import settings
from app.db.database import dialect, get_schema_info, init_db
from evals.metrics import component_match, exact_match, result_scores

DEFAULT_GOLDEN = Path(__file__).parent / "golden_demo.json"
_SQLGLOT_DIALECT = {"SQLite": "sqlite", "PostgreSQL": "postgres"}


def _first_executed_sql(state: dict) -> str | None:
    for step in state.get("step_log", []):
        if step.get("step") in ("execute", "error"):
            return step.get("sql")
    return None


def _llm_stats(state: dict) -> dict:
    """Per-question LLM cost from the timing each LLM node writes to step_log."""
    calls = [s for s in state.get("step_log", []) if "llm_s" in s]
    tokens = lambda key: sum(s.get(key) or 0 for s in calls) if any(s.get(key) for s in calls) else None
    return {
        "ttft_s": calls[0]["ttft_s"] if calls else None,   # first token of the first LLM call
        "llm_calls": len(calls),
        "llm_s": round(sum(s["llm_s"] for s in calls), 3),
        "decode_s": round(sum(s["llm_s"] - s["ttft_s"] for s in calls), 3),  # generating, after the first token
        "prompt_tokens": tokens("prompt_tokens"),
        "output_tokens": tokens("output_tokens"),
    }


def evaluate_item(item: dict, schema: str, use_judge: bool) -> dict:
    golden = execute_sql(item["sql"])
    if golden["error"]:
        raise SystemExit(f"Golden SQL for {item['question']!r} fails: {golden['error']}")
    ordered = item.get("ordered", False)
    sg_dialect = _SQLGLOT_DIALECT.get(dialect(), "sqlite")

    start = time.perf_counter()
    try:
        state = reflection_graph.invoke(initial_state(item["question"], schema, settings.MAX_ATTEMPTS))
        agent_error = None
    except Exception as e:
        state, agent_error = {}, f"{type(e).__name__}: {e}"
    latency = time.perf_counter() - start

    success = bool(state.get("success"))
    pred_sql = state.get("sql") or ""
    scores = result_scores(golden["rows"], state.get("result_rows", []) if success else [], ordered)
    if not success:
        scores = {k: 0.0 for k in scores}

    # Reflection: was the very first executed query already right?
    first_sql = _first_executed_sql(state)
    first = execute_sql(first_sql) if first_sql else {"error": "none", "rows": []}
    first_correct = not first["error"] and result_scores(golden["rows"], first["rows"], ordered)["execution_accuracy"] == 1.0

    row = {
        "question": item["question"],
        "difficulty": item.get("difficulty", "unspecified"),
        "tags": item.get("tags", []),
        **scores,
        "valid_sql": 1.0 if success else 0.0,
        "exact_match": exact_match(pred_sql, item["sql"], sg_dialect) if pred_sql else 0.0,
        **component_match(pred_sql, item["sql"], sg_dialect),
        "first_attempt_correct": 1.0 if first_correct else 0.0,
        "verified": 1.0 if state.get("verified") else 0.0,
        "attempts": state.get("attempt", 0),
        "latency_s": round(latency, 2),
        **_llm_stats(state),
        "sql": pred_sql,
        "first_sql": first_sql,
        "golden_sql": item["sql"],
        "error": agent_error or state.get("error"),
        # Every step, so a run can show which attempt fixed (or broke) an answer
        "steps": [
            {k: s[k] for k in ("step", "attempt", "sql", "reasoning", "error", "ttft_s", "llm_s") if k in s}
            for s in state.get("step_log", [])
        ],
    }
    if use_judge:
        from evals.judge import sql_equivalence
        row.update(sql_equivalence(item["question"], pred_sql, item["sql"], schema, dialect()))
    return row


def _avg(rows, key):
    vals = [r[key] for r in rows if r.get(key) is not None]
    return round(mean(vals), 4) if vals else None


def _pct(values: list, p: float):
    values = sorted(v for v in values if v is not None)
    return values[min(len(values) - 1, int(p * len(values)))] if values else None


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    correct = [r for r in rows if r["execution_accuracy"] == 1.0]
    verified = [r for r in rows if r["verified"] == 1.0]
    latencies = [r["latency_s"] for r in rows]
    ttfts = [r.get("ttft_s") for r in rows]
    llm_time = sum(r.get("llm_s") or 0 for r in rows)
    out_tokens = sum(r.get("output_tokens") or 0 for r in rows)
    decode_time = sum(r.get("decode_s") or 0 for r in rows)
    first_acc = _avg(rows, "first_attempt_correct") or 0.0
    final_acc = _avg(rows, "execution_accuracy") or 0.0

    summary = {
        "questions": n,
        # answer quality
        "execution_accuracy": final_acc,
        "result_precision": _avg(rows, "result_precision"),
        "result_recall": _avg(rows, "result_recall"),
        "result_f1": _avg(rows, "result_f1"),
        "valid_sql": _avg(rows, "valid_sql"),
        "exact_match": _avg(rows, "exact_match"),
        "component_match": _avg(rows, "component_match"),
        "sql_equivalence": _avg(rows, "sql_equivalence") if any("sql_equivalence" in r for r in rows) else None,
        # reflection
        "first_attempt_accuracy": first_acc,
        "reflection_gain": round(final_acc - first_acc, 4),
        "fixed_by_reflection": sum(1 for r in rows if r["first_attempt_correct"] == 0 and r["execution_accuracy"] == 1),
        "broken_by_reflection": sum(1 for r in rows if r["first_attempt_correct"] == 1 and r["execution_accuracy"] == 0),
        # reviewer trust
        "verified_rate": round(len(verified) / n, 4) if n else None,
        "verified_precision": round(sum(r["execution_accuracy"] for r in verified) / len(verified), 4) if verified else None,
        "verified_recall": round(sum(r["verified"] for r in correct) / len(correct), 4) if correct else None,
        "false_verified": sum(1 for r in verified if r["execution_accuracy"] == 0),
        # cost
        "avg_attempts": _avg(rows, "attempts"),
        "avg_latency_s": _avg(rows, "latency_s"),
        "p50_latency_s": _pct(latencies, 0.5),
        "p95_latency_s": _pct(latencies, 0.95),
        # speed
        "avg_ttft_s": _avg(rows, "ttft_s"),
        "p50_ttft_s": _pct(ttfts, 0.5),
        "p95_ttft_s": _pct(ttfts, 0.95),
        "avg_llm_calls": _avg(rows, "llm_calls"),
        "llm_time_share": round(llm_time / sum(latencies), 4) if sum(latencies) else None,
        "avg_prompt_tokens": _avg(rows, "prompt_tokens"),
        "avg_output_tokens": _avg(rows, "output_tokens"),
        "output_tokens_per_s": round(out_tokens / decode_time, 1) if out_tokens and decode_time else None,
    }
    def breakdown(subset):
        return {
            "questions": len(subset),
            "execution_accuracy": _avg(subset, "execution_accuracy"),
            "result_f1": _avg(subset, "result_f1"),
            "component_match": _avg(subset, "component_match"),
        }

    levels = {r["difficulty"] for r in rows}
    ordered_levels = [l for l in _DIFFICULTY_ORDER if l in levels] + sorted(levels - set(_DIFFICULTY_ORDER))
    summary["by_difficulty"] = {l: breakdown([r for r in rows if r["difficulty"] == l]) for l in ordered_levels}
    tags = sorted({t for r in rows for t in r.get("tags", [])})
    summary["by_tag"] = {t: breakdown([r for r in rows if t in r.get("tags", [])]) for t in tags}
    return summary


_DIFFICULTY_ORDER = ["easy", "medium", "hard", "extra"]


# ── Reporting ─────────────────────────────────────────────────────────────────

_SECTIONS = [
    ("Answer quality", ["execution_accuracy", "result_precision", "result_recall", "result_f1",
                        "valid_sql", "exact_match", "component_match", "sql_equivalence"]),
    ("Reflection", ["first_attempt_accuracy", "reflection_gain", "fixed_by_reflection", "broken_by_reflection"]),
    ("Reviewer trust", ["verified_rate", "verified_precision", "verified_recall", "false_verified"]),
    ("Cost", ["avg_attempts", "avg_llm_calls", "avg_prompt_tokens", "avg_output_tokens"]),
    ("Speed", ["avg_ttft_s", "p50_ttft_s", "p95_ttft_s", "avg_latency_s", "p50_latency_s",
               "p95_latency_s", "llm_time_share", "output_tokens_per_s", "cold_start_s"]),
]


def _fmt(v):
    if v is None:
        return "n/a"
    return f"{v:.3f}" if isinstance(v, float) else str(v)


def _git_version() -> str | None:
    """Short commit hash, with '-dirty' when there are uncommitted changes."""
    try:
        git = lambda *a: subprocess.run(["git", *a], capture_output=True, text=True, timeout=5).stdout.strip()
        commit = git("rev-parse", "--short", "HEAD")
        return (commit + ("-dirty" if git("status", "--porcelain") else "")) or None
    except Exception:
        return None


def print_report(summary: dict, meta: dict, previous: dict | None):
    print(f"\n{meta.get('label') or 'run'} | {meta['provider']} | {meta['model']} | {meta['db_backend']} | "
          f"review: {'on' if meta.get('reflect_on_success', True) else 'off'} | {summary['questions']} questions"
          + (f" | judge: {meta['judge']}" if meta.get("judge") else ""))
    for title, keys in _SECTIONS:
        print(f"\n  {title}")
        for k in keys:
            line = f"    {k:<24} {_fmt(summary.get(k)):>8}"
            if previous and isinstance(summary.get(k), (int, float)) and isinstance(previous.get(k), (int, float)):
                delta = summary[k] - previous[k]
                if abs(delta) > 1e-9:
                    line += f"   ({'+' if delta > 0 else ''}{delta:.3f} vs previous)"
            print(line)
    print("\n  By difficulty")
    for level, s in summary["by_difficulty"].items():
        print(f"    {level:<10} n={s['questions']:<3} EX={_fmt(s['execution_accuracy'])}  "
              f"F1={_fmt(s['result_f1'])}  components={_fmt(s['component_match'])}")
    if summary.get("by_tag"):
        print("\n  By tag (weakest first)")
        for tag, s in sorted(summary["by_tag"].items(), key=lambda kv: (kv[1]["execution_accuracy"] or 0, kv[0])):
            print(f"    {tag:<24} n={s['questions']:<3} EX={_fmt(s['execution_accuracy'])}  F1={_fmt(s['result_f1'])}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--golden", type=Path, default=DEFAULT_GOLDEN)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--judge", action="store_true", help="also run the LLM SQL-equivalence judge")
    parser.add_argument("--out", type=Path, help="write summary + per-question results as JSON")
    parser.add_argument("--compare", type=Path, help="previous --out file to show deltas against")
    parser.add_argument("--min-accuracy", type=float, help="exit 1 if execution accuracy is below this")
    parser.add_argument("--label", help="short name for this run, saved in the --out file")
    args = parser.parse_args()

    items = json.loads(args.golden.read_text(encoding="utf-8"))[: args.limit]
    init_db()
    schema = get_schema_info()

    # Warm up like the API does at startup, so a cold start is reported on its
    # own instead of inflating the first question's TTFT and latency.
    cold_start = warm_up_llm()
    if cold_start is None:
        raise SystemExit("LLM warm-up failed (see the warning above); check LLM_PROVIDER and its settings.")
    cold_start = round(cold_start, 2)
    print(f"Warm-up call: {cold_start:.1f}s", flush=True)

    rows = []
    for n, item in enumerate(items, 1):
        r = evaluate_item(item, schema, args.judge)
        rows.append(r)
        mark = "PASS" if r["execution_accuracy"] == 1.0 else "FAIL"
        flag = "verified" if r["verified"] else "unverified"
        extra = f"  judge={_fmt(r.get('sql_equivalence'))}" if args.judge else ""
        print(f"[{n:>2}/{len(items)}] {mark}  {flag:<10} F1={r['result_f1']:.2f}  "
              f"ttft={_fmt(r['ttft_s'])}s  {r['latency_s']:6.1f}s{extra}  {item['question']}", flush=True)

    summary = summarize(rows)
    summary["cold_start_s"] = cold_start
    meta = {
        "label": args.label,
        "date": datetime.now().isoformat(timespec="seconds"),
        "git": _git_version(),
        "provider": settings.LLM_PROVIDER,
        "model": settings.llm_model_name,
        "db_backend": settings.DB_BACKEND,
        "reflect_on_success": settings.REFLECT_ON_SUCCESS,
        "max_attempts": settings.MAX_ATTEMPTS,
        "golden": args.golden.name,
    }
    if args.judge:
        from evals.judge import judge_model
        meta["judge"] = f"{judge_model()[0]} / {judge_model()[1]}"

    previous = None
    if args.compare and args.compare.exists():
        previous = json.loads(args.compare.read_text(encoding="utf-8")).get("summary")
    print_report(summary, meta, previous)

    failures = [r for r in rows if r["execution_accuracy"] < 1.0]
    if failures:
        print("\n  Failures")
        for r in failures:
            weak = ", ".join(k for k, v in r.get("components", {}).items() if v < 1.0) or "—"
            print(f"    - {r['question']}\n        got:    {r['sql']}\n        golden: {r['golden_sql']}\n"
                  f"        weakest clauses: {weak}" + (f"\n        error: {r['error']}" if r.get("error") else ""))

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps({"meta": meta, "summary": summary, "results": rows}, indent=2), encoding="utf-8")
        print(f"\nResults written to {args.out}")

    if args.min_accuracy is not None and summary["execution_accuracy"] < args.min_accuracy:
        sys.exit(1)


if __name__ == "__main__":
    main()
