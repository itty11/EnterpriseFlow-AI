from datetime import datetime

import pytest

AS_OF = datetime(2026, 12, 1, 12, 0, 0)
ALICE = {"username": "alice", "role": "analyst"}
BOB = {"username": "bob", "role": "manager"}
CAROL = {"username": "carol", "role": "admin"}
DAVE = {"username": "dave", "role": "viewer"}


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("INDEX_DIR", str(tmp_path / "index"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 't.db'}")
    monkeypatch.setenv("EMBEDDINGS_BACKEND", "hash")
    monkeypatch.setenv("LLM_PROVIDER", "none")
    from app import config, db, rag, security, seed
    rag.reset_cache()
    config.set_clock(AS_OF)
    db.init_db()
    security.seed_users()
    seed.seed(300, as_of=AS_OF)
    yield
    config.set_clock(None)
