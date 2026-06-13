"""Per-session quotas — protects the free LLM tier from enthusiastic friends."""
from . import config, db


def take(session_id: str, kind: str):
    """kind: 'chat' (per hour). Returns (allowed, retry_after_s)."""
    return db.quota_take(session_id, "chat", config.QUESTIONS_PER_HOUR, 3600)
