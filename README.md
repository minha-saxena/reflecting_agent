# SQL Reflection Agent

> Ask a question in plain English. Get SQL. Watch the agent think, fail, reflect, and fix itself.

---

## What is this?

Imagine you have a database full of business data — customers, orders, products — and you want answers from it. Normally you'd need to know SQL to query it. This agent removes that barrier.

You type a question like:

> *"Which customers spent the most last month?"*

The agent translates it into SQL, runs it, and returns the results. But here's the interesting part — **if the SQL fails or is logically wrong, the agent doesn't just give up**. It reads the error, reflects on what went wrong, rewrites the query, and tries again. This loop is called a **reflection loop**, and it's what makes this more than just a simple "text to SQL" tool.

---

## Demo

**Ask in plain English, or pick a suggestion:**

![Home](assets/ui_home.png)

**Get an answer with a trust signal.** *Verified* means the reviewer confirmed the query answers the question:

![Answer](assets/ui_answer.png)

**Simple label → number results get a chart automatically:**

![Chart](assets/ui_chart.png)

**Every step is visible.** Here the reviewer caught that spend must only count completed orders, and fixed the query:

![Steps](assets/ui_steps.png)

---

## How does it think?

```
You ask a question
        ↓
[Generate SQL]  ← similar verified examples + business rules
        ↓
[Execute SQL]  ←──────────────────────────────┐   read-only, time-limited
        ↓                                     │
[Reflect / Review]                            │
   ├── Correct            → [Done] ✓ verified │
   ├── Reviewer fixed SQL → run the fix ──────┘
   ├── No usable fix      → [Generate SQL] again
   └── Out of attempts    → [Done] (last executed result, unverified)
```

At each step you can see exactly what the agent is doing — what SQL it wrote, what error it got, and what it understood from that error. Nothing is hidden.

---

## Why is this interesting?

Most AI tools give you one shot. This agent mimics how a **human analyst** actually works:

1. Write a query
2. Run it
3. Read the error
4. Fix it
5. Repeat until it works

The difference is the agent can do this in seconds, and it explains its reasoning at every step.

This is a proof-of-concept for **reflection agents** — a pattern in AI where the model evaluates and corrects its own output. It's one of the building blocks of more advanced autonomous AI systems.

---

## Motivation

I built this project after reading about reflection agents and self-correcting LLM systems.

Instead of using a single-shot text-to-SQL pipeline, I wanted to explore whether an LLM could iteratively:
1. generate SQL,
2. execute it,
3. interpret failures,
4. reflect on its own mistakes,
5. and improve the query autonomously.

The goal was not just to generate SQL, but to model the iterative workflow of a human analyst debugging queries.

---

## Concepts Demonstrated

- Reflection agents / self-correcting LLM workflows
- LangGraph StateGraph orchestration
- Stateful retry and error recovery
- Tool-using AI agents
- Streaming responses with Server-Sent Events (SSE)
- Structured agent state management
- SQL safety validation
- Switchable LLM providers: local Ollama or Azure OpenAI
- Switchable databases: SQLite sandbox or PostgreSQL, both read-only
- API gateway with Kong (auth + rate limiting)
- Text-to-SQL evaluation metrics (execution accuracy, row F1, LLM judge, reflection gain)
- FastAPI + Streamlit integration
- Transparent execution tracing

---

## Example Reflection Trace

Question:
"Which customers generated the highest revenue?"

Attempt 1:
- Generated SQL using only the `customers` table
- Execution failed due to missing revenue fields

Reflection:
- Revenue must be derived from `orders` and `products`
- Need joins and aggregation

Attempt 2:
- Re-generated SQL with joins and SUM(quantity * price)
- Query executed successfully

---

## Stack

| Layer | What it does |
|---|---|
| LangGraph | Manages the generate → execute → reflect loop |
| LangChain | Connects to the LLM |
| Ollama **or** Azure OpenAI | The LLM — local and free, or hosted (switch with `LLM_PROVIDER`) |
| SQLite sandbox **or** PostgreSQL | The data — built-in demo DB, or your Postgres (switch with `DB_BACKEND`) |
| FastAPI | Backend API that runs the agent |
| Kong | API gateway: API keys and rate limits |
| Streamlit | Web UI |

