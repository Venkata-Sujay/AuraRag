"""AuraRAG — FastAPI app: routes, anonymous sessions, SSE streaming."""
import hashlib
import json
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import config, db, ingest, llm, rate_limit, rehydrate, retrieval, storage, vectorstore

STATIC_DIR = config.BASE_DIR / "static"
COOKIE = "aura_session"
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    db.fail_stuck_processing()
    try:
        rehydrate.run()
    except Exception as e:  # vector store may be unreachable at boot; don't block startup
        print(f"[aura] rehydrate skipped: {e}")
    if config.RETENTION_DAYS > 0:
        threading.Thread(target=_expiry_loop, daemon=True).start()
    yield


def _expiry_loop():
    """Documents expire RETENTION_DAYS after upload — checked hourly."""
    while True:
        try:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=config.RETENTION_DAYS)
                      ).isoformat(timespec="seconds")
            for doc_id in db.docs_older_than(cutoff):
                try:
                    vectorstore.delete_doc(doc_id)
                    db.delete_doc(doc_id)
                    storage.delete_file(doc_id)
                    print(f"[aura] expired doc {doc_id}")
                except Exception as e:
                    print(f"[aura] expiry of {doc_id} failed: {e}")
        except Exception as e:
            print(f"[aura] expiry sweep failed: {e}")
        time.sleep(3600)


app = FastAPI(title="AuraRAG", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def session_middleware(request: Request, call_next):
    sid = request.cookies.get(COOKIE, "")
    fresh = not (len(sid) >= 16 and sid.isalnum())
    if fresh:
        sid = uuid.uuid4().hex
    request.state.session_id = sid
    response = await call_next(request)
    if fresh:
        response.set_cookie(COOKIE, sid, max_age=365 * 24 * 3600,
                            httponly=True, samesite="lax")
    return response


def sse(obj) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


# ---------------- pages ----------------

@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/session")
def session(request: Request):
    return {"ok": True}  # side effect: middleware sets the cookie on first visit


# ---------------- upload ----------------

@app.post("/api/upload")
async def upload(request: Request, file: UploadFile = File(...), scope: str = Form("public")):
    sid = request.state.session_id
    if scope not in ("public", "private"):
        raise HTTPException(400, "scope must be 'public' or 'private'")
    ext = Path(file.filename or "").suffix.lower()
    if ext not in config.ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(e.lstrip(".") for e in config.ALLOWED_EXTENSIONS))
        raise HTTPException(400, f"Unsupported file type. Allowed: {allowed}.")

    declared = int(request.headers.get("content-length") or 0)
    if declared > config.MAX_FILE_BYTES + 1_000_000:
        raise HTTPException(413, f"File exceeds the {config.MAX_FILE_MB} MB limit.")

    # stream to a temp file, hashing and enforcing the size cap as bytes arrive
    sha = hashlib.sha256()
    size = 0
    tmp = config.TMP_DIR / f"{uuid.uuid4().hex}{ext}"
    with open(tmp, "wb") as f:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > config.MAX_FILE_BYTES:
                f.close()
                tmp.unlink(missing_ok=True)
                raise HTTPException(413, f"File exceeds the {config.MAX_FILE_MB} MB limit.")
            sha.update(chunk)
            f.write(chunk)
    if size == 0:
        tmp.unlink(missing_ok=True)
        raise HTTPException(400, "Empty file.")

    digest = sha.hexdigest()
    existing = db.find_doc_by_sha(digest, scope, sid)
    if existing:  # already indexed (or currently indexing) — don't burn quota reprocessing
        tmp.unlink(missing_ok=True)
        return {"doc_id": existing["id"], "duplicate": True}

    doc_id = db.create_doc(file.filename, size, digest, scope, sid)
    ingest.set_progress(doc_id, "parsing", "starting", 1)
    threading.Thread(
        target=ingest.run_pipeline,
        args=(doc_id, tmp, file.filename, size, digest, scope, sid),
        daemon=True,
    ).start()
    return {"doc_id": doc_id, "duplicate": False}


@app.get("/api/upload/{doc_id}/progress")
def upload_progress(doc_id: str):
    def gen():
        for _ in range(2400):  # hard stop ≈ 30 min
            p = ingest.PROGRESS.get(doc_id)
            if p is None:  # process restarted or doc finished long ago — read from DB
                doc = db.get_doc(doc_id)
                if doc is None:
                    p = {"stage": "error", "status": "error", "error": "Unknown document."}
                elif doc["status"] == "ready":
                    p = {"stage": "ready", "status": "ready", "pct": 100, "detail": "done"}
                else:
                    p = {"stage": doc["status"], "status": doc["status"],
                         "error": doc["error"], "pct": 0}
            yield sse(p)
            if p.get("status") in ("ready", "error"):
                return
            time.sleep(0.7)

    return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)


