"""FastAPI service. Auth: X-API-Key header (demo keys; swap for OAuth/JWT in production)."""
from __future__ import annotations

import contextlib
import logging
import os
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import analysis, approvals, config, db, graph, rag, security, seed
from .tools import PermissionDenied, ToolContext, ToolError, call_tool

log = logging.getLogger("enterpriseflow")


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    security.seed_users()
    if os.getenv("AUTO_SEED", "true").lower() == "true":
        log.info("seed: %s", seed.seed(int(os.getenv("SEED_COMPLAINTS", "2000")), as_of=config.now()))
    rag.get_index()  # build or load the FAISS index at startup
    yield


app = FastAPI(title="EnterpriseFlow AI", version="1.0", lifespan=lifespan)


# --- auth --------------------------------------------------------------------------------------------


def current_user(x_api_key: str | None = Header(default=None)) -> dict:
    user = security.authenticate(x_api_key)
    if user is None:
        raise HTTPException(401, "missing or invalid X-API-Key")
    return user


def require(*roles: str):
    def dep(user: dict = Depends(current_user)) -> dict:
        if user["role"] not in roles:
            raise HTTPException(403, f"requires role: {', '.join(roles)}")
        return user
    return dep


STAFF = ("analyst", "manager", "admin")


# --- models ------------------------------------------------------------------------------------------


class RunBody(BaseModel):
    request: str = Field(min_length=3, max_length=2000)


class AskBody(BaseModel):
    question: str = Field(min_length=3, max_length=500)


class DecideBody(BaseModel):
    decision: Literal["approve", "reject"]
    note: str | None = Field(None, max_length=500)


# --- endpoints ---------------------------------------------------------------------------------------


@app.get("/health")
def health():
    return {"status": "ok", "llm": "anthropic" if graph.llm.available() else "none"}


@app.get("/me")
def me(user: dict = Depends(current_user)):
    return user


@app.post("/agent/run")
def agent_run(body: RunBody, user: dict = Depends(require(*STAFF))):
    try:
        return graph.run_request(body.request, user)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/policy/ask")
def policy_ask(body: AskBody, user: dict = Depends(current_user)):
    ctx = ToolContext(user=user)
    results = call_tool("search_policy", {"query": body.question, "k": 4}, ctx)
    return rag.compose_answer(body.question, results)


@app.get("/stats")
def stats(_user: dict = Depends(require(*STAFF))):
    return analysis.dashboard_stats()


@app.get("/runs")
def runs(limit: int = 50, _user: dict = Depends(require(*STAFF))):
    with db.session() as s:
        rows = s.execute(select(db.AgentRun).order_by(db.AgentRun.created_at.desc(), db.AgentRun.id)
                         .limit(min(limit, 200))).scalars().all()
    return [{"run_id": r.id, "user": r.username, "request": r.request, "status": r.status,
             "duration_ms": r.duration_ms, "steps": (r.result or {}).get("steps"),
             "tool_calls": (r.result or {}).get("tool_calls"),
             "tokens": {"input": r.input_tokens, "output": r.output_tokens},
             "created_at": r.created_at.isoformat()} for r in rows]


@app.get("/runs/{run_id}")
def run_detail(run_id: str, _user: dict = Depends(require(*STAFF))):
    with db.session() as s:
        r = s.get(db.AgentRun, run_id)
        if r is None:
            raise HTTPException(404, "run not found")
        calls = s.execute(select(db.ToolCall).where(db.ToolCall.run_id == run_id).order_by(db.ToolCall.id)).scalars().all()
    return {"run_id": r.id, "status": r.status, "request": r.request, "plan": r.plan, "answer": r.answer,
            "report": r.report, "result": r.result,
            "tool_calls": [{"tool": c.tool, "ok": bool(c.ok), "error": c.error, "ms": c.duration_ms} for c in calls]}


@app.get("/approvals")
def get_approvals(status: str | None = None, _user: dict = Depends(require("manager", "admin", "analyst"))):
    return approvals.list_approvals(status)


@app.post("/approvals/{approval_id}/decide")
def decide(approval_id: int, body: DecideBody, user: dict = Depends(require("manager", "admin"))):
    try:
        return approvals.decide(approval_id, body.decision, body.note, user)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ValueError, ToolError) as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/audit")
def audit_log(limit: int = 100, _user: dict = Depends(require("manager", "admin"))):
    with db.session() as s:
        rows = s.execute(select(db.AuditLog).order_by(db.AuditLog.id.desc()).limit(min(limit, 500))).scalars().all()
    return [{"id": r.id, "ts": r.ts, "actor": r.actor, "action": r.action, "run_id": r.run_id,
             "details": r.details} for r in rows]


@app.get("/audit/verify")
def audit_verify(_user: dict = Depends(require("manager", "admin"))):
    return security.verify_audit_chain()


@app.get("/outbox")
def outbox(_user: dict = Depends(require("manager", "admin"))):
    with db.session() as s:
        rows = s.execute(select(db.Outbox).order_by(db.Outbox.id.desc()).limit(50)).scalars().all()
    return [{"id": r.id, "approval_id": r.approval_id, "recipient": r.recipient, "subject": r.subject,
             "created_at": r.created_at.isoformat()} for r in rows]
