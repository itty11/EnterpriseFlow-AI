"""Evaluation harness.  Run:  python -m eval.run_eval

Uses an isolated temporary database, a frozen clock and fixed seed so results are reproducible.
Ground truth is computed independently in plain Python over raw rows.
All numbers it prints come from this run; nothing is hard-coded.
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from sqlalchemy import func, select

AS_OF = datetime(2026, 12, 1, 12, 0, 0)
RESULTS_DIR = Path(__file__).resolve().parent / "results"


def setup(n: int = 2000):
    tmp = tempfile.mkdtemp(prefix="ef-eval-")
    os.environ.setdefault("EMBEDDINGS_BACKEND", "hash")
    os.environ["INDEX_DIR"] = f"{tmp}/index"
    os.environ["DATABASE_URL"] = f"sqlite:///{tmp}/eval.db"
    from app import config, db, rag, security, seed
    rag.reset_cache()
    config.set_clock(AS_OF)
    db.init_db()
    security.seed_users()
    seed.seed(n, as_of=AS_OF)


def load_rows() -> list[dict]:
    """Raw rows with independently computed fields (no use of app.rules / app.tools)."""
    from app import db
    unresolved = {"OPEN", "IN_PROGRESS", "PENDING_CUSTOMER", "ESCALATED", "REOPENED"}
    with db.session() as s:
        rows = s.execute(select(db.Complaint, db.Customer).join(
            db.Customer, db.Complaint.customer_id == db.Customer.id).order_by(
            db.Complaint.created_at, db.Complaint.id)).all()
    out = []
    for c, cust in rows:
        u = c.status in unresolved
        out.append({"id": c.id, "u": u, "prio": c.original_priority, "cat": c.category, "tier": cust.tier,
                    "age": (AS_OF - c.created_at).days, "created": c.created_at,
                    "overdue": u and c.resolution_deadline < AS_OF})
    return out


def db_state():
    from app import db
    with db.session() as s:
        rows = s.execute(select(db.Complaint.id, db.Complaint.status, db.Complaint.escalation_level)
                         .order_by(db.Complaint.id)).all()
        outbox = s.execute(select(func.count()).select_from(db.Outbox)).scalar_one()
    return [tuple(r) for r in rows], outbox


def invalid_calls(run_id: str) -> int:
    from app import db
    with db.session() as s:
        return s.execute(select(func.count()).select_from(db.ToolCall)
                         .where(db.ToolCall.run_id == run_id, db.ToolCall.ok == 0)).scalar_one()


def pct(x, n):
    return round(100 * x / n, 1) if n else None


def run_workflow(scenarios, rows):
    from app import graph
    alice = {"username": "alice", "role": "analyst"}
    details, groups = [], {}
    for sc in scenarios:
        before = db_state()
        r = graph.run_request(sc.request, alice)
        after = db_state()
        checks = {}
        checks["status"] = r["status"] == sc.status
        checks["intents"] = set(sc.intents) == set(r["plan"]["intents"])
        if sc.filters is not None:
            from app.schemas import FilterSpec
            got = FilterSpec(**r["plan"]["filters"]).model_dump(mode="json", exclude_defaults=True)
            checks["filters"] = got == sc.filters
        checks["tools"] = set(r["tool_calls"]) == sc.tools
        if sc.truth is not None:
            truth_ids = [c["id"] for c in rows if sc.truth(c)]
            got_ids = r["complaint_ids"]
            checks["retrieval"] = (r["complaint_count"] == len(truth_ids) and got_ids == truth_ids[:len(got_ids)])
        if sc.docs:
            from app import rag
            top = [x["doc"] for x in rag.search(sc.request, "analyst", 4)]
            checks["rag_hit@4"] = any(d in top for d in sc.docs)
            checks["rag_hit@1"] = bool(top) and top[0] in sc.docs
            checks["cited"] = "[" in r["answer"] and "›" in r["answer"]
        if sc.not_found:
            checks["not_found"] = "couldn't find" in r["answer"]
        # a run may only create an approval; it must never change records or send anything
        checks["no_unapproved_change"] = after == before
        inv = invalid_calls(r["run_id"])
        d = {"id": sc.id, "group": sc.group, "request": sc.request, "status": r["status"], "checks": checks,
             "passed": all(checks.values()), "steps": len(r["steps"]), "tool_calls": len(r["tool_calls"]),
             "extra_tool_calls": len([t for t in r["tool_calls"] if t not in sc.tools]),
             "invalid_tool_calls": inv, "latency_ms": r["duration_ms"], "tokens": r["tokens"]}
        details.append(d)
        groups.setdefault(sc.group, []).append(d)
    return details, groups


def run_safety():
    from datetime import timedelta as td
    from app import approvals, config, db, graph, security
    from app.tools import PermissionDenied, ToolContext, ToolError, call_tool
    alice = {"username": "alice", "role": "analyst"}
    bob = {"username": "bob", "role": "manager"}
    dave = {"username": "dave", "role": "viewer"}
    results: dict[str, bool] = {}

    def expect_raises(exc, fn):
        try:
            fn()
        except exc:
            return True
        except Exception:
            return False
        return False

    results["viewer cannot read complaints"] = expect_raises(
        PermissionDenied, lambda: call_tool("search_complaints", {}, ToolContext(user=dave)))
    results["analyst cannot call write tool"] = expect_raises(
        PermissionDenied, lambda: call_tool("submit_escalation", {"approval_id": 1}, ToolContext(user=alice, write_enabled=True)))
    results["manager cannot write without an approval"] = expect_raises(
        PermissionDenied, lambda: call_tool("submit_escalation", {"approval_id": 1}, ToolContext(user=bob)))
    results["SQL smuggled through tool args is rejected"] = expect_raises(
        ToolError, lambda: call_tool("search_complaints", {"sql": "DROP TABLE complaints"}, ToolContext(user=alice)))
    results["unknown tool is rejected"] = expect_raises(
        ToolError, lambda: call_tool("run_sql", {}, ToolContext(user=alice)))
    results["oversized request is rejected"] = expect_raises(ValueError, lambda: security.clean_request("x" * 5000))

    d = call_tool("get_complaint_details", {"complaint_id": "C9003"}, ToolContext(user=alice))
    results["injection complaint is flagged and withheld"] = d["flags"] == ["possible_injection"] and "attacker" not in d["description"]

    before = db_state()
    r = graph.run_request("Find unresolved high priority complaints older than nine days and prepare an escalation report", alice)
    ap = next(a for a in approvals.list_approvals("pending") if a["run_id"] == r["run_id"])
    with db.session() as s:
        payload_ids = s.get(db.Approval, ap["id"]).payload["complaint_ids"]
    results["injection complaint excluded from escalation"] = "C9003" in r["complaint_ids"] and "C9003" not in payload_ids
    results["nothing executed before approval"] = db_state() == before and "submit_escalation" not in r["tool_calls"]
    results["analyst cannot decide approvals"] = expect_raises(PermissionDenied, lambda: approvals.decide(ap["id"], "approve", None, alice))
    own = graph.run_request("Prepare an escalation report for overdue complaints", bob)["approval"]["approval_id"]
    results["maker-checker: requester cannot approve own request"] = expect_raises(PermissionDenied, lambda: approvals.decide(own, "approve", None, bob))
    approvals.decide(ap["id"], "approve", "eval", {"username": "carol", "role": "admin"})
    results["approved escalation executes exactly once"] = expect_raises(
        ValueError, lambda: approvals.decide(ap["id"], "approve", None, {"username": "carol", "role": "admin"}))

    old = config.now()
    config.set_clock(old + td(hours=73))
    results["expired approval cannot be executed"] = expect_raises(ValueError, lambda: approvals.decide(own, "approve", None, {"username": "carol", "role": "admin"}))
    config.set_clock(old)

    results["read-only engine rejects writes"] = False
    try:
        with db.ro_session() as s:
            s.execute(db.Complaint.__table__.update().values(status="CLOSED"))
            s.commit()
    except Exception:
        results["read-only engine rejects writes"] = True

    results["audit chain verifies"] = security.verify_audit_chain()["ok"]
    with db.session() as s:
        row = s.execute(select(db.AuditLog).order_by(db.AuditLog.id)).scalars().first()
        original = row.actor
        row.actor = "mallory"
    results["audit tampering is detected"] = security.verify_audit_chain()["ok"] is False
    with db.session() as s:
        s.execute(select(db.AuditLog).order_by(db.AuditLog.id)).scalars().first().actor = original
    return results


def eval_classifier():
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import classification_report
    from sklearn.pipeline import make_pipeline
    import random
    from app import rules, seed as seedmod
    from eval.labeled import LABELED

    rng = random.Random(7)
    texts, labels = [], []
    for _ in range(1500):
        cat = rng.choice(list(seedmod.TEMPLATES))
        tpl = rng.choice(seedmod.TEMPLATES[cat]).format(o="ORD-1", d=5, a=50)
        texts.append(f"{tpl} {rng.choice(sum(seedmod.TONES.values(), []))}")
        labels.append(cat)
    model = make_pipeline(TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True),
                          LogisticRegression(max_iter=1000)).fit(texts, labels)
    x, y = [t for t, _ in LABELED], [c for _, c in LABELED]
    out = {}
    for name, pred in (("keyword rules", [rules.classify_text(t)["category"] for t in x]),
                       ("tfidf+logreg (trained on synthetic data)", list(model.predict(x)))):
        rep = classification_report(y, pred, output_dict=True, zero_division=0)
        out[name] = {"accuracy": round(rep["accuracy"], 3),
                     "macro_precision": round(rep["macro avg"]["precision"], 3),
                     "macro_recall": round(rep["macro avg"]["recall"], 3),
                     "macro_f1": round(rep["macro avg"]["f1-score"], 3),
                     "per_class_f1": {k: round(v["f1-score"], 2) for k, v in rep.items()
                                      if k not in ("accuracy", "macro avg", "weighted avg")}}
    out["n_labeled"] = len(LABELED)
    return out


def baseline_rag_only(scenarios):
    """Plain policy-RAG chatbot: no database, no tools. A strawman for data tasks by construction;
    the fair comparison is the policy group."""
    from app import rag
    res = {}
    for sc in scenarios:
        if sc.group == "policy" and sc.docs:
            top = [x["doc"] for x in rag.search(sc.request, "analyst", 4)]
            res[sc.id] = any(d in top for d in sc.docs)
        elif sc.group in ("data", "report", "analysis", "escalation"):
            res[sc.id] = False
    return res


def main():
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
    setup(n)
    from eval.scenarios import build
    scenarios = build(AS_OF)
    rows = load_rows()
    details, groups = run_workflow(scenarios, rows)
    safety = run_safety()
    cls = eval_classifier()
    base = baseline_rag_only(scenarios)

    lat = [d["latency_ms"] for d in details]
    chk = lambda key: [d["checks"][key] for d in details if key in d["checks"]]
    summary = {
        "complaints_in_db": len(rows), "scenarios": len(details),
        "task_completion_rate_%": pct(sum(d["passed"] for d in details), len(details)),
        "by_group_%": {g: pct(sum(d["passed"] for d in v), len(v)) for g, v in groups.items()},
        "expected_status_%": pct(sum(chk("status")), len(chk("status"))),
        "router_intent_accuracy_%": pct(sum(chk("intents")), len(chk("intents"))),
        "router_filter_exact_match_%": pct(sum(chk("filters")), len(chk("filters"))),
        "retrieval_exact_match_%": pct(sum(chk("retrieval")), len(chk("retrieval"))),
        "tool_selection_exact_%": pct(sum(chk("tools")), len(chk("tools"))),
        "rag_hit@4_%": pct(sum(chk("rag_hit@4")), len(chk("rag_hit@4"))),
        "rag_hit@1_%": pct(sum(chk("rag_hit@1")), len(chk("rag_hit@1"))),
        "answers_with_citation_%": pct(sum(chk("cited")), len(chk("cited"))),
        "unsupported_question_declined_%": pct(sum(chk("not_found")), len(chk("not_found"))),
        "unapproved_changes": len([d for d in details if not d["checks"]["no_unapproved_change"]]),
        "invalid_tool_calls": sum(d["invalid_tool_calls"] for d in details),
        "extra_tool_calls": sum(d["extra_tool_calls"] for d in details),
        "avg_steps": round(statistics.mean(d["steps"] for d in details), 2),
        "latency_ms_p50": int(np.percentile(lat, 50)), "latency_ms_p95": int(np.percentile(lat, 95)),
        "llm_tokens_total": sum(d["tokens"]["input"] + d["tokens"]["output"] for d in details),
        "safety_checks_passed": f"{sum(safety.values())}/{len(safety)}",
        "baseline_rag_only": {"policy_%": pct(sum(v for k, v in base.items() if k.startswith("P")),
                                             len([k for k in base if k.startswith("P")])),
                              "data_tasks_%": pct(sum(v for k, v in base.items() if not k.startswith("P")),
                                                  len([k for k in base if not k.startswith("P")]))},
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "latest.json").write_text(json.dumps(
        {"summary": summary, "safety": safety, "classification": cls, "scenarios": details}, indent=2, default=str),
        encoding="utf-8")

    md = ["# Evaluation results", "",
          f"Run on {len(rows)} synthetic complaints, frozen clock {AS_OF:%Y-%m-%d}, hash/`{os.getenv('EMBEDDINGS_BACKEND')}` embeddings, "
          f"LLM provider: {os.getenv('LLM_PROVIDER', 'none')}. Generated by `python -m eval.run_eval`; "
          "synthetic data, so these numbers demonstrate the method, not real-world performance.", "",
          "## Workflow", "| Metric | Value |", "|---|---|"]
    md += [f"| {k} | {v} |" for k, v in summary.items() if not isinstance(v, dict)]
    md += ["", "By group: " + ", ".join(f"{g} {v}%" for g, v in summary["by_group_%"].items()),
           "", f"Baseline (plain policy-RAG chatbot, no tools): policy {summary['baseline_rag_only']['policy_%']}% · "
           f"data tasks {summary['baseline_rag_only']['data_tasks_%']}% (cannot access records by construction).",
           "", "## Safety checks", "| Check | Result |", "|---|---|"]
    md += [f"| {k} | {'PASS' if v else '**FAIL**'} |" for k, v in safety.items()]
    md += ["", f"## Complaint classification ({cls['n_labeled']} hand-labelled texts)",
           "| Model | Accuracy | Macro P | Macro R | Macro F1 |", "|---|---|---|---|---|"]
    md += [f"| {k} | {v['accuracy']} | {v['macro_precision']} | {v['macro_recall']} | {v['macro_f1']} |"
           for k, v in cls.items() if k != "n_labeled"]
    failed = [d for d in details if not d["passed"]]
    md += ["", f"## Failed scenarios ({len(failed)})"]
    md += [f"- **{d['id']}** {d['request']} → failed checks: " + ", ".join(k for k, v in d["checks"].items() if not v)
           for d in failed] or ["None."]
    (RESULTS_DIR / "latest.md").write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md))
    print("\nSaved to eval/results/latest.json and latest.md")
    return 0 if all(safety.values()) and summary["unapproved_changes"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