# ---------------- files ----------------

@app.get("/api/files")
def files(request: Request, zone: str = "public"):
    sid = request.state.session_id
    rows = db.list_docs(zone, sid)
    return [
        {
            "id": r["id"], "name": r["name"], "size": r["size"], "pages": r["pages"],
            "status": r["status"], "error": r["error"], "scope": r["scope"],
            "created_at": r["created_at"], "owned": r["owner_id"] == sid,
        }
        for r in rows
    ]


@app.delete("/api/files/{doc_id}")
def delete_file(request: Request, doc_id: str):
    doc = db.get_doc(doc_id)
    if doc is None:
        raise HTTPException(404, "Document not found.")
    if doc["owner_id"] != request.state.session_id:
        raise HTTPException(403, "You can only delete files you uploaded.")
    try:
        vectorstore.delete_doc(doc_id)
    except Exception as e:
        raise HTTPException(502, f"Vector store delete failed: {e}")
    db.delete_doc(doc_id)
    storage.delete_file(doc_id)
    return {"ok": True}


# ---------------- chat ----------------

@app.post("/api/chat")
async def chat(request: Request):
    body = await request.json()
    question = (body.get("question") or "").strip()
    mode = body.get("mode") or "public"  # 'public' | 'vault' — also the history bucket
    include_public = bool(body.get("include_public", True))
    if not question:
        raise HTTPException(400, "Question is empty.")
    if mode not in ("public", "vault"):
        raise HTTPException(400, "mode must be 'public' or 'vault'")
    sid = request.state.session_id

    allowed, retry = rate_limit.take(sid, "chat")
    if not allowed:
        raise HTTPException(429, f"Question limit reached ({config.QUESTIONS_PER_HOUR}/hour). "
                                 f"Try again in {max(retry // 60, 1)} min.")

    search_mode = "public" if mode == "public" else ("vault_plus" if include_public else "vault")

    def gen():
        try:
            hits = retrieval.hybrid_search(question, search_mode, sid)
        except Exception as e:
            yield sse({"type": "error", "message": f"Retrieval failed: {e}"})
            return

        sources = [
            {"n": i, "doc_name": h["doc_name"], "page": h["page"],
             "scope": h["scope"], "text": h["text"][:1500]}
            for i, h in enumerate(hits, start=1)
        ]
        yield sse({"type": "sources", "sources": sources})

        if not hits:
            msg = ("I couldn't find anything relevant in this scope. Upload a document first — "
                   "or, in your vault, switch on **Include public library** to search everything.")
            yield sse({"type": "token", "text": msg})
            db.add_message(sid, mode, "user", question)
            db.add_message(sid, mode, "assistant", msg, [])
            yield sse({"type": "done"})
            return

        system, user_prompt = retrieval.build_prompt(hits, question)
        history = db.get_history(sid, mode, limit=6)
        answer = []
        try:
            for token in llm.stream_chat(system, history, user_prompt):
                answer.append(token)
                yield sse({"type": "token", "text": token})
        except llm.LLMError as e:
            yield sse({"type": "error", "message": str(e)})
            return
        db.add_message(sid, mode, "user", question)
        db.add_message(sid, mode, "assistant", "".join(answer), sources)
        yield sse({"type": "done"})

    return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)


@app.get("/api/chats")
def chats(request: Request, zone: str = "public"):
    rows = db.get_messages(request.state.session_id, zone)
    return [
        {"role": r["role"], "content": r["content"], "sources": json.loads(r["sources"])}
        for r in rows
    ]


@app.delete("/api/chats")
def clear_chats(request: Request, zone: str = "public"):
    """Start a fresh conversation: wipe this session's history for the zone."""
    if zone not in ("public", "vault"):
        raise HTTPException(400, "zone must be 'public' or 'vault'")
    db.clear_messages(request.state.session_id, zone)
    return {"ok": True}


# ---------------- stats ----------------

@app.get("/api/stats")
def stats():
    s = db.stats()
    s["chat_provider"] = config.CHAT_PROVIDER + (
        f" → {config.CHAT_FALLBACK}" if config.CHAT_FALLBACK else ""
    )
    s["embed_provider"] = config.EMBED_PROVIDER
    s["max_file_mb"] = config.MAX_FILE_MB
    s["retention_days"] = config.RETENTION_DAYS
    return s