---

## Sample Data

The agent comes preloaded with a small e-commerce database so you can start asking questions immediately:

- **customers** — 10 people with names, emails, cities, and join dates
- **products** — 12 items across Electronics, Furniture, and Stationery categories
- **orders** — 29 orders with quantities, dates, and statuses (completed / pending / cancelled)

Edge cases are intentionally included — customers with no orders, products never ordered, cancelled order patterns, and null dates — to make the agent work harder.

---

## Things you can ask

```
Calculate total revenue for each product category.
Rank customers by number of orders and total spend.
For each order, show the customer's previous order date.
Which customers have never placed an order?
Get orders where quantity is greater than the average for that product.
Average order value by category.
Assign dense rank to products based on total revenue.
```

---

## Project Structure

```
sql_reflection_agent/
├── app/
│   ├── agent/
│   │   ├── graph.py            # LangGraph graph — the reflection loop
│   │   ├── nodes.py            # generate_sql, execute_sql, reflect, done nodes
│   │   ├── state.py            # AgentState
│   │   ├── tools.py            # SQL pre-flight check + execution
│   │   ├── examples.py         # few-shot retrieval of verified examples
│   │   └── examples/demo.json  # verified {question, sql} pairs for the demo DB
│   ├── api/routes.py           # /query, /query/stream, /schema, /info, /health, /ready
│   ├── core/config.py          # settings from .env
│   ├── db/
│   │   ├── database.py         # picks the backend from DB_BACKEND
│   │   ├── sqlite_backend.py   # sandbox: authorizer + query_only + timeout
│   │   ├── postgres_backend.py # read-only transactions, pool, introspection
│   │   └── seed.py             # demo data + schema notes
│   ├── llm.py                  # picks the LLM from LLM_PROVIDER
│   └── main.py
├── streamlit_app/              # UI (streamlit_app.py) + API client
├── evals/                      # golden set, metrics, LLM judge, runner
├── kong/                       # gateway config template + start script
├── db/postgres/                # demo Postgres schema/data + read-only role
├── tests/
├── .streamlit/config.toml      # UI theme
├── Dockerfile / docker-compose.yml
└── run.py                      # local launcher (no Kong)
```

---

## Quickstart (local, no Docker)

### 1. Prerequisites

