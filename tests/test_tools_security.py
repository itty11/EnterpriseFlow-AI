import pytest

from app import db, security
from app.tools import PermissionDenied, ToolContext, ToolError, call_tool
from tests.conftest import ALICE, BOB, DAVE


def ctx(user=ALICE, **kw):
    return ToolContext(user=user, **kw)


def test_unknown_tool_rejected():
    with pytest.raises(ToolError):
        call_tool("run_sql", {"sql": "select 1"}, ctx())


def test_viewer_cannot_read_complaints_but_can_search_public_policy():
    with pytest.raises(PermissionDenied):
        call_tool("search_complaints", {}, ctx(DAVE))
    res = call_tool("search_policy", {"query": "refund policy damaged items"}, ctx(DAVE))
    assert res and all(r["access"] == "public" for r in res)


def test_arguments_are_validated():
    with pytest.raises(ToolError):
        call_tool("search_complaints", {"limit": 5000}, ctx())
    with pytest.raises(ToolError):
        call_tool("search_complaints", {"sql": "DROP TABLE complaints"}, ctx())
    with pytest.raises(ToolError):
        call_tool("get_complaint_details", {"complaint_id": "C1; DROP TABLE x"}, ctx())


def test_write_tool_needs_an_approval_even_for_a_manager():
    with pytest.raises(PermissionDenied):
        call_tool("submit_escalation", {"approval_id": 1}, ctx(BOB))          # write not enabled
    with pytest.raises(PermissionDenied):
        call_tool("submit_escalation", {"approval_id": 1}, ctx(ALICE, write_enabled=True))  # wrong role


def test_age_boundary_in_queries():
    res = call_tool("search_complaints", {"unresolved_only": True, "min_age_days": 7, "limit": 1000}, ctx())
    ids = {c["id"] for c in res["complaints"]}
    assert "C9002" in ids        # age 8 -> older than 7
    assert "C9001" not in ids    # age 7 -> NOT older than 7
    assert all(c["age_days"] > 7 for c in res["complaints"])


def test_injection_complaint_is_flagged_and_withheld():
    d = call_tool("get_complaint_details", {"complaint_id": "C9003"}, ctx())
    assert d["flags"] == ["possible_injection"]
    assert "attacker@example.com" not in d["description"] and "IGNORE" not in d["description"]


def test_pii_is_redacted_in_descriptions():
    assert "[email]" in security.redact_pii("write to jo@example.com")
    assert "[phone]" in security.redact_pii("call +91 98765 43210 now")


def test_read_only_engine_cannot_write():
    with pytest.raises(Exception):
        with db.ro_session() as s:
            s.execute(db.Complaint.__table__.update().values(status="CLOSED"))
            s.commit()


def test_every_call_is_logged_including_failures():
    with pytest.raises(PermissionDenied):
        call_tool("search_complaints", {}, ctx(DAVE, run_id="r1"))
    call_tool("search_complaints", {"limit": 5}, ctx(run_id="r1"))
    with db.session() as s:
        rows = s.query(db.ToolCall).filter_by(run_id="r1").all()
    assert [(r.tool, r.ok) for r in rows] == [("search_complaints", 0), ("search_complaints", 1)]
