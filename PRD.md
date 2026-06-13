# AuraRAG — Product Requirements Document

**Context-Aware Enterprise Search Engine (RAG System)**

| | |
|---|---|
| **Version** | 1.0 (v1 / MVP scope) |
| **Date** | 2026-06-11 |
| **Author** | Venka (with Claude) |
| **Status** | Approved — ready to build |

---

## 1. The Spark (Why this exists)

ChatGPT and Gemini cap file uploads at ~50MB. Real documents — textbooks, policy manuals,
technical specs, scanned reports — are routinely far bigger. **AuraRAG is the place you bring
the documents that AI chatbots reject**, and it answers questions about them with precise,
page-cited answers.

Secondary motivation: this is a resume-weight project demonstrating LLM integration, vector
search, multi-tenant retrieval, API design, and free-tier cloud architecture — end to end.

---

## 2. One-Sentence Pitch

> Upload documents up to 200MB (4× ChatGPT's limit) into a **public library** everyone can
> query or a **private vault** only you can see, then chat with an AI that answers from those
> documents with citations — built entirely on free-tier infrastructure.

---

## 3. Goals & Non-Goals

### Goals (v1)
1. Ingest PDFs up to **200MB** with a live progress pipeline (parse → chunk → embed → index).
2. **Two zones**: Public (anyone uploads, anyone queries) and Private (only the uploader sees it).
3. Private queries can **toggle** whether public-library knowledge is included.
4. Chat answers are **streamed** token-by-token and carry **citations** (document + page number),
   with a source panel showing the exact retrieved passage.
5. **$0/month** total infrastructure cost.
6. A UI beautiful enough that friends say "wait, *you* built this?"

### Non-Goals (v1 — explicitly deferred)
- Real user accounts / OAuth login (v2 — see §12)
- OCR for scanned/image PDFs (v2)
- File types beyond PDF (DOCX/TXT are a small v1.5 stretch; PPTX/EPUB later)
- Files above 200MB (architecture supports it; the cap is a config constant)
- Mobile app (the web UI must be responsive, though)

---

## 4. Users

| Persona | Need |
|---|---|
| **The Student (primary)** | Dumps a 150MB textbook into the private vault, asks exam questions, gets page-cited answers. |
| **The Friend-Tester** | Lands on the link with zero signup friction, tries the public library, is impressed. |
| **The Recruiter** | Skims the live demo + GitHub README for 90 seconds. Must immediately see: LLM orchestration, vector search, clean API design. |

---

## 5. Core Features

### F1 — Document Upload Pipeline
- Drag-and-drop upload, **PDF only** in v1, hard cap **200MB** (config: `MAX_FILE_MB=200`).
- Uploads stream to storage (multipart) — the file is never fully buffered in server RAM.
- **Live progress UI** over WebSocket/SSE: `Uploading → Parsing (page 142/300) → Chunking →
  Embedding (batch 12/40) → Ready ✅`.
- **Duplicate detection**: SHA-256 hash of file content. Re-uploading an existing public file
  links to the existing index instead of reprocessing (saves embedding quota).
- Failures are resumable at the embedding stage (chunks are persisted before embedding starts).

### F2 — Public Library & Private Vault
- **Public zone**: any visitor can upload to it and query it. It is a shared, growing library.
- **Private zone**: files visible and queryable only by the uploading session.
- **Identity (v1)**: anonymous session ID — a random UUID issued as a long-lived cookie on first
  visit. All private files are owned by that UUID.
  - *Known limitation, accepted for v1*: clearing cookies orphans private files. The UI shows a
    "your private files live in this browser" notice. Upgrade path in §12.
- **Query scoping** (the heart of the product):
  - Public mode: retrieve from `scope == "public"`.
  - Private mode: retrieve from `owner_id == me`, with a UI toggle **"Include public library"**
    that widens the filter to `owner_id == me OR scope == "public"`.
- Every retrieved chunk's scope is visible in citations (🌐 public / 🔒 private badges).

### F3 — Chat with Cited Answers
- Conversational interface with chat history (per session, stored server-side).
- Answers **stream** token-by-token.
- Every answer ends with numbered citations: `[1] machine_design.pdf, p. 213`.
- Clicking a citation opens a **source panel** showing the exact chunk text that was retrieved,
  highlighted, with document name and page.
- "I don't know" behavior: if retrieval confidence is low, the model is instructed to say the
  documents don't cover it — **never hallucinate an answer**.

### F4 — Hybrid Retrieval
- **Vector search** (semantic) + **BM25** (keyword) combined with Reciprocal Rank Fusion (RRF).
- Narrative value: BM25 is the production descendant of TF-IDF — this project literally evolves
  the author's prior TF-IDF work into modern retrieval.
- Top-k after fusion: 8 chunks into the prompt (tunable).

### F5 — Multi-Provider LLM with Failover
- **Primary**: Gemini free tier (chat: `gemini-2.5-flash` family; embeddings: Gemini embedding
  model — one API key covers both).
- **Fallback**: Groq free tier (Llama 3.x) — triggered automatically on Gemini 429/quota errors.
- **Local dev**: Ollama backend so development burns zero API quota.
- Implemented behind a single `LLMProvider` interface — adding a provider is one new class.
- *(Verify exact current model names + free-tier limits at build time; they change frequently.)*

### F6 — Quota Protection
- **Per-session rate limit**: e.g. 15 questions/hour, 3 uploads/day (config constants).
- **Global daily budget guard**: tracks API calls; when ~90% of the daily free quota is consumed,
  uploads pause with a friendly "library is digesting, come back tomorrow 🦥" message and chat
  fails over to Groq.
- Embedding requests are batched and throttled to stay under the provider's RPM limit.

---

## 6. Architecture

```
┌─────────────────────────────────────────────────────────────┐
│  Browser — custom HTML/CSS/JS single-page app               │
│  (chat UI, drag-drop upload, progress, source panel)        │
└───────────────┬─────────────────────────────────────────────┘
                │ REST + SSE (streaming)
┌───────────────▼─────────────────────────────────────────────┐
│  FastAPI backend (one deployable unit, serves the SPA too)  │
│                                                             │
│  /upload ──► Ingestion pipeline                             │
│              parse (PyMuPDF) → chunk → embed → index        │
│  /chat   ──► Retrieval chain                                │
│              hybrid search → scope filter → prompt → LLM    │
│  /files  ──► list / delete (own files only)                 │
└───┬───────────────┬───────────────────┬─────────────────────┘
    │               │                   │
┌───▼─────────┐ ┌───▼─────────────┐ ┌───▼──────────────────┐
│ Cloudflare  │ │ Qdrant Cloud    │ │ Gemini API (primary) │
│ R2          │ │ (free 1GB)      │ │ Groq API (fallback)  │
│ raw PDFs    │ │ vectors + BM25* │ │ Ollama (local dev)   │
│ (10GB free) │ │ + chunk text    │ └──────────────────────┘
└─────────────┘ └─────────────────┘
                * BM25 via Qdrant's sparse vectors (or in-app
                  rank_bm25 over chunk text if simpler)
```

**App metadata** (sessions, file records, chat history, quota counters): **SQLite** for local
dev; on the deployed host use the platform's persistent volume if available, else Supabase's
free Postgres. Keep this behind one thin storage module so swapping is painless.

### Deployment
- **Hugging Face Spaces (Docker Space, free)** — recommended: generous RAM, public URL,
  good for demos. Alternative: Render free tier (sleeps after inactivity — fine, but first
  visitor waits ~60s for cold start).
- One Docker image = FastAPI + static frontend. Secrets (API keys, R2 creds) via platform
  secret manager — **never in the repo**.

### Free-tier budget
| Service | Free tier | Used for |
|---|---|---|
| Cloudflare R2 | 10GB storage, zero egress fees | Raw PDFs (~50 files at avg 200MB... realistically capped by vector space first) |
| Qdrant Cloud | 1GB cluster | ~150–250k chunks (768-dim) — roughly 100–200k pages of indexed text |
| Gemini API | Free tier (RPM + daily caps) | Chat + embeddings |
| Groq API | Free tier | Chat fallback |
| HF Spaces | Free CPU Space | Hosting |
| **Total** | **$0/month** | |

When Qdrant's 1GB fills: oldest *public* documents are evicted (LRU by last-queried time);
private documents are never auto-evicted. Surface storage usage on an admin/stats page.

---

## 7. Ingestion Pipeline (detail)

1. **Upload**: client → FastAPI (streamed) → multipart upload to R2. Compute SHA-256 while
   streaming. If hash exists in the same scope → short-circuit to "already indexed."
2. **Parse**: PyMuPDF (`fitz`) extracts text **page by page** (never load the whole doc into
   memory). Pages with no extractable text are counted; if >80% of pages are textless, reject
   with "this looks like a scanned PDF — OCR coming in v2."
3. **Chunk**: recursive character splitting, ~1,000 chars with ~150 overlap, respecting
   paragraph boundaries. Each chunk carries metadata:
   `{doc_id, doc_name, page, scope, owner_id, sha256, created_at}`.
4. **Embed**: batched calls to Gemini embeddings, throttled under free RPM. Progress reported
   per batch. On quota exhaustion: persist remaining chunks, mark doc `PARTIALLY_INDEXED`,
   auto-resume when quota refreshes.
5. **Index**: upsert vectors + payload into Qdrant. Doc status → `READY`.

## 8. Retrieval Chain (detail)

1. Build scope filter from session + toggle (§F2).
2. Embed the question → vector search (top 20) + BM25 (top 20) → RRF fusion → top 8.
3. Prompt template: system instructions (answer ONLY from context, cite as [n], say "not
   covered" when unsure) + numbered chunks + chat history (last ~6 turns) + question.
4. Stream completion via Gemini → on 429, retry once → fail over to Groq.
5. Post-process: map [n] citations to chunk metadata for the source panel.

---

## 9. API Sketch

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/api/session` | Issue/refresh anonymous session ID |
| `POST` | `/api/upload?scope=public\|private` | Start ingestion; returns `doc_id` |
| `GET` | `/api/upload/{doc_id}/progress` | SSE stream of pipeline progress |
| `GET` | `/api/files?scope=...` | List visible files (public + own private) |
| `DELETE` | `/api/files/{doc_id}` | Delete own file (vectors + R2 object) |
| `POST` | `/api/chat` | Question + mode + include_public flag → SSE token stream + citations |
| `GET` | `/api/chats` | Session chat history |
| `GET` | `/api/stats` | Public stats: docs indexed, pages, questions answered |

---

## 10. UI / Design Direction

**Vibe**: dark, premium, "private intelligence library." Glassmorphism cards, one accent
gradient (aurora teal→violet — it's called *Aura*RAG), smooth micro-animations. Inter or
Space Grotesk typography. Must look great in a recruiter's 10-second skim.

Key screens:
1. **Landing/Library** — hero with the pitch ("Your documents are too big for ChatGPT.
   They're not too big for this."), public library grid with doc cards (name, pages, size,
   "indexed N days ago"), upload dropzone, zone switcher: 🌐 Public Library / 🔒 My Vault.
2. **Chat** — center column chat with streaming text; right panel = sources (chunk text,
   page, scope badge); per-conversation toggle "Include public library" when in vault mode.
3. **Upload progress** — animated pipeline stepper (Parse → Chunk → Embed → Ready) with live
   counts. This screen is the demo's "wow" moment — invest in it.
4. **Stats footer** — "📚 1,204,332 pages indexed · 💬 3,891 questions answered" (social proof).

Responsive (friends will open it on phones). Empty states and error states designed, not
default — e.g. empty vault: "Nothing here yet. Feed me a textbook. 🦉"

---

## 11. Milestones

| Phase | Deliverable | Definition of done |
|---|---|---|
| **0. Skeleton** (weekend) | FastAPI + static page deployed to HF Spaces | Live URL returns the page |
| **1. Core RAG** (week 1–2) | Upload small PDF → ask → cited answer. Single zone, Ollama local | Works end-to-end locally |
| **2. Cloud spine** (week 2–3) | R2 + Qdrant + Gemini wired in; deployed and working on the live URL | A friend can use it |
| **3. Two zones** (week 3–4) | Sessions, public/private, scope filtering, include-public toggle | Two browsers can't see each other's vaults |
| **4. Big files** (week 4–5) | Streamed 200MB ingestion, progress UI, dedup, resume-on-quota | A 200MB PDF indexes without OOM |
| **5. Polish** (week 5–6) | Hybrid search, Groq failover, rate limits, full visual design | The "GO CRAZY" version |
| **6. Launch** | README with architecture diagram + GIF demo, share with friends | 10 real users |

Each phase is shippable. If life happens, stopping after Phase 3 is still a strong project.

## 12. v2 Roadmap (the "ask me about my roadmap" interview answer)

- **Real auth** (Supabase Auth / Google sign-in) + "claim your anonymous vault" migration.
- **OCR** for scanned PDFs (Tesseract / PaddleOCR) — unlocks the truly huge files.
- **More formats**: DOCX, PPTX, EPUB, TXT, Markdown.
- **Reranker** (e.g. a cross-encoder) between retrieval and prompt for sharper citations.
- **Eval harness**: a golden Q&A set per test document; CI fails if retrieval quality regresses.
- **Shareable vault links** (read-only access to a private collection).
- Raise the cap toward 2GB with a background job queue.

## 13. Risks & Mitigations

| Risk | Mitigation |
|---|---|
| Friends drain Gemini free quota day one | Per-session rate limits + Groq failover + budget guard (§F6) |
| Qdrant 1GB fills up | LRU eviction of public docs; stats page shows usage |
| 200MB PDF OOMs the free host | Page-streamed parsing; never hold full doc in RAM; load-test with a big file in Phase 4 |
| Public zone gets abusive/illegal uploads | v1: PDF-only + size cap + a "report" button + admin delete endpoint. Add Gemini-based content screen if it becomes real |
| Free-tier limits/models change | All providers behind one interface; model names + limits in config, verified at build time |
| Cookie-based privacy is weak | Clearly labeled in UI; real auth is the headline v2 item |

## 14. Success Metrics

- ✅ Deployed at a public URL, $0/month
- ✅ A 200MB PDF ingests successfully with visible progress
- ✅ Two different browsers cannot access each other's private vaults
- ✅ Answers carry correct page-level citations (spot-check 20 questions)
- ✅ 10 friends used it; at least one said "wait, you built this?"
- ✅ README good enough that a recruiter understands the architecture in 90 seconds