- Python 3.11+
- **Either** [Ollama](https://ollama.com) with a model pulled (`ollama pull qwen2.5-coder`), **or** an Azure OpenAI deployment

### 2. Install

```bash
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

### 3. Choose your LLM and database in `.env`

```env
# Local Ollama (default)
LLM_PROVIDER=ollama
OLLAMA_MODEL=qwen2.5-coder

# …or Azure OpenAI
LLM_PROVIDER=azure_openai
AZURE_OPENAI_ENDPOINT=https://<resource>.openai.azure.com
AZURE_OPENAI_API_KEY=...
AZURE_OPENAI_DEPLOYMENT=gpt-4o

# Built-in demo data (default)
DB_BACKEND=sandbox

# …or PostgreSQL (use a SELECT-only role)
DB_BACKEND=postgres
POSTGRES_URL=postgresql://sql_agent_ro:<password>@localhost:5432/shop
```

The app refuses to start if the chosen provider or backend is missing required settings, and names what's missing.

### 4. Run

```bash
python run.py          # API on :8000, UI on :8501
python run.py --dev    # with API hot reload
```

---

## Run with Docker + Kong

```
Browser → Streamlit UI (:8501) ─┐
API clients ────────────────────┴→ Kong (:8000) → FastAPI (internal only) → DB / LLM
                                    │ API keys (X-API-Key)
                                    │ rate limits per consumer
```

```bash
cp .env.example .env
# set KONG_UI_API_KEY and KONG_CLIENT_API_KEY, e.g.
python -c "import secrets; print(secrets.token_hex(24))"

docker compose up --build                     # Ollama on your host / Azure OpenAI
docker compose --profile ollama up --build    # + Ollama container
docker compose --profile postgres up --build  # + demo Postgres
```

- **Ollama on your host:** start it with `OLLAMA_HOST=0.0.0.0 ollama serve`, or the containers can't reach it. `/api/ready` reports this.
- **Demo Postgres:** set `POSTGRES_ADMIN_PASSWORD` and `SQL_AGENT_RO_PASSWORD`, then `DB_BACKEND=postgres` and `POSTGRES_URL=postgresql://sql_agent_ro:<SQL_AGENT_RO_PASSWORD>@postgres:5432/shop`. It is seeded with the same demo data plus `COMMENT ON` notes, which the agent reads as business rules.

### What Kong enforces ([kong/kong.yml.tmpl](kong/kong.yml.tmpl))

| Route | Auth | Default limit |
|---|---|---|
| `/api/health`, `/api/ready` | public | 120/min per IP |
| `/api/query`, `/api/query/stream` | `X-API-Key` | 10/min and 200/hour per consumer (UI key: 60/min) |
| `/api/schema`, `/api/info` | `X-API-Key` | 120/min per consumer |

- Each API consumer (the UI, each client or team) gets its own key and its own budget. To add one, copy the `api-client` entry under `consumers:`.
- Over the limit, Kong returns `429` with `Retry-After`, and the UI shows a friendly message.
- The FastAPI container isn't published, so nothing can bypass Kong.
- Limits are set in `.env` (`RATE_LIMIT_*`).
- Limits are enforced per Kong node (`policy: local`). If you run several Kong replicas, switch to `policy: redis`.

---

## Tests

```bash
pip install -r requirements-dev.txt
pytest                                   # fakes the LLM; no services needed

# Postgres backend tests (skipped unless a database is given)
docker compose --profile postgres up -d postgres
TEST_POSTGRES_URL=postgresql://postgres:<admin-password>@localhost:5432/shop pytest tests/test_postgres.py
```

---

## Evaluation — measuring semantic correctness

`python -m evals.run_eval` runs a golden set of 52 questions ([evals/golden_demo.json](evals/golden_demo.json), easy to extra-hard, each built around a common SQL mistake) through the **real** agent and scores the answers. These metrics are the text-to-SQL counterpart of what RAGAS measures for RAG. **[evals/README.md](evals/README.md)** explains how each metric is computed and compares the saved runs (7b vs 3b model, review on vs off).

```bash
python -m evals.run_eval                                             # all metrics except the judge
python -m evals.run_eval --judge                                     # + LLM SQL-equivalence judge
python -m evals.run_eval --label x --out evals/runs/new.json --compare evals/runs/old.json  # save + show deltas
python -m evals.run_eval --min-accuracy 0.85                         # exit 1 below threshold
```

| Group | Metric | What it tells you |
|---|---|---|
| Answer quality | `execution_accuracy` | Returned exactly the right rows (the headline number) |
| | `result_precision` / `result_recall` / `result_f1` | Partial credit: how much of the answer was right or missing (like RAGAS *DataCompyScore*) |
| | `valid_sql` | The final SQL ran without error |
| | `exact_match` | SQL text identical to the golden SQL after normalizing formatting (strict) |
| | `component_match` | Clause-by-clause similarity (tables, filters, grouping, ordering, limit, aggregates) — shows *which part* is wrong |
| | `sql_equivalence` | An LLM judge decides whether the two queries mean the same thing for any data (like RAGAS *LLMSQLEquivalence*). Use `EVAL_JUDGE_PROVIDER` / `EVAL_JUDGE_MODEL` to judge with a different model than the agent |
| Reflection | `first_attempt_accuracy`, `reflection_gain`, `fixed_by_reflection`, `broken_by_reflection` | Whether the reflection loop is earning its extra LLM calls |
| Reviewer trust | `verified_precision`, `verified_recall`, `false_verified` | How far to trust the *Verified* label. `false_verified` (wrong but marked verified) is the costly case |
| Cost | `avg_attempts`, `avg_llm_calls`, `avg_prompt_tokens`, `avg_output_tokens` | What quality costs |
| Speed | `ttft_s`, `avg/p50/p95_latency_s`, `output_tokens_per_s`, `cold_start_s` | Time to first token, time per question, generation speed, model load |

Results are also broken down by difficulty and by tag (window functions, date logic, NULL handling, business rules, ...), weakest first. To evaluate your own database, write a golden file of `{"question", "sql", "ordered"?, "difficulty"?, "tags"?}` entries and pass `--golden`.

### Improving semantic correctness

"The SQL ran, but it answered the wrong question" is the main failure mode. Measured with the eval above, the biggest improvements come from:

1. **Business definitions in the schema.** Does "revenue" include cancelled orders? Put the rule where the model reads it: `COMMENT ON` in Postgres, or the notes in [app/db/seed.py](app/db/seed.py).
2. **Verified examples.** Question→SQL pairs from `EXAMPLES_PATH` are added to the prompt: all of them while the file is small (up to `FEW_SHOT_STATIC_MAX`, so they stay in the cached prompt), otherwise the most similar ones per question. Grow this file from real questions you've checked.
3. **An independent reviewer.** Check `verified_precision`. If the reviewer passes wrong answers, use a stronger model.
4. **The eval set as a regression gate.** Run it before changing prompts or models, and compare with `--compare`.

Next steps not built yet: a thumbs-up/down in the UI that feeds approved answers into the examples file; asking a clarifying question when a request is ambiguous; generating several candidate queries and taking a majority vote on their results (self-consistency).

---

## API Endpoints

Through Kong, all endpoints except `/health` and `/ready` require `X-API-Key`. Running without Kong, set `API_KEY` for the same protection.

| Endpoint | Purpose |
|---|---|
| `GET /api/health` | Liveness — the process is up |
| `GET /api/ready` | Readiness — `503` unless the database and the configured LLM are reachable |
| `GET /api/info` | Active LLM provider/model and database backend (no secrets) |
| `GET /api/schema` | Tables and columns |
| `POST /api/query` | Run the agent, return the full result |
| `POST /api/query/stream` | Run the agent, stream each step as Server-Sent Events |

Request:
```json
{ "question": "Top 5 customers by total spend", "max_attempts": 3 }
```
`max_attempts` is optional (defaults to `MAX_ATTEMPTS`) and capped at `MAX_ATTEMPTS_LIMIT`.

Response:
```json
{
  "request_id": "ce12fab6e5d6",
  "success": true,
  "verified": true,
  "sql": "SELECT ...",
  "columns": ["name", "total"],
  "rows": [["Alice Johnson", 4359.94]],
  "truncated": false,
  "attempts": 1,
  "error": null,
  "warnings": [],
  "step_log": [...]
}
```

- `success` — the final SQL executed without error. `verified` — the reviewer also confirmed it answers the question.
- Errors: `401` bad key, `422` invalid input, `429` rate limited (Kong), `503` LLM or database unavailable, `504` agent timeout.
- Stream events: `{"type": "step", ...}` per step, then `{"type": "result", ...}`, then `{"type": "done"}`.

---

## Safety

Read-only access is enforced by the database engine, not by keyword matching:

| | SQLite sandbox | PostgreSQL |
|---|---|---|
| Writes / DDL | Authorizer allows only reads; `PRAGMA query_only` | `READ ONLY` transaction, always rolled back; `default_transaction_read_only`; recommended SELECT-only role |
| Multiple statements | Rejected by the driver | Rejected: sent via the extended protocol (`prepare=True`) |
| Runaway queries | Progress-handler timeout (`SQL_TIMEOUT`) | `SET LOCAL statement_timeout` |
| Result size | `MAX_RESULT_ROWS` cap | `MAX_RESULT_ROWS` cap |

Also:
- Per-call LLM timeout with retries, plus an overall agent timeout.
- Kong API keys and rate limits.
- Restricted CORS.
- Error responses that don't leak internals.

## Limitations

- Latency: each question takes several LLM calls. On a local CPU model, expect about a minute.
- Accuracy depends on the model and on how well the schema notes and examples capture your business rules — measure it with the eval.
- Large schemas may exceed the prompt's context limit. Schema pruning (sending only the relevant tables) isn't built yet.
- Kong limits the UI as a single consumer: everyone using the UI shares its budget.
