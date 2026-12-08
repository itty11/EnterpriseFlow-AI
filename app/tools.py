"""Controlled tools. The agent can ONLY act through this registry.

Guarantees enforced in call_tool():
  * unknown tools are rejected;                * the caller's role must be allowed for the tool;
  * arguments are validated by Pydantic;       * tools flagged writes=True need ctx.write_enabled,
    which only the approval service sets, after a human approved;
  * every call (success or failure) is logged to tool_calls.
There is no tool that accepts SQL text. Queries are built from a validated FilterSpec.
"""
from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta
from typing import Any, Callable

from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select

from . import config, db, rag, rules, security
from .domain import TERMINAL_STATUSES, UNRESOLVED
from .schemas import (ApprovalIdArgs, ComplaintIdArgs, ComplaintIdsArgs, EscalationArgs, FilterSpec,
                      PolicySearchArgs, RecurringArgs, ReportArgs, TextArgs)


class ToolError(Exception):
    pass


class PermissionDenied(ToolError):
    pass


@dataclass
class ToolContext:
    user: dict
    run_id: str | None = None
    write_enabled: bool = False
    calls: list[str] = field(default_factory=list)


@dataclass
class Tool:
    name: str
    description: str
    args_model: type[BaseModel]
    fn: Callable[[Any, ToolContext], Any]
    roles: set[str]
    writes: bool = False


REGISTRY: dict[str, Tool] = {}
_READERS = {"analyst", "manager", "admin"}


def tool(name: str, description: str, args_model: type[BaseModel], roles: set[str], writes: bool = False):
    def deco(fn):
        REGISTRY[name] = Tool(name, description, args_model, fn, roles, writes)
        return fn
    return deco


def _log(ctx: ToolContext, name: str, args: dict | None, ok: bool, error: str | None, ms: int) -> None:
    safe_args = args if args is not None and len(str(args)) < 2000 else {"_truncated": True,
                                                                            "keys": list((args or {}).keys())}
    with db.session() as s:
        s.add(db.ToolCall(run_id=ctx.run_id, username=ctx.user["username"], tool=name, args=_json_safe(safe_args),
                          ok=int(ok), error=error, duration_ms=ms, ts=config.now()))


def _json_safe(obj):
    import json
    return json.loads(json.dumps(obj, default=str))


def call_tool(name: str, raw_args: dict, ctx: ToolContext) -> Any:
    t0 = time.perf_counter()
    ctx.calls.append(name)
    t = REGISTRY.get(name)
    if t is None:
        _log(ctx, name, raw_args, False, "unknown_tool", 0)
        raise ToolError(f"unknown tool: {name}")
    try:
        if ctx.user["role"] not in t.roles:
            raise PermissionDenied(f"role '{ctx.user['role']}' may not call {name}")
        if t.writes and not ctx.write_enabled:
            raise PermissionDenied(f"{name} requires an approved action")
        try:
            args = t.args_model(**raw_args)
        except ValidationError as exc:
            raise ToolError(f"invalid arguments for {name}: {exc.errors()[0]['msg']}") from exc
        result = t.fn(args, ctx)
    except ToolError as exc:
        _log(ctx, name, raw_args, False, str(exc), int((time.perf_counter() - t0) * 1000))
        raise
    _log(ctx, name, raw_args, True, None, int((time.perf_counter() - t0) * 1000))
    return result


# --- helpers ----------------------------------------------------------------------------------------


def _conditions(f: FilterSpec, now: datetime) -> list:
    C = db.Complaint
    c = []
    if f.unresolved_only:
        c.append(C.status.in_(UNRESOLVED))
    if f.statuses:
        c.append(C.status.in_([s.value for s in f.statuses]))
    if f.priorities:
        c.append(C.original_priority.in_([p.value for p in f.priorities]))
    if f.categories:
        c.append(C.category.in_([x.value for x in f.categories]))
    if f.min_age_days is not None:  # age_days > N  <=>  created <= now - (N+1) days
        c.append(C.created_at <= now - timedelta(days=f.min_age_days + 1))
    if f.overdue_only:
        c += [C.status.in_(UNRESOLVED), C.resolution_deadline < now]
    if f.created_after:
        c.append(C.created_at >= datetime.combine(f.created_after, dtime.min))
    if f.created_before:
        c.append(C.created_at < datetime.combine(f.created_before + timedelta(days=1), dtime.min))
    if f.customer_tiers:
        c.append(db.Customer.tier.in_([t.value for t in f.customer_tiers]))
    return c


