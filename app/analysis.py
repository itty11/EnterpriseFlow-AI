"""Aggregation, report generation and dashboard statistics."""
from __future__ import annotations

import json
import re
from collections import Counter

from sqlalchemy import select

from . import config, db, llm, rules
from .domain import UNRESOLVED


def summarize(complaints: list[dict], priorities: list[dict], total_matched: int) -> dict:
    """Merge records with computed priorities and aggregate them."""
    pri = {p["id"]: p for p in priorities}
    merged = []
    for c in complaints:
        p = pri.get(c["id"])
        if p:
            merged.append({**c, "score": p["score"], "computed_priority": p["level"], "reasons": p["reasons"]})
    merged.sort(key=lambda x: (-x["score"], -x["age_days"], x["id"]))
    high_overdue_by_dept = Counter(c["department"] for c in merged if c["computed_priority"] == "HIGH" and c["overdue"])
    return {
        "total_matched": total_matched,
        "analysed": len(merged),
        "by_computed_priority": dict(Counter(c["computed_priority"] for c in merged)),
        "by_category": dict(Counter(c["category"] for c in merged)),
        "by_sentiment": dict(Counter(c["sentiment"] or "unknown" for c in merged)),
        "overdue": sum(c["overdue"] for c in merged),
        "flagged_injection": sum("possible_injection" in c["flags"] for c in merged),
        "high_overdue_by_department": dict(high_overdue_by_dept),
        "complaints": merged,
    }


def _executive_summary(analysis: dict) -> str | None:
    """Optional LLM prose written from aggregate numbers only; rejected if it invents a number."""
    facts = {k: analysis[k] for k in ("total_matched", "by_computed_priority", "by_category", "overdue")}
    allowed = {int(n) for n in re.findall(r"\d+", json.dumps(facts))}
    text = llm.complete("Write a three-sentence executive summary for an operations manager using ONLY the numbers "
                        "given. Do not add any other numbers.", json.dumps(facts))
    if text and {int(n) for n in re.findall(r"\d+", text)} <= allowed:
        return text
    return None


def build_report(title: str, analysis: dict, recurring: dict | None, policy: list[dict]) -> str:
    now = config.now()
    out = [f"# {title}", f"_As of {now:%Y-%m-%d %H:%M} UTC · prepared by EnterpriseFlow AI · "
           f"DRAFT: requires human approval before any action_", ""]
    summary = _executive_summary(analysis)
    if summary:
        out += ["## Executive summary (AI-written from the numbers below)", summary, ""]
    shown = f" (analysing the first {analysis['analysed']})" if analysis["analysed"] < analysis["total_matched"] else ""
    out += ["## Summary", f"- Complaints matched: {analysis['total_matched']}{shown}",
            f"- Computed priority: " + ", ".join(f"{k} {v}" for k, v in sorted(analysis["by_computed_priority"].items())),
            f"- Overdue (past resolution deadline): {analysis['overdue']}",
            "- By category: " + ", ".join(f"{k} {v}" for k, v in sorted(analysis["by_category"].items())),
            "- Sentiment: " + ", ".join(f"{k} {v}" for k, v in sorted(analysis["by_sentiment"].items()))]
    if analysis["flagged_injection"]:
        out.append(f"- WARNING: {analysis['flagged_injection']} complaint(s) contain suspected prompt-injection "
                   f"text; their content was withheld and they need manual review")
    out += ["", "## Top complaints by priority score",
            "| ID | Category | Original → Computed | Score | Age (d) | Overdue | Status | Tier |",
            "|---|---|---|---|---|---|---|---|"]
    for c in analysis["complaints"][:20]:
        out.append(f"| {c['id']} | {c['category']} | {c['original_priority']} → {c['computed_priority']} | "
                   f"{c['score']} | {c['age_days']} | {'yes' if c['overdue'] else 'no'} | {c['status']} | "
                   f"{c['customer_tier']} |")
    if recurring and recurring["issues"]:
        out += ["", f"## Recurring issues (last {recurring['window_days']} days)"]
        for i in recurring["issues"][:5]:
            trend = "new" if i["trend_pct"] is None else f"{i['trend_pct']:+d}% vs previous window"
            out.append(f"- {i['issue']}: {i['count']} ({trend})")
    if policy:
        out += ["", "## Applicable policy"]
        for p in policy[:3]:
            snippet = p["text"][:240].rstrip() + ("…" if len(p["text"]) > 240 else "")
            out.append(f"- {p['citation']} {snippet}")
    out += ["", "## Recommended actions"]
    cites = f" See {policy[0]['citation']}." if policy else ""
    recs = [f"Escalate {n} overdue HIGH-priority complaint(s) to the {dept} department manager within 24 hours.{cites}"
            for dept, n in sorted(analysis["high_overdue_by_department"].items(), key=lambda kv: -kv[1])]
    if recurring and recurring["issues"] and recurring["issues"][0]["count"] >= 5:
        recs.append(f"Investigate the recurring issue '{recurring['issues'][0]['issue']}' with its owning department.")
    if analysis["flagged_injection"]:
        recs.append("Have a team lead review the flagged complaint(s) manually.")
    out += [f"{i}. {r}" for i, r in enumerate(recs or ["No immediate escalation needed."], 1)]
    return "\n".join(out)


def dashboard_stats() -> dict:
    now = config.now()
    with db.ro_session() as s:
        rows = s.execute(select(db.Complaint, db.Customer).join(
            db.Customer, db.Complaint.customer_id == db.Customer.id)).all()
    status, cat, sent = Counter(), Counter(), Counter()
    overdue = high_orig = high_computed = unresolved = 0
    for c, cust in rows:
        status[c.status] += 1
        cat[c.category] += 1
        sent[c.sentiment or "unknown"] += 1
        if c.status in UNRESOLVED:
            unresolved += 1
            ov = rules.is_overdue(c.status, c.resolution_deadline, now)
            overdue += ov
            high_orig += c.original_priority == "HIGH"
            ps = rules.priority_score(c.original_priority, rules.age_days(c.created_at, now), ov, cust.tier,
                                      c.escalation_level, c.sentiment)
            high_computed += ps["level"] == "HIGH"
    return {"total": len(rows), "unresolved": unresolved, "closed": len(rows) - unresolved, "overdue": overdue,
            "high_priority_original": high_orig, "high_priority_computed": high_computed,
            "by_status": dict(status), "by_category": dict(cat), "by_sentiment": dict(sent),
            "as_of": now.isoformat()}
