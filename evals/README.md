# Evaluating the SQL agent

How we measure whether the agent's answers are right (accuracy, precision,
recall), whether its "verified" badge can be trusted, and how fast it is.

```bash
python -m evals.run_eval                                   # all 52 golden questions
python -m evals.run_eval --limit 16                        # the original 16 only
python -m evals.run_eval --label my-change --out evals/runs/new.json --compare evals/runs/<older>.json
OLLAMA_MODEL=qwen2.5-coder:3b python -m evals.run_eval     # try another model (no .env edit)
REFLECT_ON_SUCCESS=false python -m evals.run_eval          # try without the review step
```

Each run calls the real LLM and the configured database, prints a report, and
with `--out` saves every question's SQL, result scores and timings as JSON.

## 1. The golden set

[golden_demo.json](golden_demo.json) has 52 questions about the demo shop
database. Each one has a **reference SQL** whose result is the expected answer:

```json
{
  "question": "Which customers are tied for the most orders placed?",
  "sql": "WITH counts AS (...) SELECT c.name FROM counts ... WHERE counts.n = (SELECT MAX(n) FROM counts)",
  "difficulty": "hard",
  "tags": ["ties", "subquery", "business-rule"],
  "mistakes": ["SELECT c.name ... ORDER BY COUNT(*) DESC LIMIT 1"]
}
```

- **difficulty**: easy (10), medium (19), hard (17), extra (6).
- **tags**: what the question exercises (business-rule, window, date, null-handling,
  left-join, set-ops, ties, ...). The report breaks accuracy down by tag, weakest first.
- **ordered**: `true` only when the question asks for an order ("highest first");
  otherwise row order doesn't matter.
- **mistakes**: plausible wrong queries for this question. `tests/test_golden.py`
  checks that each one scores 0, which proves the question can tell right from wrong.

The demo data is small but full of traps on purpose: cancelled and pending
orders, NULL order dates, same-day duplicate orders, customers with no orders,
products never sold, and ties. Questions 1–16 are the original set, unchanged;
17–52 were added to cover the traps. The business rules the agent must apply
are in the schema notes (`app/db/seed.py`): revenue counts **completed** orders
only, "placed an order" counts **any** status.

Rules followed when writing questions:

- Every reference SQL was run on the demo DB, and every common mistake was
  checked to give a different answer (a question nothing can fail is useless).
- Ambiguous wording is pinned down in the question: "Show the month as
  YYYY-MM", "a percentage from 0 to 100", "include customers with no orders as 0".
- No golden question copies a few-shot example. The examples are in the
  agent's prompt, so a copied question would measure memory, not skill (tested).
- The SQL avoids SQLite-only functions, so the set also runs on the Postgres
  demo. This is checked by `tests/test_postgres.py` when a Postgres is available;
  it was only verified on SQLite here.

## 2. Answer quality: accuracy, precision, recall

The ground truth is the **result**, not the SQL text, because many different
queries are correct. For each question the eval runs the agent's final SQL and
the reference SQL on the same database, then compares the two results.

### Execution accuracy (the headline number)

A question counts as correct when the agent's result has **exactly the expected
rows**: same rows, each as often as expected, in the same order only if the
question asked for one. This is "EX" from the Spider and BIRD text-to-SQL benchmarks.

```
execution_accuracy = questions answered exactly right / all questions
```

The comparison is lenient about presentation and strict about content:

| Not penalised | Penalised |
|---|---|
| column order, extra columns (e.g. also returning the total) | a missing or extra row |
| column names and aliases | a wrong value, or values paired with the wrong rows |
| number formatting (compared at 2 decimals), surrounding spaces | wrong order, when the question asks for an order |

### Row-level precision, recall and F1 (partial credit)

Accuracy is all-or-nothing. Precision and recall show *how* a wrong answer is
wrong. Both treat each result as a multiset of rows:

```
precision = |returned ∩ expected| / |returned|   of the rows returned, how many are right?
recall    = |returned ∩ expected| / |expected|   of the rows expected, how many were returned?
F1        = 2 · precision · recall / (precision + recall)
```

Each is computed per question and averaged over the set.

- **Low precision** means the agent returned rows it shouldn't have: a missing
  filter (for example, counting cancelled orders), duplicates, or a wrong join.
- **Low recall** means it missed rows: a filter that's too strict, `LIMIT 1`
  when there's a tie, or a `WHERE` that turns a `LEFT JOIN` into an inner join.

Two examples from the golden set:

| Question | Agent's mistake | Expected → returned | P | R | EX |
|---|---|---|---|---|---|
| Customers tied for the most orders | `ORDER BY COUNT(*) DESC LIMIT 1` | {Alice, Bob} → {Alice} | 1.0 | 0.5 | 0 |
| Revenue for every city, 0 if none | `WHERE o.status = 'completed'` after the LEFT JOIN | 8 cities → 6 (Miami, Seattle dropped) | 1.0 | 0.75 | 0 |

### Other answer-quality numbers

- **valid_sql**: share of questions whose final SQL ran without an error.
- **exact_match**: SQL text identical to the reference after formatting is
  normalised. Very strict; a low value is normal (6% in the baseline, with 100% accuracy).
