"""Ingestion pipeline: parse (page-streamed) → chunk → embed (batched, throttled,
retried) → index. Runs in a background thread; progress is published to PROGRESS
for the SSE endpoint.

Memory discipline: pages are extracted one at a time and the original file is never
fully buffered in RAM — this is what makes 200MB PDFs survivable on a free host.
"""
import math
import time
import uuid
from pathlib import Path

from . import config, db, llm, parsers, storage, vectorstore
from .chunker import split_text

PROGRESS: dict[str, dict] = {}

_EMBED_RETRY_DELAYS = [5, 20, 60]  # seconds — rides out transient rate-limit spikes


class IngestError(Exception):
    """User-facing pipeline failure (message is shown in the UI)."""


def set_progress(doc_id, stage, detail="", pct=0, status="processing", error=""):
    PROGRESS[doc_id] = {
        "stage": stage, "detail": detail, "pct": round(pct),
        "status": status, "error": error,
    }


def run_pipeline(doc_id: str, tmp_path: Path, name: str, size: int, sha: str,
                 scope: str, owner_id: str):
    try:
        _pipeline(doc_id, tmp_path, name, size, sha, scope, owner_id)
    except Exception as e:
        msg = str(e) if isinstance(e, IngestError) else f"{type(e).__name__}: {e}"
        db.set_doc_status(doc_id, "error", msg)
        set_progress(doc_id, "error", status="error", error=msg)
        tmp_path.unlink(missing_ok=True)


def _pipeline(doc_id, tmp_path, name, size, sha, scope, owner_id):
    # --- parse (format-aware; OCR fills in scanned/textless pages) ---
    set_progress(doc_id, "parsing", "opening file", 2)

    def _on_parse(done, total, note):
        set_progress(doc_id, "parsing", note, 2 + 28 * done / max(total, 1))

    try:
        pages, _meta = parsers.extract_pages(
            tmp_path, ocr_enabled=config.OCR_ENABLED, on_progress=_on_parse,
        )
    except parsers.ParseError as e:
        raise IngestError(str(e))
    total = len(pages)

    # --- chunk (per page, so every chunk has an exact page citation) ---
    set_progress(doc_id, "chunking", "splitting text", 32)
    rows = []
    for page_no, page_text in enumerate(pages, start=1):
        for piece in split_text(page_text, config.CHUNK_SIZE, config.CHUNK_OVERLAP):
            rows.append({
                "id": str(uuid.uuid4()), "doc_id": doc_id, "chunk_index": len(rows),
                "page": page_no, "text": piece, "scope": scope, "owner_id": owner_id,
            })
    if not rows:
        raise IngestError("No extractable text found in this file.")
    db.insert_chunks(rows)
    db.update_doc_meta(doc_id, pages=total, chunk_count=len(rows))

    # --- embed + index, in batches; local embedding runs sleepless, API
    #     providers stay throttled (EMBED_SLEEP_SECONDS) under free-tier RPM ---
    batch_size = config.EMBED_BATCH_SIZE
    n_batches = math.ceil(len(rows) / batch_size)
    for bi in range(n_batches):
        set_progress(doc_id, "embedding", f"batch {bi + 1}/{n_batches}",
                     32 + 63 * bi / n_batches)
        batch = rows[bi * batch_size:(bi + 1) * batch_size]
        vectors = _embed_with_retry([r["text"] for r in batch])
        # Payload carries everything needed to rebuild SQLite after an
        # ephemeral-disk wipe (see rehydrate.py) — the vector store is the
        # durable source of truth.
        points = [
            (r["id"], vec, {
                "chunk_id": r["id"], "doc_id": doc_id, "doc_name": name,
                "chunk_index": r["chunk_index"], "page": r["page"],
                "scope": scope, "owner_id": owner_id,
                "sha256": sha, "doc_size": size, "text": r["text"],
            })
            for r, vec in zip(batch, vectors)
        ]
        vectorstore.upsert(points)
        set_progress(doc_id, "embedding", f"batch {bi + 1}/{n_batches}",
                     32 + 63 * (bi + 1) / n_batches)
        if bi + 1 < n_batches and config.EMBED_SLEEP_SECONDS:
            time.sleep(config.EMBED_SLEEP_SECONDS)

    set_progress(doc_id, "indexing", "finalizing", 97)
    storage.save_file(doc_id, tmp_path)
    db.set_doc_status(doc_id, "ready")
    set_progress(doc_id, "ready", "done", 100, status="ready")


def _embed_with_retry(texts):
    for attempt, delay in enumerate(_EMBED_RETRY_DELAYS + [None]):
        try:
            return llm.embed_texts(texts, task="document")
        except Exception as e:
            if delay is None:
                raise
            print(f"[aura] embed attempt {attempt + 1} failed ({e}); retrying in {delay}s")
            time.sleep(delay)
