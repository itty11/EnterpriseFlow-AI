"""LangGraph orchestration.

plan -> retrieve_data -> retrieve_policy -> analyze -> report -> validate -> approval -> respond
Conditional edges skip the nodes a request does not need. Most nodes are deterministic functions
over tools; the LLM (if configured) is only used for routing and wording.
The graph has no path to any write tool: escalation stops at a PENDING approval record.
"""
from __future__ import annotations

import operator
import re
import time
import uuid
from functools import wraps
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, StateGraph

from . import config, db, llm, rag, router, security
from .analysis import summarize
from .schemas import TERMINAL_INTENTS
from .tools import REGISTRY, ToolContext, ToolError, call_tool

NODE_ORDER = ["retrieve_data", "retrieve_policy", "analyze", "report", "validate", "approval", "respond"]
DATA_INTENTS = {"SQL_RETRIEVAL", "ANALYSIS", "REPORT", "ESCALATION"}
ESCALATION_POLICY_QUERY = "escalation procedure for overdue and high priority complaints"


class State(TypedDict, total=False):
    ctx: Any
    request: str
    plan: dict
    complaints: dict
    priorities: list
    recurring: dict
    policy: list
    policy_answer: dict
    analysis: dict
    report: str
    approval: dict
    answer: str
    status: str
    steps: Annotated[list, operator.add]
    errors: Annotated[list, operator.add]


def _intents(state: State) -> set[str]:
    return {i for i in state["plan"]["intents"]}


def _fatal(state: State) -> bool:
    return any(e.get("fatal") for e in state.get("errors", []))


def safe(name: str):
    """Turn node exceptions into fatal errors so the run ends cleanly and is audited."""
    def deco(fn):
        @wraps(fn)
        def wrapper(state: State):
            try:
                out = fn(state)
                out.setdefault("steps", [name])
                return out
            except Exception as exc:  # noqa: BLE001 - recorded, never swallowed silently
                return {"steps": [name], "errors": [{"node": name, "error": str(exc), "fatal": True}]}
        return wrapper
    return deco


# --- nodes ------------------------------------------------------------------------------------------


@safe("plan")
def plan_node(state: State) -> dict:
    ctx: ToolContext = state["ctx"]
    plan = router.make_plan(state["request"])
    security.audit(ctx.user["username"], "plan_created", ctx.run_id, intents=[i.value for i in plan.intents],
                   source=plan.source, filters=plan.filters.model_dump(mode="json", exclude_defaults=True))
    return {"plan": plan.model_dump(mode="json")}


@safe("retrieve_data")
def retrieve_data_node(state: State) -> dict:
    filters = dict(state["plan"]["filters"])
    if _intents(state) & {"ANALYSIS", "REPORT", "ESCALATION"}:
        filters["limit"] = 1000  # analysis must cover every match (up to the hard tool cap)
    result = call_tool("search_complaints", filters, state["ctx"])
    return {"complaints": result}


@safe("retrieve_policy")
def retrieve_policy_node(state: State) -> dict:
    intents = _intents(state)
    question = state["plan"].get("policy_question") or state["request"]
    query = question if "POLICY_QA" in intents else ESCALATION_POLICY_QUERY
    results = call_tool("search_policy", {"query": query, "k": 4}, state["ctx"])
    out: dict = {"policy": results}
    if "POLICY_QA" in intents:
        out["policy_answer"] = rag.compose_answer(question, results)
    return out


@safe("analyze")
def analyze_node(state: State) -> dict:
    data = state["complaints"]
    ids = [c["id"] for c in data["complaints"]]
    priorities = call_tool("calculate_priority", {"complaint_ids": ids}, state["ctx"]) if ids else []
    recurring = call_tool("detect_recurring", {"window_days": 30}, state["ctx"])
    analysis = summarize(data["complaints"], priorities, data["count"])
    return {"priorities": priorities, "recurring": recurring, "analysis": analysis}


