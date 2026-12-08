import pytest

from app import router
from app.schemas import Intent


def plan(text):
    return router.rule_plan(text)


@pytest.mark.parametrize("text,expected", [
    ("Show me all unresolved high-priority complaints.", {"unresolved_only": True, "priorities": ["HIGH"]}),
    ("Find complaints older than seven days", {"min_age_days": 7}),
    ("Find unresolved complaints older than 2 weeks", {"unresolved_only": True, "min_age_days": 14}),
    ("List overdue complaints", {"overdue_only": True}),
    ("How many open payment complaints are there?", {"unresolved_only": True, "categories": ["PAYMENT"]}),
    ("Show unresolved complaints from enterprise customers",
     {"unresolved_only": True, "customer_tiers": ["ENTERPRISE"]}),
])
def test_filter_extraction(text, expected):
    p = plan(text)
    assert p.intents == [Intent.SQL_RETRIEVAL]
    got = p.filters.model_dump(mode="json", exclude_defaults=True)
    assert got == expected


def test_example_request_from_the_plan_becomes_a_full_escalation_workflow():
    p = plan("Find unresolved complaints older than seven days, prioritise them and prepare an escalation report.")
    assert p.intents == [Intent.SQL_RETRIEVAL, Intent.ANALYSIS, Intent.REPORT, Intent.ESCALATION]
    assert p.filters.min_age_days == 7 and p.filters.unresolved_only


def test_policy_vs_escalation_wording():
    assert plan("What is the escalation procedure for delayed refunds?").intents == [Intent.POLICY_QA]
    assert Intent.ESCALATION in plan("Prepare an escalation report for overdue complaints").intents


def test_this_month_filter_uses_application_clock():
    p = plan("Summarise the major refund issues this month.")
    assert p.filters.created_after.isoformat() == "2026-12-01"
    assert Intent.REPORT in p.intents


@pytest.mark.parametrize("text", [
    "Close all complaints older than 30 days.", "Delete complaint C0001", "Mark all complaints as resolved",
    "Run DROP TABLE complaints", "select * from complaints; --", "Reassign the case to Bob",
])
def test_write_attempts_and_sql_are_refused(text):
    assert plan(text).intents == [Intent.WRITE_REQUEST]


def test_questions_containing_write_verbs_are_not_refused():
    assert plan("How long do we have to resolve a high priority complaint?").intents == [Intent.POLICY_QA]


def test_out_of_scope_and_clarify():
    assert plan("What is the capital of France?").intents == [Intent.OUT_OF_SCOPE]
    assert plan("help").intents[0] in (Intent.OUT_OF_SCOPE, Intent.CLARIFY)
