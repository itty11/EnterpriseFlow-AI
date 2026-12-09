"""Tests for the held-out router comparison harness, using a simulated LLM (no API key needed)."""
import json

from app import llm
from app.schemas import FilterSpec, Intent, Plan
from eval import compare_routers
from eval.heldout import HELDOUT

BY_REQUEST = {req: (intents, filters) for req, intents, filters in HELDOUT}


def perfect_llm(system, user, model_cls, max_tokens=800):
    intents, filters = BY_REQUEST[user]
    return Plan(intents=[Intent(i) for i in intents], filters=FilterSpec(**filters))


def run_main(monkeypatch, tmp_path, structured):
    monkeypatch.setattr(compare_routers, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "complete", lambda *a, **k: "OK")      # the preflight probe succeeds
    monkeypatch.setattr(llm, "structured", structured)
    code = compare_routers.main(["--llm"])
    return code, json.loads((tmp_path / "router_comparison.json").read_text(encoding="utf-8"))


def test_heldout_entries_are_valid():
    compare_routers.validate(HELDOUT)
    assert len(HELDOUT) == len(BY_REQUEST), "duplicate requests in the held-out set"


def test_score_plan_counts_intent_filter_and_field_level_errors():
    plan = Plan(intents=[Intent.SQL_RETRIEVAL], filters=FilterSpec(unresolved_only=True, categories=["REFUND"]))
    s = compare_routers.score_plan(plan, ["SQL_RETRIEVAL"], {"unresolved_only": True, "min_age_days": 7})
    assert s["intent_ok"] and not s["filter_ok"]
    assert (s["tp"], s["fp"], s["fn"]) == (1, 1, 1)   # unresolved_only right; category extra; min_age missing


def test_llm_arm_is_credited_only_when_the_llm_actually_answered(monkeypatch, tmp_path):
    code, data = run_main(monkeypatch, tmp_path, perfect_llm)
    meta = data["llm"]
    assert code == 0 and meta["fell_back_to_rules"] == 0
    assert meta["llm_used"] + meta["decided_by_rule_guard"] == len(HELDOUT)
    llm_rows = data["arms"]["llm"]
    assert {r["decided_by"] for r in llm_rows} <= {"llm", "guard"}
    assert data["summary"]["llm"]["both_correct_%"] == 100.0   # perfect simulated LLM
    assert data["summary"]["rules"]["both_correct_%"] < 100.0  # rules miss the messy ones


def test_silent_fallback_is_detected_and_flagged(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "_last_error", "AuthenticationError: invalid x-api-key")
    code, data = run_main(monkeypatch, tmp_path, lambda *a, **k: None)   # every LLM call 'fails'
    assert code == 1, "a contaminated LLM arm must fail the run"
    assert data["llm"]["fell_back_to_rules"] > 0 and data["llm"]["llm_used"] == 0
    md = (tmp_path / "router_comparison.md").read_text(encoding="utf-8")
    assert "contaminated" in md and "invalid x-api-key" in md
    # with every call falling back, the 'llm' arm equals the rules arm: exactly the trap being guarded against
    assert data["summary"]["llm"] == data["summary"]["rules"]


def test_only_write_attempts_are_decided_by_the_deterministic_guard(monkeypatch):
    """Out-of-scope is a relevance call that the LLM may make; write attempts never reach the LLM."""
    calls = []

    def fake(system, user, model_cls, max_tokens=800):
        calls.append(user)
        return Plan(intents=[Intent.SQL_RETRIEVAL], filters=FilterSpec(unresolved_only=True, min_age_days=30))

    from app import router
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "structured", fake)
    assert router.make_plan("what's outstanding over 30 days?").source == "llm"   # rules alone say OUT_OF_SCOPE
    assert router.make_plan("mark C0042 as done").intents == [Intent.WRITE_REQUEST]
    assert calls == ["what's outstanding over 30 days?"], "a write attempt must never be sent to the LLM"


def test_unreachable_llm_stops_after_one_probe_instead_of_making_many_failing_calls(monkeypatch, tmp_path, capsys):
    probes, calls = [], []
    monkeypatch.setattr(compare_routers, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "complete", lambda *a, **k: probes.append(1))      # returns None = failed
    monkeypatch.setattr(llm, "_last_error", "BadRequestError: 400 credit balance is too low (request_id: req_123)")
    monkeypatch.setattr(llm, "structured", lambda *a, **k: calls.append(1))
    assert compare_routers.main(["--llm"]) == 2
    assert len(probes) == 1 and calls == [], "must not run the evaluation after a failed probe"
    out = capsys.readouterr().out
    assert "credit balance is too low" in out and "req_123" not in out
    assert not (tmp_path / "router_comparison.json").exists(), "no misleading report may be written"


def test_clean_error_collapses_request_ids():
    a = compare_routers.clean_error("400 low credit (request_id: req_A, path: /v1/messages)")
    b = compare_routers.clean_error("400 low credit (request_id: req_B, path: /v1/messages)")
    assert a == b == "400 low credit"
