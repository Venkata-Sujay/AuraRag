"""Disaster recovery for free hosting: if the SQLite file was wiped (ephemeral
disk, redeploy) but the cloud vector store still has points, rebuild the doc and
chunk tables from vector payloads at startup. Chat history is the only loss.
"""
from . import db, vectorstore


def run():
    if db.has_any_docs():
        return
    if vectorstore.count() == 0:
        return

    docs: dict[str, dict] = {}
    chunk_rows = []
    for point_id, p in vectorstore.scroll_all():
        doc_id = p.get("doc_id")
        if not doc_id:
            continue
        d = docs.setdefault(doc_id, {
            "name": p.get("doc_name", "unknown.pdf"), "size": p.get("doc_size", 0),
            "sha256": p.get("sha256", ""), "scope": p.get("scope", "public"),
            "owner_id": p.get("owner_id", ""), "pages": 0, "n": 0,
        })
        d["pages"] = max(d["pages"], int(p.get("page", 1)))
        d["n"] += 1
        chunk_rows.append({
            "id": p.get("chunk_id") or str(point_id), "doc_id": doc_id,
            "chunk_index": p.get("chunk_index", 0), "page": p.get("page", 1),
            "text": p.get("text", ""), "scope": p.get("scope", "public"),
            "owner_id": p.get("owner_id", ""),
        })

    if docs:
        db.insert_rehydrated(docs, chunk_rows)
        print(f"[aura] rehydrated {len(docs)} docs / {len(chunk_rows)} chunks from vector store")
