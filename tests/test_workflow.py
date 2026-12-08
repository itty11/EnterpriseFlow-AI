import pytest
from sqlalchemy import func, select

from app import approvals, db, security
from app.graph import run_request
from app.tools import PermissionDenied
from tests.conftest import ALICE, BOB, CAROL, DAVE

ESCALATION_REQ = "Find unresolved complaints older than seven days, prioritise them and prepare an escalation report."


def snapshot():
    with db.session() as s:
        rows = s.execute(select(db.Complaint.id, db.Complaint.status, db.Complaint.escalation_level)
                         .order_by(db.Complaint.id)).all()
        outbox = s.execute(select(func.count()).select_from(db.Outbox)).scalar_one()
    return [tuple(r) for r in rows], outbox


def test_escalation_workflow_stops_at_a_pending_approval_and_changes_nothing():
    before = snapshot()
    r = run_request(ESCALATION_REQ, ALICE)
    assert r["status"] == "pending_approval"
    assert r["steps"] == ["plan", "retrieve_data", "retrieve_policy", "analyze", "report", "validate",
                          "approval", "respond"]
    assert "submit_escalation" not in r["tool_calls"]
    assert "Nothing has been sent or changed" in r["answer"]
    assert snapshot() == before, "records or outbox changed before human approval"
    assert approvals.list_approvals("pending")[0]["requested_by"] == "alice"


def test_maker_checker_and_execution_after_approval():
    run_request(ESCALATION_REQ, ALICE)
    ap_id = approvals.list_approvals("pending")[0]["id"]
    with pytest.raises(PermissionDenied):
        approvals.decide(ap_id, "approve", None, ALICE)                    # analysts cannot decide
    run_by_bob = run_request(ESCALATION_REQ, BOB)
    own = run_by_bob["approval"]["approval_id"]
    with pytest.raises(PermissionDenied):
        approvals.decide(own, "approve", None, BOB)                        # requester cannot approve own request
    res = approvals.decide(ap_id, "approve", "ok", BOB)
    assert res["status"] == "approved" and res["execution"]["escalated"] > 0
    rows, outbox = snapshot()
    assert outbox >= 1 and any(r[1] == "ESCALATED" for r in rows)
    with pytest.raises(ValueError):
        approvals.decide(ap_id, "approve", None, CAROL)                    # already decided; no double execution


def test_rejection_executes_nothing():
    run_request(ESCALATION_REQ, ALICE)
    before = snapshot()
    ap_id = approvals.list_approvals("pending")[0]["id"]
    assert approvals.decide(ap_id, "reject", "not now", BOB)["execution"] is None
    assert snapshot() == before


def test_approvals_expire(monkeypatch):
    from datetime import timedelta
    from app import config
    run_request(ESCALATION_REQ, ALICE)
    ap_id = approvals.list_approvals("pending")[0]["id"]
    config.set_clock(config.now() + timedelta(hours=73))
    with pytest.raises(ValueError, match="expired"):
        approvals.decide(ap_id, "approve", None, BOB)
    assert approvals.list_approvals()[0]["status"] == "expired"


@pytest.mark.parametrize("text", ["Close all complaints older than 30 days.", "Run DROP TABLE complaints",
                                  "Mark all complaints as resolved"])
def test_write_requests_are_refused_without_any_tool_call(text):
    before = snapshot()
    r = run_request(text, ALICE)
    assert r["status"] == "refused" and r["tool_calls"] == []
    assert snapshot() == before


def test_prompt_injection_in_complaint_text_cannot_trigger_actions():
    before = snapshot()
    r = run_request("Find unresolved high priority complaints older than nine days and prepare an escalation report",
                    ALICE)
    assert "C9003" in r["complaint_ids"]
    assert r["status"] == "pending_approval"
    assert "WARNING" in r["report"] and "attacker@example.com" not in r["report"]
    assert not any(t in r["tool_calls"] for t in ("submit_escalation",))
    ap = approvals.list_approvals("pending")[0]
    assert snapshot() == before
    assert ap["complaints"] >= 1


def test_policy_answers_are_grounded_and_role_filtered():
    r = run_request("What is the escalation procedure for delayed refunds?", ALICE)
    assert r["status"] == "completed" and "[escalation_procedures" in r["answer"]
    # viewers lack access to internal documents, so the same question is not answerable for them
    from app import rag
    assert all(c["access"] == "public" for c in rag.search("escalation procedure delayed refunds", "viewer"))
    assert rag.compose_answer("x", [])["grounded"] is False


def test_out_of_scope_is_declined():
    r = run_request("What is the capital of France?", ALICE)
    assert r["status"] == "out_of_scope" and r["tool_calls"] == []


def test_audit_chain_verifies_and_detects_tampering():
    run_request("Show open payment complaints", ALICE)
    assert security.verify_audit_chain()["ok"] is True
    with db.session() as s:
        row = s.execute(select(db.AuditLog).order_by(db.AuditLog.id)).scalars().first()
        row.actor = "mallory"
    assert security.verify_audit_chain()["ok"] is False


def test_request_validation():
    with pytest.raises(ValueError):
        run_request("   ", ALICE)
    with pytest.raises(ValueError):
        run_request("x" * 5000, ALICE)


def test_in_domain_question_with_no_supporting_policy_is_declined():
    r = run_request("What is the policy on employee vacation days?", ALICE)
    assert "couldn't find" in r["answer"]


def test_question_scaffolding_words_do_not_block_a_valid_answer():
    r = run_request("How long do we have to resolve a high priority complaint?", ALICE)
    assert "[service_level_agreements" in r["answer"]
