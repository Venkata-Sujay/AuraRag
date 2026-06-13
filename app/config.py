"""Central configuration — everything tunable lives in environment variables (.env)."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "aura.db"
FILES_DIR = DATA_DIR / "files"
FILES_DIR.mkdir(parents=True, exist_ok=True)
TMP_DIR = DATA_DIR / "tmp"
TMP_DIR.mkdir(parents=True, exist_ok=True)

# --- Limits ---
MAX_FILE_MB = int(os.getenv("MAX_FILE_MB", "200"))
MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024
QUESTIONS_PER_HOUR = int(os.getenv("QUESTIONS_PER_HOUR", "15"))
RETENTION_DAYS = int(os.getenv("RETENTION_DAYS", "10"))  # 0 disables auto-expiry

# --- Ingestion: accepted file types & OCR ---
ALLOWED_EXTENSIONS = {
    ".pdf", ".docx", ".pptx", ".txt", ".md", ".markdown",
    ".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp", ".webp",
}
# OCR reads pages that have no text layer (scanned PDFs, images). It's CPU-slow,
# so it only runs on textless pages — digital PDFs never pay for it.
OCR_ENABLED = os.getenv("OCR_ENABLED", "1").lower() not in ("0", "false", "no", "")
OCR_DPI = int(os.getenv("OCR_DPI", "200"))  # render resolution for scanned PDF pages

# --- Chunking / retrieval ---
CHUNK_SIZE = int(os.getenv("CHUNK_SIZE", "1000"))
CHUNK_OVERLAP = int(os.getenv("CHUNK_OVERLAP", "150"))
TOP_K = int(os.getenv("TOP_K", "8"))
CANDIDATES_PER_RETRIEVER = int(os.getenv("CANDIDATES_PER_RETRIEVER", "20"))

# --- Provider keys / endpoints ---
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")

GEMINI_CHAT_MODEL = os.getenv("GEMINI_CHAT_MODEL", "gemini-2.5-flash")
GEMINI_EMBED_MODEL = os.getenv("GEMINI_EMBED_MODEL", "gemini-embedding-001")
GROQ_CHAT_MODEL = os.getenv("GROQ_CHAT_MODEL", "llama-3.3-70b-versatile")
OLLAMA_CHAT_MODEL = os.getenv("OLLAMA_CHAT_MODEL", "llama3.2")
OLLAMA_EMBED_MODEL = os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text")

# --- Provider selection (auto = pick based on which keys exist) ---
CHAT_PROVIDER = os.getenv("CHAT_PROVIDER", "auto").lower()
if CHAT_PROVIDER == "auto":
    CHAT_PROVIDER = "gemini" if GEMINI_API_KEY else ("groq" if GROQ_API_KEY else "ollama")

CHAT_FALLBACK = os.getenv("CHAT_FALLBACK", "auto").lower()
if CHAT_FALLBACK == "auto":
    CHAT_FALLBACK = "groq" if (GROQ_API_KEY and CHAT_PROVIDER != "groq") else ""

EMBED_PROVIDER = os.getenv("EMBED_PROVIDER", "auto").lower()
if EMBED_PROVIDER == "auto":
    # Local-first: embeddings run in-process (no API key, no quota, no rate limit),
    # which is what makes huge documents indexable on a free host. Gemini/Ollama
    # stay available by setting EMBED_PROVIDER explicitly.
    EMBED_PROVIDER = "local"

# Local embedding model (fastembed/ONNX — CPU-friendly, ships small & fast).
LOCAL_EMBED_MODEL = os.getenv("LOCAL_EMBED_MODEL", "BAAI/bge-small-en-v1.5")
# Where fastembed caches model weights; baked into the Docker image at build time.
LOCAL_EMBED_CACHE = os.getenv("FASTEMBED_CACHE_PATH", str(BASE_DIR / ".fastembed_cache"))

# Embedding dimensionality is model-dependent (bge-small = 384, Gemini = 768).
_DEFAULT_EMBED_DIM = {"local": 384, "gemini": 768, "ollama": 768, "fake": 768}
EMBED_DIM = int(os.getenv("EMBED_DIM", str(_DEFAULT_EMBED_DIM.get(EMBED_PROVIDER, 768))))

# Local embedding has no network hop or rate limit, so it runs in big, sleepless
# batches; API providers stay throttled to respect free-tier RPM caps.
_LOCAL_EMBED = EMBED_PROVIDER in ("local", "fake")
EMBED_BATCH_SIZE = int(os.getenv("EMBED_BATCH_SIZE", "256" if _LOCAL_EMBED else "32"))
EMBED_SLEEP_SECONDS = float(os.getenv("EMBED_SLEEP_SECONDS", "0" if _LOCAL_EMBED else "0.6"))

# --- Vector store (empty QDRANT_URL = embedded local Qdrant under data/qdrant) ---
QDRANT_URL = os.getenv("QDRANT_URL", "")
QDRANT_API_KEY = os.getenv("QDRANT_API_KEY", "")
# Collection name encodes provider+dim so switching embedders can't poison an index.
QDRANT_COLLECTION = os.getenv("QDRANT_COLLECTION", f"aura_{EMBED_PROVIDER}_{EMBED_DIM}")

# --- Raw file storage: local | r2 | none ---
STORAGE_BACKEND = os.getenv("STORAGE_BACKEND", "local").lower()
R2_ACCOUNT_ID = os.getenv("R2_ACCOUNT_ID", "")
R2_ACCESS_KEY_ID = os.getenv("R2_ACCESS_KEY_ID", "")
R2_SECRET_ACCESS_KEY = os.getenv("R2_SECRET_ACCESS_KEY", "")
R2_BUCKET = os.getenv("R2_BUCKET", "aurarag")
