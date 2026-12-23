"""
Few-shot retrieval: pick the verified {question, sql} pairs most similar to the
incoming question and show them to the model. Similarity is word overlap, which
is enough for tens-to-hundreds of examples without an embedding service.
"""
import json
import re
from functools import lru_cache
from pathlib import Path
from app.core.config import settings
from app.db.database import is_demo
from app.utils.logger import get_logger

logger = get_logger(__name__)

_DEMO_EXAMPLES = Path(__file__).parent / "examples" / "demo.json"

_STOPWORDS = {
    "a", "an", "the", "of", "for", "to", "in", "on", "by", "and", "or", "with",
    "is", "are", "was", "were", "be", "each", "all", "me", "show", "list", "get",
    "find", "give", "what", "which", "who", "how", "many", "much", "their", "that",
    "have", "has", "do", "does", "did", "from", "per", "along", "there",
}


def _words(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9_]+", text.lower())
    # crude plural folding: "customers" ~ "customer"
    return {w.rstrip("s") if len(w) > 3 else w for w in words if w not in _STOPWORDS}


@lru_cache(maxsize=1)
def load_examples() -> tuple[dict, ...]:
    path = Path(settings.EXAMPLES_PATH) if settings.EXAMPLES_PATH else (_DEMO_EXAMPLES if is_demo() else None)
    if path is None:
        return ()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        examples = tuple(
            {"question": e["question"], "sql": e["sql"], "_words": _words(e["question"])}
            for e in data if e.get("question") and e.get("sql")
        )
        logger.info("Loaded %d few-shot example(s) from %s", len(examples), path)
        return examples
    except Exception as e:
        logger.error("Could not load examples from %s: %s", path, e)
        return ()


def static_examples() -> list[dict]:
    """
    The whole example set when it has at most FEW_SHOT_STATIC_MAX entries.
    These go in the fixed system prompt, which the model server caches, so
    they cost no prompt processing per question. Larger sets are retrieved
    per question instead (select_examples).
    """
    examples = load_examples()
    if settings.FEW_SHOT_K <= 0 or not examples or len(examples) > settings.FEW_SHOT_STATIC_MAX:
        return []
    return [{"question": ex["question"], "sql": ex["sql"]} for ex in examples]


def select_examples(question: str, k: int | None = None) -> list[dict]:
    k = settings.FEW_SHOT_K if k is None else k
    if k <= 0:
        return []
    q = _words(question)
    scored = []
    for ex in load_examples():
        overlap = len(q & ex["_words"])
        if overlap:
            scored.append((overlap / len(q | ex["_words"]), ex))
    scored.sort(key=lambda s: s[0], reverse=True)
    return [{"question": ex["question"], "sql": ex["sql"]} for _, ex in scored[:k]]


def format_examples(examples: list[dict]) -> str:
    return "\n\n".join(f"Q: {e['question']}\nSQL:\n```sql\n{e['sql']}\n```" for e in examples)
