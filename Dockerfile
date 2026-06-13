# AuraRAG — deployable to Hugging Face Spaces (Docker Space) or any container host.
FROM python:3.11-slim

WORKDIR /app

# System libs for OCR: opencv (rapidocr) needs libGL + glib; onnxruntime needs libgomp.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static

# Bake the local embedding model into the image so cold starts don't download it
# (HF Spaces restarts often). Keep this model name in sync with LOCAL_EMBED_MODEL.
ENV FASTEMBED_CACHE_PATH=/app/.fastembed_cache
RUN python -c "from fastembed import TextEmbedding; TextEmbedding(model_name='BAAI/bge-small-en-v1.5', cache_dir='/app/.fastembed_cache')"

# HF Spaces runs as a non-root user; keep runtime data + model cache writable.
ENV DATA_DIR=/data
RUN mkdir -p /data && chmod 777 /data && chmod -R 777 /app/.fastembed_cache

EXPOSE 7860
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "7860"]
