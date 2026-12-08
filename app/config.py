"""Central configuration. Values are read lazily so tests can override env vars."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
POLICY_DIR = BASE_DIR / "data" / "policies"

_clock_override: datetime | None = None


def set_clock(dt: datetime | None) -> None:
    """Freeze (or unfreeze with None) the application clock. Used by tests and evaluation."""
    global _clock_override
    _clock_override = dt


def now() -> datetime:
    """Naive UTC 'now'. Every age/overdue calculation uses this, never datetime.now() directly."""
    if _clock_override is not None:
        return _clock_override
    if os.getenv("AS_OF"):
        return datetime.fromisoformat(os.environ["AS_OF"])
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def database_url() -> str:
    return os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR / 'enterpriseflow.db'}")


def readonly_database_url() -> str | None:
    return os.getenv("READONLY_DATABASE_URL") or None


def index_dir() -> Path:
    return Path(os.getenv("INDEX_DIR", str(BASE_DIR / "index")))


def llm_provider() -> str:
    return os.getenv("LLM_PROVIDER", "none").lower()  # none | anthropic


def anthropic_model() -> str:
    return os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")


def embeddings_backend() -> str:
    return os.getenv("EMBEDDINGS_BACKEND", "auto").lower()  # auto | sbert | hash


def embedding_model() -> str:
    return os.getenv("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2")


def sentiment_backend() -> str:
    return os.getenv("SENTIMENT_BACKEND", "lexicon").lower()  # lexicon | hf


def approval_ttl_hours() -> int:
    return int(os.getenv("APPROVAL_TTL_HOURS", "72"))


def max_request_chars() -> int:
    return int(os.getenv("MAX_REQUEST_CHARS", "2000"))
