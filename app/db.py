"""SQLite layer: document/chunk metadata, FTS5 keyword index (BM25), chat history, quotas.

A fresh connection per call keeps things thread-safe (the ingestion pipeline runs in a
background thread). WAL mode lets readers and the writer coexist.
"""
import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def conn():
    c = sqlite3.connect(config.DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    try:
        yield c
        c.commit()
    finally:
        c.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS docs(
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  size INTEGER NOT NULL DEFAULT 0,
  pages INTEGER NOT NULL DEFAULT 0,
  sha256 TEXT NOT NULL,
  scope TEXT NOT NULL CHECK(scope IN ('public','private')),
  owner_id TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'processing',
  error TEXT NOT NULL DEFAULT '',
  chunk_count INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  last_queried_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_docs_scope ON docs(scope, owner_id);
CREATE INDEX IF NOT EXISTS idx_docs_sha ON docs(sha256);

CREATE TABLE IF NOT EXISTS chunks(
  id TEXT PRIMARY KEY,
  doc_id TEXT NOT NULL,
  chunk_index INTEGER NOT NULL,
  page INTEGER NOT NULL,
  text TEXT NOT NULL,
  scope TEXT NOT NULL,
  owner_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, chunk_id UNINDEXED);

CREATE TABLE IF NOT EXISTS messages(
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  mode TEXT NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  sources TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_msg_session ON messages(session_id, mode);

CREATE TABLE IF NOT EXISTS quota(
  session_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  window_start INTEGER NOT NULL,
  count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(session_id, kind, window_start)
);
"""


def init():
    with conn() as c:
        c.executescript(SCHEMA)


def fail_stuck_processing():
    with conn() as c:
        c.execute(
            "UPDATE docs SET status='error', error=? WHERE status='processing'",
            ("Processing was interrupted by a server restart. Delete this file and re-upload.",),
        )


# ---------------- docs ----------------

def create_doc(name, size, sha, scope, owner_id) -> str:
    doc_id = str(uuid.uuid4())
    with conn() as c:
        c.execute(
            "INSERT INTO docs(id,name,size,sha256,scope,owner_id,status,created_at) "
            "VALUES(?,?,?,?,?,?, 'processing', ?)",
            (doc_id, name, size, sha, scope, owner_id, utcnow()),
        )
    return doc_id


def get_doc(doc_id):
    with conn() as c:
        return c.execute("SELECT * FROM docs WHERE id=?", (doc_id,)).fetchone()


def find_doc_by_sha(sha, scope, owner_id):
    with conn() as c:
        if scope == "public":
            return c.execute(
                "SELECT * FROM docs WHERE sha256=? AND scope='public' AND status!='error' "
                "ORDER BY created_at LIMIT 1",
                (sha,),
            ).fetchone()
        return c.execute(
            "SELECT * FROM docs WHERE sha256=? AND scope='private' AND owner_id=? "
            "AND status!='error' ORDER BY created_at LIMIT 1",
            (sha, owner_id),
        ).fetchone()


def set_doc_status(doc_id, status, error=""):
    with conn() as c:
        c.execute("UPDATE docs SET status=?, error=? WHERE id=?", (status, error, doc_id))


def update_doc_meta(doc_id, pages, chunk_count):
    with conn() as c:
        c.execute("UPDATE docs SET pages=?, chunk_count=? WHERE id=?", (pages, chunk_count, doc_id))


def list_docs(zone, owner_id):
    with conn() as c:
        if zone == "vault":
            rows = c.execute(
                "SELECT * FROM docs WHERE scope='private' AND owner_id=? ORDER BY created_at DESC",
                (owner_id,),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM docs WHERE scope='public' ORDER BY created_at DESC"
            ).fetchall()
    return rows


def touch_docs(doc_ids):
    if not doc_ids:
        return
    now = utcnow()
    with conn() as c:
        c.executemany("UPDATE docs SET last_queried_at=? WHERE id=?", [(now, d) for d in doc_ids])


def delete_doc(doc_id):
    with conn() as c:
        c.execute("DELETE FROM chunks_fts WHERE chunk_id IN (SELECT id FROM chunks WHERE doc_id=?)", (doc_id,))
        c.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        c.execute("DELETE FROM docs WHERE id=?", (doc_id,))


def docs_older_than(cutoff_iso: str) -> list[str]:
    with conn() as c:
        rows = c.execute("SELECT id FROM docs WHERE created_at < ?", (cutoff_iso,)).fetchall()
    return [r["id"] for r in rows]


def has_any_docs() -> bool:
    with conn() as c:
        return c.execute("SELECT 1 FROM docs LIMIT 1").fetchone() is not None


# ---------------- chunks / BM25 ----------------

def insert_chunks(rows):
    with conn() as c:
        c.executemany(
            "INSERT INTO chunks(id,doc_id,chunk_index,page,text,scope,owner_id) "
            "VALUES(:id,:doc_id,:chunk_index,:page,:text,:scope,:owner_id)",
            rows,
        )
        c.executemany(
            "INSERT INTO chunks_fts(text, chunk_id) VALUES(:text, :id)",
            [{"text": r["text"], "id": r["id"]} for r in rows],
        )


def _scope_where(mode):
    if mode == "public":
        return "c.scope='public'", []
    if mode == "vault":
        return "(c.scope='private' AND c.owner_id=?)", None  # caller fills owner
    return "(c.scope='public' OR (c.scope='private' AND c.owner_id=?))", None


def bm25_search(question, mode, owner_id, limit=20):
    tokens = re.findall(r"[A-Za-z0-9]{2,}", question.lower())[:30]
    if not tokens:
        return []
    match = " OR ".join(f'"{t}"' for t in tokens)
    where, _ = _scope_where(mode)
    params = [match]
    if "?" in where:
        params.append(owner_id)
    params.append(limit)
    sql = (
        "SELECT c.id AS chunk_id, c.doc_id, c.page, c.text, c.scope, d.name AS doc_name, "
        "bm25(chunks_fts) AS score "
        "FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.chunk_id "
        "JOIN docs d ON d.id = c.doc_id "
        f"WHERE chunks_fts MATCH ? AND d.status='ready' AND {where} "
        "ORDER BY score LIMIT ?"
    )
    with conn() as c:
        try:
            return c.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []  # FTS syntax edge case — vector search still covers the query


# ---------------- chat history ----------------

def add_message(session_id, mode, role, content, sources=None):
    with conn() as c:
        c.execute(
            "INSERT INTO messages(id,session_id,mode,role,content,sources,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), session_id, mode, role, content,
             json.dumps(sources or [], ensure_ascii=False), utcnow()),
        )


def get_history(session_id, mode, limit=6):
    """Last N turns as [(role, content)], oldest first — for the LLM prompt."""
    with conn() as c:
        rows = c.execute(
            "SELECT role, content FROM messages WHERE session_id=? AND mode=? "
            "ORDER BY rowid DESC LIMIT ?",
            (session_id, mode, limit),
        ).fetchall()
    return [(r["role"], r["content"]) for r in reversed(rows)]


def get_messages(session_id, mode, limit=60):
    with conn() as c:
        rows = c.execute(
            "SELECT role, content, sources, created_at FROM messages "
            "WHERE session_id=? AND mode=? ORDER BY rowid DESC LIMIT ?",
            (session_id, mode, limit),
        ).fetchall()
    return list(reversed(rows))


def clear_messages(session_id, mode):
    """Wipe this session's chat history for one zone ('public'|'vault')."""
    with conn() as c:
        c.execute("DELETE FROM messages WHERE session_id=? AND mode=?", (session_id, mode))


# ---------------- quotas ----------------

def quota_take(session_id, kind, limit, window_seconds):
    """Fixed-window rate limit. Returns (allowed, seconds_until_reset)."""
    now = int(time.time())
    start = now - (now % window_seconds)
    with conn() as c:
        row = c.execute(
            "SELECT count FROM quota WHERE session_id=? AND kind=? AND window_start=?",
            (session_id, kind, start),
        ).fetchone()
        if row and row["count"] >= limit:
            return False, start + window_seconds - now
        c.execute(
            "INSERT INTO quota(session_id,kind,window_start,count) VALUES(?,?,?,1) "
            "ON CONFLICT(session_id,kind,window_start) DO UPDATE SET count=count+1",
            (session_id, kind, start),
        )
    return True, 0


# ---------------- stats / rehydrate ----------------

def stats():
    with conn() as c:
        docs, pages, chunks = c.execute(
            "SELECT COUNT(*), COALESCE(SUM(pages),0), COALESCE(SUM(chunk_count),0) "
            "FROM docs WHERE status='ready'"
        ).fetchone()
        questions = c.execute("SELECT COUNT(*) FROM messages WHERE role='assistant'").fetchone()[0]
    return {"docs": docs, "pages": pages, "chunks": chunks, "questions": questions}


def insert_rehydrated(docs: dict, chunk_rows: list):
    """Rebuild metadata tables from vector-store payloads after an ephemeral-disk wipe."""
    now = utcnow()
    with conn() as c:
        for doc_id, d in docs.items():
            c.execute(
                "INSERT OR IGNORE INTO docs(id,name,size,pages,sha256,scope,owner_id,status,"
                "chunk_count,created_at) VALUES(?,?,?,?,?,?,?,'ready',?,?)",
                (doc_id, d["name"], d["size"], d["pages"], d["sha256"], d["scope"],
                 d["owner_id"], d["n"], now),
            )
    insert_chunks(chunk_rows)
