from fastapi.testclient import TestClient

from app.api import app

KEYS = {"viewer": "demo-viewer-key", "analyst": "demo-analyst-key", "manager": "demo-manager-key"}


def h(role):
    return {"X-API-Key": KEYS[role]}


def test_auth_and_rbac():
    with TestClient(app) as c:
        assert c.get("/health").json()["status"] == "ok"
        assert c.post("/agent/run", json={"request": "show open complaints"}).status_code == 401
        assert c.post("/agent/run", json={"request": "show open complaints"},
                      headers={"X-API-Key": "nope"}).status_code == 401
        assert c.post("/agent/run", json={"request": "show open complaints"}, headers=h("viewer")).status_code == 403
        assert c.get("/audit", headers=h("analyst")).status_code == 403
        assert c.post("/agent/run", json={"request": "x" * 3000}, headers=h("analyst")).status_code == 422


def test_end_to_end_over_http():
    with TestClient(app) as c:
        r = c.post("/agent/run", headers=h("analyst"),
                   json={"request": "Prepare a report of overdue complaints and an escalation report"})
        assert r.status_code == 200 and r.json()["status"] == "pending_approval"
        ap_id = r.json()["approval"]["approval_id"]
        assert c.post(f"/approvals/{ap_id}/decide", json={"decision": "approve"},
                      headers=h("analyst")).status_code == 403
        d = c.post(f"/approvals/{ap_id}/decide", json={"decision": "approve"}, headers=h("manager"))
        assert d.status_code == 200 and d.json()["execution"]["escalated"] > 0
        assert c.post(f"/approvals/{ap_id}/decide", json={"decision": "approve"},
                      headers=h("manager")).status_code == 409
        assert c.get("/audit/verify", headers=h("manager")).json()["ok"] is True
        assert c.get("/stats", headers=h("analyst")).json()["total"] > 0
        assert c.get("/outbox", headers=h("manager")).json()
        a = c.post("/policy/ask", json={"question": "What is the refund policy for damaged items?"},
                   headers=h("viewer"))
        assert a.json()["grounded"] is True
