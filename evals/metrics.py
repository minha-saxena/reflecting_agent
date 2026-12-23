"""
Text-to-SQL evaluation metrics (reference-based: each needs a golden SQL).

Execution-based (does it return the right data?)
  execution_accuracy   1 if the predicted result has exactly the golden rows (Spider/BIRD "EX")
  result_precision     share of predicted rows that are in the golden result   ┐ RAGAS DataCompyScore
  result_recall        share of golden rows that the prediction returned       │ (mode="rows")
  result_f1            harmonic mean of the two                                ┘
  valid_sql            1 if the final SQL executed without error

Structure-based (does the SQL look like the golden SQL?)
  exact_match          normalized SQL text is identical (Spider "EM"; strict, mostly diagnostic)
  component_match      clause-by-clause similarity (tables, filters, grouping, ordering, limit,
                       aggregates) — tells you *which part* of a wrong query is wrong

Judge-based (optional, costs LLM calls) — see evals/judge.py
  sql_equivalence      LLM decides whether the two queries are semantically equivalent
                       (RAGAS LLMSQLEquivalence)

Values are normalized before comparing: numbers to 2 decimals, strings trimmed.
Extra predicted columns and a different column order are not penalized.
"""
import itertools
import re
from collections import Counter

import sqlglot
from sqlglot import exp


# ── Execution-based ───────────────────────────────────────────────────────────

def _norm(v):
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float)):
        return round(float(v), 2)
    try:
        return round(float(v), 2)       # numeric strings, e.g. Postgres NUMERIC
    except (TypeError, ValueError):
        return str(v).strip()


def _normalize_rows(rows) -> list[tuple]:
    return [tuple(_norm(v) for v in r) for r in rows]


def _best_projection(gold: list[tuple], pred: list[tuple]) -> list[tuple] | None:
    """
    Map each golden column to a distinct predicted column so that the projected
    predicted rows overlap the golden rows as much as possible.
    """
    n_gold, n_pred = len(gold[0]), len(pred[0])
    if n_pred < n_gold:
        return None

    def col(rows, i):
        return Counter(repr(r[i]) for r in rows)

    # Only consider predicted columns that share at least one value with the golden column
    candidates = []
    for i in range(n_gold):
        g = col(gold, i)
        options = [j for j in range(n_pred) if g & col(pred, j)]
        if not options:
            return None
        candidates.append(options)

    gold_counts = Counter(gold)
    best, best_overlap = None, -1
    for mapping in itertools.islice(itertools.product(*candidates), 5000):
        if len(set(mapping)) != len(mapping):
            continue
        projected = [tuple(r[j] for j in mapping) for r in pred]
        overlap = sum((Counter(projected) & gold_counts).values())
        if overlap > best_overlap:
            best, best_overlap = projected, overlap
    return best


def result_scores(golden_rows, pred_rows, ordered: bool = False) -> dict:
    """Execution accuracy plus row-level precision / recall / F1."""
    gold, pred = _normalize_rows(golden_rows), _normalize_rows(pred_rows)

    if not gold and not pred:
        return {"execution_accuracy": 1.0, "result_precision": 1.0, "result_recall": 1.0, "result_f1": 1.0}
    if not gold or not pred:
        return {"execution_accuracy": 0.0, "result_precision": 0.0, "result_recall": 0.0, "result_f1": 0.0}

    projected = _best_projection(gold, pred)
    if projected is None:
        return {"execution_accuracy": 0.0, "result_precision": 0.0, "result_recall": 0.0, "result_f1": 0.0}

    tp = sum((Counter(projected) & Counter(gold)).values())
    precision, recall = tp / len(projected), tp / len(gold)
    f1 = 2 * precision * recall / (precision + recall) if tp else 0.0
    exact = projected == gold if ordered else Counter(projected) == Counter(gold)
    return {
        "execution_accuracy": 1.0 if exact else 0.0,
        "result_precision": round(precision, 4),
        "result_recall": round(recall, 4),
        "result_f1": round(f1, 4),
    }


def results_match(golden_rows, pred_rows, ordered: bool = False) -> bool:
    return result_scores(golden_rows, pred_rows, ordered)["execution_accuracy"] == 1.0


# ── Structure-based ───────────────────────────────────────────────────────────

def _normalize_sql_text(sql: str) -> str:
    sql = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql or "", flags=re.DOTALL)
    return re.sub(r"\s+", " ", sql).strip().rstrip(";").strip().lower()


def exact_match(pred_sql: str, golden_sql: str, dialect: str = "sqlite") -> float:
    """Identical after formatting normalization (sqlglot pretty-print when parseable)."""
    try:
        a = sqlglot.transpile(pred_sql, read=dialect, pretty=False)[0].lower()
        b = sqlglot.transpile(golden_sql, read=dialect, pretty=False)[0].lower()
    except Exception:
        a, b = _normalize_sql_text(pred_sql), _normalize_sql_text(golden_sql)
    return 1.0 if a == b else 0.0


def _components(sql: str, dialect: str) -> dict[str, set]:
    tree = sqlglot.parse_one(sql, read=dialect)
    aliases = {a.alias.lower() for a in tree.find_all(exp.Alias)}

    def cols(nodes):
        # Column names only (table aliases differ between writers); skip output aliases
        return {c.name.lower() for n in nodes for c in n.find_all(exp.Column) if c.name.lower() not in aliases}

    wheres = list(tree.find_all(exp.Where)) + list(tree.find_all(exp.Having))
    groups = list(tree.find_all(exp.Group))
    orders = list(tree.find_all(exp.Order))
    literals = {l.this.lower() if isinstance(l.this, str) else str(l.this) for w in wheres for l in w.find_all(exp.Literal)}
    limit = tree.args.get("limit")

    return {
        "tables": {t.name.lower() for t in tree.find_all(exp.Table)},
        "filter_columns": cols(wheres),
        "filter_values": literals,
        "group_by": cols(groups),
        "order_by": cols(orders) | {"desc" for o in orders for x in o.find_all(exp.Ordered) if x.args.get("desc")},
        "aggregates": {type(a).__name__.lower() for a in tree.find_all(exp.AggFunc)},
        "limit": {limit.sql().lower()} if limit else set(),
    }


def component_match(pred_sql: str, golden_sql: str, dialect: str = "sqlite") -> dict:
    """
    Per-clause Jaccard similarity and their mean. Clauses that are empty in
    both queries are skipped. Returns {"component_match": float|None, "components": {...}}.
    """
    try:
        p, g = _components(pred_sql, dialect), _components(golden_sql, dialect)
    except Exception:
        return {"component_match": None, "components": {}}

    scores = {}
    for key in g:
        if not p[key] and not g[key]:
            continue
        scores[key] = round(len(p[key] & g[key]) / len(p[key] | g[key]), 4)
    mean = round(sum(scores.values()) / len(scores), 4) if scores else 1.0
    return {"component_match": mean, "components": scores}
