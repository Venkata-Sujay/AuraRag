"""Raw-file storage backends: local disk (dev), Cloudflare R2 (deployed), or none.

The original PDF isn't needed to answer questions (the index is), so "none" is a
valid choice that keeps deployed disks empty.
"""
import shutil
from pathlib import Path

from . import config


def _r2():
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=f"https://{config.R2_ACCOUNT_ID}.r2.cloudflarestorage.com",
        aws_access_key_id=config.R2_ACCESS_KEY_ID,
        aws_secret_access_key=config.R2_SECRET_ACCESS_KEY,
        region_name="auto",
    )


def save_file(doc_id: str, tmp_path: Path):
    """Persist (or discard) the uploaded temp file once indexing succeeds.
    The original extension is preserved (uploads are no longer PDF-only)."""
    ext = Path(tmp_path).suffix.lower() or ".bin"
    if config.STORAGE_BACKEND == "local":
        shutil.move(str(tmp_path), str(config.FILES_DIR / f"{doc_id}{ext}"))
    elif config.STORAGE_BACKEND == "r2":
        _r2().upload_file(str(tmp_path), config.R2_BUCKET, f"{doc_id}{ext}")
        tmp_path.unlink(missing_ok=True)
    else:  # none
        tmp_path.unlink(missing_ok=True)


def delete_file(doc_id: str):
    # The stored extension varies by upload type, so match on the doc_id prefix.
    if config.STORAGE_BACKEND == "local":
        for p in config.FILES_DIR.glob(f"{doc_id}.*"):
            p.unlink(missing_ok=True)
    elif config.STORAGE_BACKEND == "r2":
        try:
            client = _r2()
            listed = client.list_objects_v2(Bucket=config.R2_BUCKET, Prefix=doc_id)
            for obj in listed.get("Contents", []):
                client.delete_object(Bucket=config.R2_BUCKET, Key=obj["Key"])
        except Exception:
            pass  # orphaned object in R2 is not worth failing the delete for