- **component_match**: clause-by-clause overlap with the reference (tables,
  filter columns and values, GROUP BY, ORDER BY, aggregates, LIMIT). For a
  wrong answer, it shows *which clause* is wrong.
- **sql_equivalence** (`--judge`): an LLM decides whether the two queries are
  equivalent for *any* data. This catches queries that are only right by
  coincidence on this small database. Use a different, stronger judge model
  (`EVAL_JUDGE_PROVIDER`, `EVAL_JUDGE_MODEL`); a model judging its own SQL
  tends to agree with itself.

## 3. The review step: does reflection help, and can "verified" be trusted?

- **first_attempt_accuracy**: accuracy of the first query the agent ran, before any review.
- **reflection_gain** = final accuracy − first-attempt accuracy. **fixed_by_reflection**
  and **broken_by_reflection** count the questions the review fixed and the ones it made worse.

The reviewer acts as a classifier. Saying "verified" is a prediction that the
answer is correct, so it has its own precision and recall:

```
verified_precision = correct and verified / verified   when it says "verified", how often is it right?
verified_recall    = correct and verified / correct    of the right answers, how many did it verify?
false_verified     = wrong answers marked verified     the costly error: a wrong answer with a green badge
```

These only mean something when the review runs. With `REFLECT_ON_SUCCESS=false`,
nothing is verified, so verified_rate is 0.

## 4. Speed and cost

| Metric | Meaning |
|---|---|
| `ttft_s` | Time to first token of the first LLM call: how long before anything starts streaming |
| `latency_s` (avg, p50, p95) | Whole agent run per question (generate, execute, review, retries) |
| `llm_time_share` | Fraction of latency spent waiting on the LLM (≈1.0 here: SQL execution is negligible) |
| `avg_llm_calls`, `avg_prompt_tokens`, `avg_output_tokens` | Work per question. Prompt tokens include cached ones |
| `output_tokens_per_s` | Generation speed after the first token |
| `cold_start_s` | The warm-up call before the first question: model load plus caching the system prompt |

## 5. Reading the numbers

- **Sample size.** With 52 questions, one question is about 2 points of accuracy.
  At 90% accuracy the 95% confidence interval is roughly ±8 points, so treat
  differences of a question or two between runs as noise.
- **Run-to-run variation.** Temperature 0 makes the model nearly, but not
  fully, deterministic. Rerun before trusting a small change.
- **Coincidental matches.** A query can return the right rows on small data
  for the wrong reason. The `mistakes` checks and the `--judge` option guard
  against this. For a production database, also run the golden set on a
  second copy with different data.
- **Your own database.** Collect real user questions, write and verify the SQL,
  save them in this format, and run
  `python -m evals.run_eval --golden your_golden.json` with `DB_BACKEND` set to
  your database.

## 6. Results

All runs: Ollama on a CPU-only Windows laptop, demo SQLite database,
`MAX_ATTEMPTS=3`, temperature 0. Each JSON in [runs/](runs/) has the full
per-question detail.

### Final runs: 52 questions

**Answer quality**

| Run | Model | Review | Correct | Accuracy (95% CI) | Row precision | Row recall | Row F1 | Easy | Medium | Hard | Extra |
|---|---|---|---|---|---|---|---|---|---|---|---|
| [6-final_7b](runs/2026-10-02_6-final_7b.json) | 7b | on | 43/52 | 83% (70–91%) | 93% | 95% | 93% | 100% | 95% | 76% | 33% |
| [7-final-review-off_7b](runs/2026-10-02_7-final-review-off_7b.json) | 7b | off | 41/52 | 79% (66–88%) | 92% | 94% | 92% | 100% | 95% | 65% | 33% |
| [8-final_3b](runs/2026-10-02_8-final_3b.json) | 3b | on | 36/52 | 69% (56–80%) | 84% | 83% | 82% | 100% | 95% | 41% | 17% |
| [9-final-review-off_3b](runs/2026-10-02_9-final-review-off_3b.json) | 3b | off | 37/52 | 71% (58–82%) | 85% | 84% | 83% | 100% | 89% | 53% | 17% |

**The review step** (only meaningful with review on)

| Run | First-try accuracy | Fixed / broken by review | Verified | Verified precision | Verified recall | False verified |
|---|---|---|---|---|---|---|
| 7b, review on | 79% | 2 / 0 | 47 of 52 | 87% | 95% | 6 |
| 3b, review on | 69% | 0 / 0 | 52 of 52 | 69% | 100% | 16 |

**Speed and cost**

| Run | LLM calls / question | TTFT avg | Latency avg | Latency p50 | Latency p95 | Cold start | Whole run |
|---|---|---|---|---|---|---|---|
| 7b, review on | 2.4 | 3.4 s | 55.2 s | 37.9 s | 242.9 s | 186 s | 48 min |
| 7b, review off | 1.0 | 2.4 s | 18.3 s | 15.3 s | 46.0 s | 5 s | 16 min |
| 3b, review on | 2.0 | 1.7 s | 19.6 s | 18.1 s | 38.4 s | 69 s | 17 min |
| 3b, review off | 1.1 | 1.4 s | 11.8 s | 8.5 s | 21.8 s | 6 s | 10 min |