def _safe_description(desc: str) -> tuple[str, list[str]]:
    if security.scan_text(desc):
        return "[withheld: possible prompt-injection content]", ["possible_injection"]
    return security.redact_pii(desc)[:200], []


def _row(c: db.Complaint, cust: db.Customer, now: datetime) -> dict:
    desc, flags = _safe_description(c.description)
    age = rules.age_days(c.created_at, now)
    return {
        "id": c.id, "customer_id": c.customer_id, "customer_tier": cust.tier, "category": c.category,
        "original_priority": c.original_priority, "status": c.status, "age_days": age,
        "created_at": c.created_at.isoformat(), "resolution_deadline": c.resolution_deadline.isoformat(),
        "overdue": rules.is_overdue(c.status, c.resolution_deadline, now), "department": c.department,
        "escalation_level": c.escalation_level, "sentiment": c.sentiment, "description": desc, "flags": flags,
    }


# --- read tools -------------------------------------------------------------------------------------


@tool("search_complaints", "Retrieve complaint records matching a validated filter.", FilterSpec, _READERS)
def search_complaints(f: FilterSpec, ctx: ToolContext) -> dict:
    now = config.now()
    conds = _conditions(f, now)
    with db.ro_session() as s:
        base = select(db.Complaint, db.Customer).join(db.Customer, db.Complaint.customer_id == db.Customer.id)
        total = s.execute(select(func.count()).select_from(db.Complaint).join(
            db.Customer, db.Complaint.customer_id == db.Customer.id).where(*conds)).scalar_one()
        rows = s.execute(base.where(*conds).order_by(db.Complaint.created_at, db.Complaint.id)
                         .limit(f.limit)).all()
    items = [_row(c, cust, now) for c, cust in rows]
    return {"count": total, "returned": len(items), "truncated": total > len(items), "complaints": items,
            "as_of": now.isoformat()}


@tool("get_complaint_details", "Retrieve a single complaint with its history.", ComplaintIdArgs, _READERS)
def get_complaint_details(a: ComplaintIdArgs, ctx: ToolContext) -> dict:
    now = config.now()
    with db.ro_session() as s:
        row = s.execute(select(db.Complaint, db.Customer).join(
            db.Customer, db.Complaint.customer_id == db.Customer.id).where(db.Complaint.id == a.complaint_id)).first()
    if row is None:
        raise ToolError(f"complaint {a.complaint_id} not found")
    c, cust = row
    d = _row(c, cust, now)
    d["previous_actions"] = c.previous_actions
    return d


@tool("search_policy", "Search policy documents (role-filtered, with citations).", PolicySearchArgs,
      {"viewer", "analyst", "manager", "admin"})
def search_policy(a: PolicySearchArgs, ctx: ToolContext) -> list[dict]:
    return rag.search(a.query, role=ctx.user["role"], k=a.k)


@tool("classify_complaint", "Classify free text into a complaint category.", TextArgs, _READERS)
def classify_complaint(a: TextArgs, ctx: ToolContext) -> dict:
    return rules.classify_text(a.text)


@tool("calculate_priority", "Apply the transparent priority rules to complaints.", ComplaintIdsArgs, _READERS)
def calculate_priority(a: ComplaintIdsArgs, ctx: ToolContext) -> list[dict]:
    now = config.now()
    ids = list(dict.fromkeys(a.complaint_ids))
    out: list[dict] = []
    with db.ro_session() as s:
        for i in range(0, len(ids), 500):
            rows = s.execute(select(db.Complaint, db.Customer).join(
                db.Customer, db.Complaint.customer_id == db.Customer.id)
                .where(db.Complaint.id.in_(ids[i:i + 500]))).all()
            for c, cust in rows:
                age = rules.age_days(c.created_at, now)
                ps = rules.priority_score(c.original_priority, age,
                                          rules.is_overdue(c.status, c.resolution_deadline, now),
                                          cust.tier, c.escalation_level, c.sentiment)
                out.append({"id": c.id, **ps})
    return out


@tool("detect_recurring", "Count recurring issue patterns in a recent window vs the previous window.",
      RecurringArgs, _READERS)
