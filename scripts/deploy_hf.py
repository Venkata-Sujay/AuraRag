r"""One-shot deploy to a Hugging Face Docker Space.

Reads secrets from the environment (never hard-coded), creates/updates the Space,
uploads the app, and registers the API keys as encrypted Space secrets.

Required env:
  HF_TOKEN          Hugging Face WRITE token (https://huggingface.co/settings/tokens)
  QDRANT_URL        Qdrant Cloud cluster URL  (https://...cloud.qdrant.io:6333)
  QDRANT_API_KEY    Qdrant Cloud API key
Optional env:
  GEMINI_API_KEY    chat (falls back to whatever is in .env)
  GROQ_API_KEY      chat fallback
  SPACE_ID          target repo id (default: <your-username>/aurarag)

Usage (PowerShell):
  $env:HF_TOKEN="hf_..."; $env:QDRANT_URL="https://...:6333"; $env:QDRANT_API_KEY="..."
  .venv\Scripts\python scripts\deploy_hf.py
"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from huggingface_hub import HfApi

load_dotenv(Path(__file__).resolve().parent.parent / ".env")  # picks up GEMINI_API_KEY etc.

UPLOAD_IGNORE = [
    ".venv/*", "venv/*", "data*/*", ".fastembed_cache/*", ".smoke/*",
    ".claude/*", ".env", ".git/*", "*.pyc", "*/__pycache__/*", "*__pycache__/*",
    ".vscode/*", ".idea/*", "*.output",
]


def need(key: str) -> str:
    val = os.environ.get(key, "").strip()
    if not val:
        sys.exit(f"ERROR: environment variable {key} is required but not set.")
    return val


def main():
    token = need("HF_TOKEN")
    api = HfApi(token=token)

    user = api.whoami()["name"]
    repo_id = os.environ.get("SPACE_ID", f"{user}/aurarag").strip()
    root = Path(__file__).resolve().parent.parent

    print(f"→ Deploying to Space:  https://huggingface.co/spaces/{repo_id}")

    api.create_repo(repo_id, repo_type="space", space_sdk="docker",
                    exist_ok=True, private=False)
    print("  • space ready")

    # Set config + secrets BEFORE the upload so the first build sees them.
    secrets = {
        "GEMINI_API_KEY": os.environ.get("GEMINI_API_KEY", "").strip(),
        "GROQ_API_KEY": os.environ.get("GROQ_API_KEY", "").strip(),
        "QDRANT_URL": need("QDRANT_URL"),
        "QDRANT_API_KEY": need("QDRANT_API_KEY"),
    }
    for k, v in secrets.items():
        if v:
            api.add_space_secret(repo_id, k, v)
            print(f"  • secret set: {k}")
    api.add_space_variable(repo_id, "STORAGE_BACKEND", "none")
    print("  • variable set: STORAGE_BACKEND=none")

    print("  • uploading app (this skips .venv/data/secrets)…")
    api.upload_folder(
        repo_id=repo_id, repo_type="space", folder_path=str(root),
        ignore_patterns=UPLOAD_IGNORE, commit_message="Deploy AuraRAG",
    )
    print("  • upload complete — HF is now building the Docker image (~10 min).")
    print(f"\nDONE. Watch the build & open it here:\n  https://huggingface.co/spaces/{repo_id}")


if __name__ == "__main__":
    main()
