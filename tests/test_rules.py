import re
from datetime import timedelta

from app import config, rules
from app.domain import SLA_DAYS, HIGH_THRESHOLD
from tests.conftest import AS_OF


def test_age_boundary_is_whole_days():
    assert rules.age_days(AS_OF - timedelta(days=7)) == 7
    assert rules.age_days(AS_OF - timedelta(days=7, hours=23)) == 7
    assert rules.age_days(AS_OF - timedelta(days=8)) == 8


def test_terminal_statuses_are_never_overdue():
    past = AS_OF - timedelta(days=1)
    assert rules.is_overdue("OPEN", past) is True
    assert rules.is_overdue("RESOLVED", past) is False
    assert rules.is_overdue("CLOSED", past) is False
    assert rules.is_overdue("OPEN", AS_OF + timedelta(days=1)) is False


def test_priority_score_is_additive_and_explainable():
    r = rules.priority_score("HIGH", 9, True, "STANDARD", 0, "negative")
    assert r["score"] == 50 + 18 + 15 + 5 == 88
    assert r["level"] == "HIGH" and len(r["reasons"]) == 4
    assert rules.priority_score("LOW", 1, False, "STANDARD", 0, "neutral")["level"] == "LOW"
    assert rules.priority_score("HIGH", 500, True, "ENTERPRISE", 9, "negative")["score"] <= 100


def test_classifier_and_sentiment_basics():
    assert rules.classify_text("I was charged twice for order ORD-1")["category"] == "PAYMENT"
    assert rules.classify_text("My refund has still not arrived")["category"] == "REFUND"
    assert rules.classify_text("The app crashes when I open it")["category"] == "TECHNICAL"
    assert rules.classify_text("Hello there")["category"] == "OTHER"
    assert rules.sentiment("This is unacceptable and I am very frustrated!") == "negative"
    assert rules.sentiment("Thanks for your help, I appreciate it") == "positive"
    assert rules.sentiment("Please advise.") == "neutral"


def test_sla_policy_document_matches_code():
    text = (config.POLICY_DIR / "service_level_agreements.md").read_text(encoding="utf-8")
    for prio, days in SLA_DAYS.items():
        m = re.search(rf"{prio} priority: (\d+) calendar days", text)
        assert m and int(m.group(1)) == days, f"{prio} SLA differs between code and policy"


def test_priority_formula_in_guidelines_matches_code():
    text = (config.POLICY_DIR / "complaint_handling_guidelines.md").read_text(encoding="utf-8")
    assert "LOW 10, MEDIUM 30, HIGH 50" in text
    assert f"A score of {HIGH_THRESHOLD} or more is HIGH" in text
