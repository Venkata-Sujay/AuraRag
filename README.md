---
title: AuraRAG
emoji: 📚
colorFrom: red
colorTo: pink
sdk: docker
app_port: 7860
pinned: false
short_description: Cited answers from big PDFs, Word, PPT & scanned docs
---

# ✦ AuraRAG

**Your documents are too big for ChatGPT. They're not too big for this.**

[![Live demo](https://img.shields.io/badge/▶%20live%20demo-venkatasujay--aurarag.hf.space-b9573a?style=flat-square)](https://venkatasujay-aurarag.hf.space)
&nbsp;
![Python](https://img.shields.io/badge/Python-3.11-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![Qdrant](https://img.shields.io/badge/Qdrant-DC244C?style=flat-square&logo=qdrant&logoColor=white)
![🤗 Spaces](https://img.shields.io/badge/🤗%20Spaces-live-FFD21E?style=flat-square)

> **▶ Try it live:** https://venkatasujay-aurarag.hf.space

A context-aware document search engine (RAG) that ingests **PDF, Word, PowerPoint, text,
and scanned/image documents up to 200 MB**, indexes them with hybrid vector + BM25
retrieval, and answers natural-language questions with **page-level citations** — running
entirely on free-tier infrastructure ($0/month).

> Full product spec: [PRD.md](PRD.md)

## Features

- 📂 **Many formats** — PDF, DOCX, PPTX, TXT/Markdown, and images; **OCR** reads scanned
  pages that have no text layer (runs only where needed, so digital docs stay fast)
- 🧠 **Local embeddings** — text is vectorized in-process with a small ONNX model
  (fastembed / `bge-small`): no embedding API, no quota, no rate limits, works offline
- 🌐 **Public Library** + 🔒 **private Vault**, with a per-question "include public" toggle
- 📎 **Cited answers** — every claim links to the exact passage and page number
- ⚡ **Streaming** — token-by-token answers and a live ingestion pipeline
  (parse → chunk → embed → ready)
- 🔍 **Hybrid retrieval** — semantic vector search + BM25 keyword (SQLite FTS5), fused
  with Reciprocal Rank Fusion
- 🔁 **Multi-provider chat with failover** — Gemini (primary) → Groq (fallback),
  Ollama for local dev, all behind one interface
- 🛡️ **Quota protection** — per-session rate limits so free tiers survive launch day
- ♻️ **Self-healing** — rebuilds its metadata DB from vector-store payloads after an
  ephemeral-disk wipe (free-hosting reality)

## Architecture

```
Browser (custom SPA: chat, upload, citations)
        │  REST + SSE
FastAPI backend ──► ingest: parsers (PDF / DOCX / PPTX / TXT / OCR) → chunker
        │                   → local embeddings (fastembed/ONNX) → index
        │           retrieval: vector + BM25 → RRF → prompt → LLM
        ├── Qdrant   (vectors — embedded local in dev, free Qdrant Cloud 1GB deployed)
        ├── SQLite   (metadata, FTS5/BM25, chat history, quotas)
        └── Gemini / Groq / Ollama   (chat only — embeddings run locally, no API)
```

## Quickstart (Windows)

```powershell
# 1. create a virtualenv and install dependencies
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt

# 2. configure
copy .env.example .env
# edit .env — set GEMINI_API_KEY for chat (free: https://aistudio.google.com/apikey)
#   embeddings already run locally, no key needed

# 3. run
.venv\Scripts\python -m uvicorn app.main:app --reload
# open http://127.0.0.1:8000
```

No Gemini key? Set `CHAT_PROVIDER=fake` in `.env` to exercise the full pipeline with canned
answers (embeddings still run for real, locally), or run Ollama for real local chat.

## Configuration

Everything lives in `.env` — see [.env.example](.env.example) for the full annotated list.
The important ones:

| Variable | Purpose |
|---|---|
| `GEMINI_API_KEY` | Chat (primary). **Embeddings run locally — no key needed** |
| `GROQ_API_KEY` | Automatic chat fallback when Gemini quota runs out |
| `EMBED_PROVIDER` | `local` (default, in-process ONNX) / `gemini` / `ollama` |
| `OCR_ENABLED` | Read scanned pages & images via OCR (default on) |
| `QDRANT_URL` / `QDRANT_API_KEY` | Empty = embedded local Qdrant; set for free Qdrant Cloud |
| `STORAGE_BACKEND` | `local` / `r2` / `none` (raw files aren't needed to answer) |
| `MAX_FILE_MB` | Upload cap (default 200) |
| `QUESTIONS_PER_HOUR` | Per-session chat rate limit |
| `RETENTION_DAYS` | Auto-delete documents this many days after upload (default 10, 0 = keep) |

## Deployment (free)

1. **Qdrant Cloud** — create a free 1GB cluster, set `QDRANT_URL` + `QDRANT_API_KEY`
   (keeps uploaded docs alive across Space restarts).
2. **Hugging Face Spaces** — create a **Docker Space**, push this repo, and add your
   secrets in the Space settings: `GEMINI_API_KEY` (+ optional `GROQ_API_KEY`),
   `QDRANT_URL`, `QDRANT_API_KEY`, and `STORAGE_BACKEND=none`.

The included [Dockerfile](Dockerfile) installs the OCR system libraries and **bakes the
embedding model into the image** so cold starts don't re-download it. It listens on port
7860 (HF's default). No embedding API and no Cloudflare R2 are required.

> Embedded local Qdrant locks its data directory — single process only. Run uvicorn with
> one worker (the default), and use Qdrant Cloud for anything deployed.

## Smoke test

With the server running (any provider, including `CHAT_PROVIDER=fake`):

```powershell
.venv\Scripts\python scripts\smoke_test.py http://127.0.0.1:8000
```

Generates a small PDF, uploads it, follows ingestion progress, asks a question, and checks
the answer stream and stats. For an offline check of every format + OCR + the local
embedder, run `scripts\verify_changes.py`.