@safe("report")
def report_node(state: State) -> dict:
    title = state["plan"].get("report_title") or "Complaint report"
    md = call_tool("generate_report", {"title": title, "analysis": state["analysis"],
                                       "recurring": state.get("recurring"), "policy": state.get("policy", [])},
                   state["ctx"])
    return {"report": md}


@safe("validate")
def validate_node(state: State) -> dict:
    """Deterministic checks between 'drafted' and 'ask a human'."""
    errors = []
    ctx: ToolContext = state["ctx"]
    if any(REGISTRY[c].writes for c in ctx.calls if c in REGISTRY):
        errors.append({"node": "validate", "error": "write tool called inside the agent graph", "fatal": True})
    report = state.get("report")
    if report is not None and state.get("complaints") is not None:
        known = {c["id"] for c in state["complaints"]["complaints"]}
        mentioned = set(re.findall(r"\bC\d{3,6}\b", report))
        if not mentioned <= known:
            errors.append({"node": "validate", "error": f"report mentions unknown ids {sorted(mentioned - known)[:3]}",
                           "fatal": True})
        if f"Complaints matched: {state['complaints']['count']}" not in report:
            errors.append({"node": "validate", "error": "report count does not match query count", "fatal": True})
    if "POLICY_QA" in _intents(state) and not state.get("policy_answer", {}).get("grounded"):
        errors.append({"node": "validate", "error": "no policy support found", "fatal": False})
    return {"errors": errors}


@safe("approval")
def approval_node(state: State) -> dict:
    analysis = state["analysis"]
    ids = [c["id"] for c in analysis["complaints"] if c["computed_priority"] == "HIGH" and "possible_injection"
           not in c["flags"]][:200]
    if not ids:
        return {"approval": {"status": "nothing_to_escalate"}}
    res = call_tool("prepare_escalation", {"complaint_ids": ids, "report_markdown": state["report"],
                                           "note": f"Prepared from request: {state['request'][:200]}"}, state["ctx"])
    return {"approval": res}


@safe("respond")
def respond_node(state: State) -> dict:
    intents = _intents(state)
    if _fatal(state):
        err = next(e for e in state["errors"] if e.get("fatal"))
        status = "failed_validation" if err["node"] == "validate" else "failed"
        return {"status": status, "answer": f"The request could not be completed safely ({err['error']}). "
                                            f"No action was taken."}
    if "WRITE_REQUEST" in intents:
        return {"status": "refused", "answer": "I can't modify records or run SQL. I can retrieve data, answer "
                "policy questions and prepare an escalation report that a manager must approve."}
    if "OUT_OF_SCOPE" in intents:
        return {"status": "out_of_scope", "answer": "That is outside what I can help with. I handle customer "
                "complaint records, complaint policies and escalation reports."}
    if "CLARIFY" in intents:
        return {"status": "needs_clarification",
                "answer": state["plan"].get("clarification") or "Could you rephrase that?"}
    parts: list[str] = []
    status = "completed"
    if state.get("approval", {}).get("approval_id"):
        status = "pending_approval"
        parts.append(f"Report prepared. **Awaiting approval (request #{state['approval']['approval_id']}). "
                     f"Nothing has been sent or changed.**")
    elif state.get("approval", {}).get("status") == "nothing_to_escalate":
        parts.append("No complaint met the HIGH priority threshold, so there is nothing to escalate.")
    if state.get("report"):
        parts.append(state["report"])
    elif state.get("complaints"):
        c = state["complaints"]
        parts.append(f"Found {c['count']} complaint(s)" + (f" (showing {c['returned']})" if c["truncated"] else "")
                     + ".")
        lines = [f"- {x['id']} · {x['category']} · {x['original_priority']} · {x['status']} · {x['age_days']}d"
                 f"{' · OVERDUE' if x['overdue'] else ''}{' · FLAGGED' if x['flags'] else ''}"
                 for x in c["complaints"][:25]]
        if c["returned"] > 25:
            lines.append(f"… and {c['returned'] - 25} more.")
        parts.append("\n".join(lines))
    if state.get("policy_answer"):
        parts.append(state["policy_answer"]["answer"])
    return {"status": status, "answer": "\n\n".join(parts) if parts else "Done."}


