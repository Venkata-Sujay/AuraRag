"""LLM provider abstraction: chat (streaming, with failover) + embeddings.

Providers: gemini (primary, free tier), groq (free fallback), ollama (local dev),
fake (keyless dev/test — canned answers, deterministic pseudo-embeddings).
Adding a provider = one streamer function + one dict entry.
"""
import hashlib
import json
import random
from typing import Iterator

import httpx

from . import config


class LLMError(Exception):
    pass


# ============================ chat ============================

_GENAI_CLIENT = None


def _gemini_client():
    # One shared client for the process: re-creating it per call lets the old
    # instance get garbage-collected and close the SDK's HTTP pool mid-pipeline
    # ("RuntimeError: Cannot send a request, as the client has been closed").
    global _GENAI_CLIENT
    if _GENAI_CLIENT is None:
        from google import genai
        _GENAI_CLIENT = genai.Client(api_key=config.GEMINI_API_KEY)
    return _GENAI_CLIENT


def _stream_gemini(system: str, history: list, user: str) -> Iterator[str]:
    from google.genai import types

    contents = [
        {"role": "user" if role == "user" else "model", "parts": [{"text": text}]}
        for role, text in history
    ]
    contents.append({"role": "user", "parts": [{"text": user}]})
    stream = _gemini_client().models.generate_content_stream(
        model=config.GEMINI_CHAT_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(system_instruction=system, temperature=0.2),
    )
    for event in stream:
        if event.text:
            yield event.text


def _stream_groq(system: str, history: list, user: str) -> Iterator[str]:
    from groq import Groq

    messages = [{"role": "system", "content": system}]
    messages += [
        {"role": "user" if role == "user" else "assistant", "content": text}
        for role, text in history
    ]
    messages.append({"role": "user", "content": user})
    stream = Groq(api_key=config.GROQ_API_KEY).chat.completions.create(
        model=config.GROQ_CHAT_MODEL, messages=messages, stream=True, temperature=0.2
    )
    for chunk in stream:
        delta = chunk.choices[0].delta.content
        if delta:
            yield delta


def _stream_ollama(system: str, history: list, user: str) -> Iterator[str]:
    messages = [{"role": "system", "content": system}]
    messages += [
        {"role": "user" if role == "user" else "assistant", "content": text}
        for role, text in history
    ]
    messages.append({"role": "user", "content": user})
    with httpx.stream(
        "POST",
        f"{config.OLLAMA_URL}/api/chat",
        json={"model": config.OLLAMA_CHAT_MODEL, "messages": messages, "stream": True},
        timeout=300,
    ) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line:
                continue
            data = json.loads(line)
            part = data.get("message", {}).get("content")
            if part:
                yield part
            if data.get("done"):
                break


def _stream_fake(system: str, history: list, user: str) -> Iterator[str]:
    yield "**(fake provider)** I found relevant passages in your documents [1]. "
    yield "This is a canned dev/test answer — set `GEMINI_API_KEY` in `.env` "
    yield "(or run Ollama) to get real answers."


_CHAT_PROVIDERS = {
    "gemini": _stream_gemini,
    "groq": _stream_groq,
    "ollama": _stream_ollama,
    "fake": _stream_fake,
}


def stream_chat(system: str, history: list, user: str) -> Iterator[str]:
    """Stream from the primary provider; fail over to the fallback only if the
    primary died before producing any output (a mid-stream switch would produce
    a frankenstein answer)."""
    chain = [config.CHAT_PROVIDER]
    if config.CHAT_FALLBACK and config.CHAT_FALLBACK != config.CHAT_PROVIDER:
        chain.append(config.CHAT_FALLBACK)

    errors = []
    for name in chain:
        streamer = _CHAT_PROVIDERS.get(name)
        if streamer is None:
            errors.append(f"{name}: unknown provider")
            continue
        yielded = False
        try:
            for token in streamer(system, history, user):
                yielded = True
                yield token
            return
        except Exception as e:
            if yielded:
                raise LLMError(f"{name} failed mid-answer: {e}") from e
            errors.append(f"{name}: {e}")
    raise LLMError("All LLM providers failed — " + " | ".join(errors))


# ============================ embeddings ============================

def embed_texts(texts: list[str], task: str = "document") -> list[list[float]]:
    if config.EMBED_PROVIDER == "local":
        return _embed_local(texts, task)
    if config.EMBED_PROVIDER == "gemini":
        return _embed_gemini(texts, task)
    if config.EMBED_PROVIDER == "fake":
        return _embed_fake(texts)
    return _embed_ollama(texts)


_LOCAL_EMBEDDER = None


def _local_embedder():
    # One shared model per process: loading the ONNX weights costs ~1s and a few
    # hundred MB, so re-creating it per batch would be ruinous.
    global _LOCAL_EMBEDDER
    if _LOCAL_EMBEDDER is None:
        from fastembed import TextEmbedding
        _LOCAL_EMBEDDER = TextEmbedding(
            model_name=config.LOCAL_EMBED_MODEL, cache_dir=config.LOCAL_EMBED_CACHE
        )
    return _LOCAL_EMBEDDER


def _embed_local(texts, task):
    model = _local_embedder()
    # bge-style models want an instruction prefix on the *query* side only;
    # fastembed's query_embed/passage_embed apply the right one. Fall back to the
    # generic embed() on older fastembed builds that lack those helpers.
    fn = getattr(model, "query_embed" if task == "query" else "passage_embed", None) or model.embed
    return [vec.tolist() for vec in fn(list(texts))]


def _embed_gemini(texts, task):
    from google.genai import types

    res = _gemini_client().models.embed_content(
        model=config.GEMINI_EMBED_MODEL,
        contents=texts,
        config=types.EmbedContentConfig(
            task_type="RETRIEVAL_DOCUMENT" if task == "document" else "RETRIEVAL_QUERY",
            output_dimensionality=config.EMBED_DIM,
        ),
    )
    return [e.values for e in res.embeddings]


def _embed_ollama(texts):
    r = httpx.post(
        f"{config.OLLAMA_URL}/api/embed",
        json={"model": config.OLLAMA_EMBED_MODEL, "input": texts},
        timeout=300,
    )
    r.raise_for_status()
    return r.json()["embeddings"]


def _embed_fake(texts):
    # Deterministic per-text vectors: identical text → identical vector, so the
    # full pipeline (upsert, filters, search) is exercisable without any API key.
    out = []
    for t in texts:
        seed = int.from_bytes(hashlib.sha256(t.encode()).digest()[:8], "big")
        rng = random.Random(seed)
        out.append([rng.uniform(-1, 1) for _ in range(config.EMBED_DIM)])
    return out
