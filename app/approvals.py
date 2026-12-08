"""Human-in-the-loop approval service.

Rules: only manager/admin may decide; the requester may not approve their own request
(maker-checker); pending requests expire after APPROVAL_TTL_HOURS; execution is idempotent.
Only this module ever enables write tools (ctx.write_enabled=True), and only after an approval.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from . import config, db, security
from .tools import PermissionDenied, ToolContext, call_tool


def list_approvals(status: str | None = None) -> list[dict]:
    with db.session() as s:
        q = select(db.Approval).order_by(db.Approval.id.desc())
        if status:
            q = q.where(db.Approval.status == status)
        rows = s.execute(q.limit(200)).scalars().all()
    return [{"id": a.id, "run_id": a.run_id, "status": a.status, "requested_by": a.requested_by,
             "decided_by": a.decided_by, "note": a.note, "created_at": a.created_at.isoformat(),
             "executed": a.executed_at is not None, "complaints": len(a.payload["complaint_ids"]),
             "report": a.payload["report"]} for a in rows]


def decide(approval_id: int, decision: str, note: str | None, actor: dict) -> dict:
    if actor["role"] not in ("manager", "admin"):
        raise PermissionDenied("only managers and admins can decide approvals")
    expired = False
    with db.session() as s:
        ap = s.get(db.Approval, approval_id)
        if ap is None:
            raise LookupError(f"approval {approval_id} not found")
        if ap.status != "pending":
            raise ValueError(f"approval already {ap.status}")
        if ap.requested_by == actor["username"]:
            raise PermissionDenied("maker-checker: you cannot decide your own request")
        if config.now() - ap.created_at > timedelta(hours=config.approval_ttl_hours()):
            ap.status, expired = "expired", True
        else:
            ap.status = "approved" if decision == "approve" else "rejected"
            ap.decided_by, ap.decided_at, ap.note = actor["username"], config.now(), note
    if expired:
        security.audit(actor["username"], "approval_expired", None, approval_id=approval_id)
        raise ValueError("approval expired; prepare the escalation again")
    security.audit(actor["username"], f"approval_{ap.status}", ap.run_id, approval_id=approval_id, note=note)
    result = None
    if decision == "approve":
        ctx = ToolContext(user=actor, run_id=ap.run_id, write_enabled=True)
        result = call_tool("submit_escalation", {"approval_id": approval_id}, ctx)
    return {"approval_id": approval_id, "status": ap.status, "execution": result}
