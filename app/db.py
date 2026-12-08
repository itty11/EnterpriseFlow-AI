"""SQLAlchemy models and engine management.

Two engines: a read/write one and a read-only one. The agent's read tools only ever use the
read-only engine (a separate DB role on PostgreSQL, PRAGMA query_only on SQLite).
"""
from __future__ import annotations

import contextlib
import logging
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from . import config

log = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[str] = mapped_column(String(24), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    tier: Mapped[str] = mapped_column(String(20), default="STANDARD")


class Complaint(Base):
    __tablename__ = "complaints"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    category: Mapped[str] = mapped_column(String(20), index=True)
    original_priority: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), index=True)
    description: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    resolution_deadline: Mapped[datetime] = mapped_column(DateTime)
    department: Mapped[str] = mapped_column(String(40))
    escalation_level: Mapped[int] = mapped_column(Integer, default=0)
    previous_actions: Mapped[str | None] = mapped_column(Text, nullable=True)
    sentiment: Mapped[str | None] = mapped_column(String(10), nullable=True)
    customer: Mapped[Customer] = relationship()


class User(Base):
    __tablename__ = "users"
    username: Mapped[str] = mapped_column(String(40), primary_key=True)
    role: Mapped[str] = mapped_column(String(20))  # viewer | analyst | manager | admin
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)


class AgentRun(Base):
    __tablename__ = "agent_runs"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    username: Mapped[str] = mapped_column(String(40))
    request: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24))
    plan: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    report: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class ToolCall(Base):
    __tablename__ = "tool_calls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str | None] = mapped_column(String(16), index=True, nullable=True)
    username: Mapped[str] = mapped_column(String(40))
    tool: Mapped[str] = mapped_column(String(40))
    args: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    ok: Mapped[int] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    ts: Mapped[datetime] = mapped_column(DateTime)


class Approval(Base):
    __tablename__ = "approvals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|approved|rejected|expired
    requested_by: Mapped[str] = mapped_column(String(40))
    decided_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AuditLog(Base):
    """Append-only, hash-chained: each row's hash covers the previous row's hash."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[str] = mapped_column(String(40))
    actor: Mapped[str] = mapped_column(String(40))
    action: Mapped[str] = mapped_column(String(60))
    run_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    details: Mapped[dict] = mapped_column(JSON)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))


class Outbox(Base):
    """Mock 'send' target: approved escalations land here instead of going to a real mail server."""
    __tablename__ = "outbox"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    approval_id: Mapped[int] = mapped_column(Integer, index=True)
    recipient: Mapped[str] = mapped_column(String(120))
    subject: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime)


_engine = None
_ro_engine = None
_Session = None
_RoSession = None


def _make_engine(url: str, readonly: bool = False):
    kw = {"connect_args": {"check_same_thread": False}} if url.startswith("sqlite") else {"pool_pre_ping": True}
    eng = create_engine(url, **kw)
    if readonly and url.startswith("sqlite"):
        @event.listens_for(eng, "connect")
        def _query_only(dbapi_conn, _rec):  # pragma: no cover - trivial
            dbapi_conn.execute("PRAGMA query_only = ON")
    return eng


def init_db(url: str | None = None, ro_url: str | None = None, create: bool = True) -> None:
    global _engine, _ro_engine, _Session, _RoSession
    url = url or config.database_url()
    ro_url = ro_url or config.readonly_database_url()
    _engine = _make_engine(url)
    _Session = sessionmaker(_engine, expire_on_commit=False)
    if create:
        Base.metadata.create_all(_engine)
    if ro_url:
        _ro_engine = _make_engine(ro_url, readonly=True)
        if url.startswith("postgresql") and create:
            _grant_readonly(ro_url)
    elif url.startswith("sqlite"):
        _ro_engine = _make_engine(url, readonly=True)
    else:
        log.warning("READONLY_DATABASE_URL not set: agent read tools will use the read/write role")
        _ro_engine = _engine
    _RoSession = sessionmaker(_ro_engine, expire_on_commit=False)


def _grant_readonly(ro_url: str) -> None:
    role = make_url(ro_url).username
    try:
        with _engine.begin() as conn:
            conn.execute(text(f'GRANT SELECT ON customers, complaints TO "{role}"'))
    except Exception as exc:  # role may not exist in dev
        log.warning("could not grant read-only access: %s", exc)


@contextlib.contextmanager
def session():
    s = _Session()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


@contextlib.contextmanager
def ro_session():
    s = _RoSession()
    try:
        yield s
    finally:
        s.close()
