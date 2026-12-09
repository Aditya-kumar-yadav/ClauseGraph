"""Vector-only RAG baseline running inside the same Relate `.rl` store."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from clausegraph.db import DEFAULT_DB_PATH, fetch_rows, open_readonly_db
from clausegraph.ingest import EMBEDDING_MODEL_NAME

_EMBEDDER = None


def _get_embedder():
    global _EMBEDDER
    if _EMBEDDER is None:
        from fastembed import TextEmbedding

        _EMBEDDER = TextEmbedding(EMBEDDING_MODEL_NAME)
    return _EMBEDDER


def embed_query(text: str) -> list[float]:
    """Compute a 384-dim float embedding using the local fastembed model."""
    embedder = _get_embedder()
    return [float(x) for x in next(embedder.embed([text]))]


def vector_search_clauses(
    query_text: str,
    top_k: int = 3,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Simulate flat Vector RAG by retrieving top-k similar :Clause nodes without graph traversal."""
    t0 = time.perf_counter()
    q_vec = embed_query(query_text)
    dim = len(q_vec)

    cypher = (
        f'CALL db.index.vector.queryNodes("clause_vec", $k, vector($q, {dim}, FLOAT32)) '
        "YIELD node, score "
        "RETURN node.id AS id, node.title AS title, node.text AS text, "
        "node.effect AS effect, node.doc_id AS doc_id, node.doc_title AS doc_title, "
        "node.file_name AS file_name, node.line_ref AS line_ref, score "
        "ORDER BY score DESC"
    )

    with open_readonly_db(db_path) as db:
        rows = fetch_rows(db.execute(cypher, {"k": top_k, "q": q_vec}))

    latency_ms = round((time.perf_counter() - t0) * 1000, 2)

    # Naive RAG decision: trusts the #1 most similar clause without checking overrides or cross-doc conflicts.
    top_hit = rows[0] if rows else None
    if top_hit is None:
        naive_verdict = "UNKNOWN"
        reason = "No clauses matched vector similarity search."
    else:
        eff = top_hit["effect"]
        naive_verdict = "ALLOWED" if eff in ("ALLOW", "REQUIRE") else "DENIED"
        reason = (
            f"Top vector match [{top_hit['id']}] ({top_hit['file_name']} {top_hit['line_ref']}, "
            f"cosine={top_hit['score']:.3f}) has effect={eff}. "
            "Flat vector retrieval does not traverse OVERRIDES, CONFLICTS_WITH, or circular chains."
        )

    return {
        "mode": "vector_rag_baseline",
        "naive_verdict": naive_verdict,
        "reason": reason,
        "top_hits": rows,
        "cypher": cypher,
        "latency_ms": latency_ms,
    }