def detect_recurring(a: RecurringArgs, ctx: ToolContext) -> dict:
    now = config.now()
    cur_start, prev_start = now - timedelta(days=a.window_days), now - timedelta(days=2 * a.window_days)
    with db.ro_session() as s:
        rows = s.execute(select(db.Complaint.id, db.Complaint.description, db.Complaint.created_at,
                                db.Complaint.category).where(db.Complaint.created_at >= prev_start)).all()
    cur, prev, examples = Counter(), Counter(), {}
    cats = Counter()
    for cid, desc, created, cat in rows:
        if security.scan_text(desc):
            continue  # never analyse suspected injection text
        for tag in rules.issue_tags(desc):
            if created >= cur_start:
                cur[tag] += 1
                examples.setdefault(tag, []).append(cid)
            else:
                prev[tag] += 1
        if created >= cur_start:
            cats[cat] += 1
    issues = []
    for tag, n in cur.most_common():
        p = prev.get(tag, 0)
        trend = None if p == 0 else round((n - p) / p * 100)
        issues.append({"issue": tag, "count": n, "previous_count": p, "trend_pct": trend,
                       "examples": examples[tag][:3]})
    return {"window_days": a.window_days, "issues": issues, "by_category": dict(cats)}


@tool("generate_report", "Generate a markdown report from analysis results.", ReportArgs, _READERS)
def generate_report(a: ReportArgs, ctx: ToolContext) -> str:
    from .analysis import build_report
    return build_report(a.title, a.analysis, a.recurring, a.policy)


# --- approval-gated tools ---------------------------------------------------------------------------


@tool("prepare_escalation", "Create a PENDING escalation request. Nothing is sent.", EscalationArgs, _READERS)
def prepare_escalation(a: EscalationArgs, ctx: ToolContext) -> dict:
    with db.ro_session() as s:
        found = set(s.execute(select(db.Complaint.id).where(db.Complaint.id.in_(a.complaint_ids))).scalars())
    missing = [i for i in a.complaint_ids if i not in found]
    if missing:
        raise ToolError(f"unknown complaint ids: {missing[:5]}")
    with db.session() as s:
        ap = db.Approval(run_id=ctx.run_id, status="pending", requested_by=ctx.user["username"],
                         payload={"complaint_ids": a.complaint_ids, "report": a.report_markdown, "note": a.note},
                         created_at=config.now())
        s.add(ap)
        s.flush()
        approval_id = ap.id
    security.audit(ctx.user["username"], "escalation_prepared", ctx.run_id, approval_id=approval_id,
                   complaints=len(a.complaint_ids))
    return {"approval_id": approval_id, "status": "pending", "complaints": len(a.complaint_ids)}


@tool("submit_escalation", "Execute an APPROVED escalation: update records and write to the outbox.",
      ApprovalIdArgs, {"manager", "admin"}, writes=True)
def submit_escalation(a: ApprovalIdArgs, ctx: ToolContext) -> dict:
    now = config.now()
    with db.session() as s:
        ap = s.get(db.Approval, a.approval_id)
        if ap is None or ap.status != "approved":
            raise ToolError("escalation is not approved")
        if ap.executed_at is not None:
            raise ToolError("escalation was already executed")
        ids = ap.payload["complaint_ids"]
        rows = s.execute(select(db.Complaint).where(db.Complaint.id.in_(ids))).scalars().all()
        by_dept: dict[str, list[str]] = {}
        for c in rows:
            if c.status in TERMINAL_STATUSES:
                continue
            c.status = "ESCALATED"
            c.escalation_level += 1
            c.previous_actions = ((c.previous_actions + "; ") if c.previous_actions else "") + \
                f"Escalated via approval #{ap.id}"
            by_dept.setdefault(c.department, []).append(c.id)
        for dept, cids in by_dept.items():
            s.add(db.Outbox(approval_id=ap.id, recipient=f"{dept.lower()}-managers@example.com",
                            subject=f"Escalation: {len(cids)} complaint(s) for {dept}",
                            body=f"Complaints: {', '.join(cids)}\n\n{ap.payload['report']}", created_at=now))
        ap.executed_at = now
        result = {"approval_id": ap.id, "escalated": sum(map(len, by_dept.values())),
                  "departments": sorted(by_dept)}
    security.audit(ctx.user["username"], "escalation_executed", None, **result)
    return result