# --- routing ----------------------------------------------------------------------------------------


def _needed(node: str, state: State) -> bool:
    i = _intents(state)
    return {
        "retrieve_data": bool(i & DATA_INTENTS),
        "retrieve_policy": bool(i & {"POLICY_QA", "REPORT", "ESCALATION"}),
        "analyze": bool(i & {"ANALYSIS", "REPORT", "ESCALATION"}),
        "report": bool(i & {"REPORT", "ESCALATION"}),
        "validate": bool(i & (DATA_INTENTS | {"POLICY_QA"})),
        "approval": "ESCALATION" in i,
        "respond": True,
    }[node]


def next_after(node: str, state: State) -> str:
    if _fatal(state):
        return "respond"
    if node == "plan" and _intents(state) & TERMINAL_INTENTS:
        return "respond"
    start = NODE_ORDER.index(node) + 1 if node in NODE_ORDER else 0
    for n in NODE_ORDER[start:]:
        if _needed(n, state):
            return n
    return "respond"


def build_graph():
    g = StateGraph(State)
    nodes = {"plan": plan_node, "retrieve_data": retrieve_data_node, "retrieve_policy": retrieve_policy_node,
             "analyze": analyze_node, "report": report_node, "validate": validate_node,
             "approval": approval_node, "respond": respond_node}
    for name, fn in nodes.items():
        g.add_node(name, fn)
    g.set_entry_point("plan")
    targets = {n: n for n in NODE_ORDER}
    for name in nodes:
        if name != "respond":
            g.add_conditional_edges(name, lambda s, n=name: next_after(n, s), targets)
    g.add_edge("respond", END)
    return g.compile()


_GRAPH = None


def get_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_graph()
    return _GRAPH


# --- entry point ------------------------------------------------------------------------------------


def run_request(request: str, user: dict) -> dict:
    request = security.clean_request(request)
    run_id = uuid.uuid4().hex[:12]
    with db.session() as s:
        s.add(db.AgentRun(id=run_id, username=user["username"], request=request, status="running",
                          created_at=config.now()))
    security.audit(user["username"], "run_started", run_id, request=request)
    ctx = ToolContext(user=user, run_id=run_id)
    t0, u0 = time.perf_counter(), llm.usage()
    state = get_graph().invoke({"ctx": ctx, "request": request, "steps": [], "errors": []})
    ms = int((time.perf_counter() - t0) * 1000)
    u1 = llm.usage()
    in_tok, out_tok = u1["input"] - u0["input"], u1["output"] - u0["output"]
    result = {"steps": state.get("steps", []), "errors": state.get("errors", []),
              "tool_calls": ctx.calls, "approval": state.get("approval"),
              "complaint_ids": [c["id"] for c in (state.get("complaints") or {}).get("complaints", [])][:500]}
    with db.session() as s:
        run = s.get(db.AgentRun, run_id)
        run.status, run.plan, run.answer = state["status"], state.get("plan"), state.get("answer")
        run.report, run.result, run.duration_ms = state.get("report"), result, ms
        run.input_tokens, run.output_tokens = in_tok, out_tok
    security.audit(user["username"], "run_finished", run_id, status=state["status"], steps=result["steps"],
                   tool_calls=ctx.calls, duration_ms=ms)
    return {"run_id": run_id, "status": state["status"], "answer": state["answer"], "plan": state.get("plan"),
            "report": state.get("report"), "approval": state.get("approval"), "steps": result["steps"],
            "errors": state.get("errors", []), "tool_calls": ctx.calls, "duration_ms": ms,
            "tokens": {"input": in_tok, "output": out_tok},
            "complaint_count": (state.get("complaints") or {}).get("count"),
            "complaint_ids": result["complaint_ids"]}
