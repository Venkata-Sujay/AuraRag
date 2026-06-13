"""Hybrid retrieval: vector search (semantic) + BM25 (keyword) fused with
Reciprocal Rank Fusion, then prompt assembly.
"""
from . import config, db, llm, vectorstore

RRF_K = 60  # standard damping constant

SYSTEM_PROMPT = """You are AuraRAG, an assistant that answers questions using ONLY the provided context passages from the user's document library.

Rules:
- Base every claim on the numbered context passages. Cite them inline like [1] or [2][3] immediately after the sentence they support.
- If the context does not contain the answer, say so plainly ("The documents I can see don't cover this") — never invent facts and never use outside knowledge.
- Be concise. Use markdown (lists, bold, code) when it helps readability.
- Answer in the same language as the question."""


def hybrid_search(question: str, mode: str, owner_id: str, k: int = None) -> list[dict]:
    """mode: 'public' | 'vault' | 'vault_plus'. Returns top-k chunk dicts."""
    k = k or config.TOP_K
    n = config.CANDIDATES_PER_RETRIEVER

    query_vec = llm.embed_texts([question], task="query")[0]
    vec_hits = vectorstore.search(query_vec, mode, owner_id, limit=n)
    bm_hits = db.bm25_search(question, mode, owner_id, limit=n)

    scores: dict[str, float] = {}
    info: dict[str, dict] = {}
    for rank, h in enumerate(vec_hits):
        cid = h["chunk_id"]
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (RRF_K + rank + 1)
        info[cid] = {"chunk_id": cid, "doc_id": h["doc_id"], "doc_name": h.get("doc_name", "?"),
                     "page": h.get("page", 1), "scope": h.get("scope", "public"),
                     "text": h.get("text", "")}
    for rank, r in enumerate(bm_hits):
        cid = r["chunk_id"]
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (RRF_K + rank + 1)
        info.setdefault(cid, {"chunk_id": cid, "doc_id": r["doc_id"], "doc_name": r["doc_name"],
                              "page": r["page"], "scope": r["scope"], "text": r["text"]})

    top = sorted(scores, key=scores.get, reverse=True)[:k]
    hits = [info[cid] for cid in top]
    db.touch_docs(list({h["doc_id"] for h in hits}))  # feeds LRU eviction later
    return hits


def build_prompt(hits: list[dict], question: str) -> tuple[str, str]:
    blocks = [
        f"[{i}] ({h['doc_name']}, p. {h['page']}, {h['scope']})\n{h['text']}"
        for i, h in enumerate(hits, start=1)
    ]
    context = "\n\n---\n\n".join(blocks)
    user = f"Context passages:\n\n{context}\n\n---\n\nQuestion: {question}"
    return SYSTEM_PROMPT, user
