"""Dev launcher: runs AuraRAG with keyless fake providers and a throwaway data dir.

Honors the PORT env var (used by the preview harness); defaults to 8001.
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

os.environ.setdefault("CHAT_PROVIDER", "fake")
os.environ.setdefault("EMBED_PROVIDER", "fake")
os.environ.setdefault("DATA_DIR", str(ROOT / ".smoke"))

import uvicorn

uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ.get("PORT", "8001")))