### Earlier runs: the original 16 questions

| Run | Model | Review | Correct | TTFT avg | Latency avg | Latency p95 | What changed |
|---|---|---|---|---|---|---|---|
| [1-baseline_7b](runs/2026-10-01_1-baseline_7b.json) | 7b | on | 16/16 | 18.1 s | 78.5 s | 110.0 s | original prompts (separate generate/review prompts, retrieved examples) |
| [2-schema-prefix_7b](runs/2026-10-01_2-schema-prefix_7b.json) | 7b | on | 15/16 | 23.0 s | 67.1 s | 85.4 s | first caching attempt, superseded: only the schema shared |
| [3-shared-prompt_7b](runs/2026-10-01_3-shared-prompt_7b.json) | 7b | on | 16/16 | 2.6 s | 26.5 s | 40.3 s | current design: one cached system prompt, short approvals |
| [4-shared-prompt_3b](runs/2026-10-02_4-shared-prompt_3b.json) | 3b | on | 15/16 | 1.4 s | 14.9 s | 23.0 s | current design, smaller model |
| [5-review-off_3b](runs/2026-10-02_5-review-off_3b.json) | 3b | off | 15/16 | 1.3 s | 10.3 s | 18.3 s | current design, smaller model, review off |

### What the results say

1. **The original 16 questions were too easy to tell setups apart.** The
   current 7b setup scores 16/16 on them and 43/52 on the full set. Every
   setup gets all 10 easy questions right; the differences are all in the
   hard and extra-hard ones.
2. **The 7b model is clearly better than 3b on hard SQL**: 76% vs 41% on hard
   questions and 33% vs 17% on extra-hard ones (review on). On the same
   questions, 7b is right on 9 that 3b gets wrong, and the reverse happens
   twice (sign test p ≈ 0.07: strong evidence, not proof, with 52 questions).
3. **The review step helps a little, at a big latency cost.** With 7b it fixed
   2 answers and broke none: a `LIMIT 1` that dropped a tied customer, and a
   correlated subquery that compared against the wrong table. That is +4
   points (79% → 83%), too few questions to be statistically sure. It triples
   the average time per question (18 s → 55 s), and the slowest 5% go from
   46 s to about 4 minutes.
4. **The third attempt never helped.** Seven questions needed retries and took
   44% of the run's time. Both fixes came on the second attempt. Of the five
   questions that used all three attempts, three were still wrong at the end,
   and two were right on the first try but never approved by the reviewer.
   `MAX_ATTEMPTS=2` would likely cut the worst latency with no accuracy loss.
   Runs now save every step, so one run with it set can confirm this.
5. **"Verified" from the 7b reviewer is right 87% of the time.** It approved
   6 wrong answers: a "running total" that wasn't cumulative, a percentage
   change where the change in revenue was asked, a comparison that silently
   dropped customers with no Electronics purchases (`NULL > x`), a `WHERE`
   that undid a LEFT JOIN, and two answers that included customers who never
   ordered. It correctly rejected 3 wrong answers but couldn't fix them.
6. **The 3b reviewer is a rubber stamp.** It verified all 52 answers,
   including the 16 wrong ones, and fixed nothing. With 3b, turn the review
   off: same accuracy, 40% faster.
7. **Where 7b still fails:** conditional aggregation with NULLs (0 of 3),
   running totals and month-over-month changes (window functions), date logic
   (filtering before `MIN()`, "in both months"), duplicate rows (missing
   `DISTINCT`), and a LEFT JOIN undone by `WHERE`. Business rules
   (completed vs any status) are mostly right: 19 of 23.

### Recommendation for this machine

- **Model:** keep `qwen2.5-coder` (7b). The 3b is 1.5–3× faster but gets 7
  more of the 52 questions wrong, all of them hard or extra-hard.
- **Review:** keep it on where a wrong answer is costly and the Verified
  badge matters (83% correct, ~55 s per question on this CPU). For
  interactive use on this laptop, `REFLECT_ON_SUCCESS=false` gives 79% at
  ~18 s per question.
- **Next experiment:** `MAX_ATTEMPTS=2` with the review on.
- **To raise accuracy:** use a stronger model for the reviewer (it misses NULL
  and cumulative-sum bugs it is told to look for), and add verified examples
  for the failing patterns. Write those examples from real user questions,
  not as copies of golden questions, which would only inflate the score.

### Notes on these numbers

- CPU-only laptop. With a GPU or Azure OpenAI, every latency drops by an
  order of magnitude, and the review's time cost matters much less.
- The first ~10 questions of the 7b review-on run overlapped with unit tests
  running on the same machine, so their latencies are slightly inflated.
- After these runs, the month-over-month question was reworded to "the change
  in revenue from the previous month (this month minus the previous month)".
  The 7b answer had returned a percentage change, which the old wording
  arguably allowed.
- Even at temperature 0 the model isn't fully deterministic: the two 3b runs
  differ by one question, and their first attempts differed on 3 questions.
