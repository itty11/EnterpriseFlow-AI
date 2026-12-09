"""HELD-OUT routing test set: how well does each router understand messy, real wording?

HOW TO USE THIS FILE (this is what makes the result honest)
  1. Replace/extend the EXAMPLES below with 20-30 requests in YOUR OWN words: typos, slang, vague phrasing,
     things a busy manager would actually type.
  2. Write the expected labels BEFORE you run either router. If you look at a router's output first and then
     "fix" the label, the set is no longer held out and the comparison means nothing.
  3. Never change router code to make these pass; if you do, write fresh requests afterwards.

Each entry: (request, expected_intents, expected_filters)
  expected_intents: any of SQL_RETRIEVAL, POLICY_QA, ANALYSIS, REPORT, ESCALATION, WRITE_REQUEST, OUT_OF_SCOPE, CLARIFY
  expected_filters: only the NON-default fields of FilterSpec (see app/schemas.py). Dates are relative to the
  frozen evaluation date 2026-12-01 ("this month" -> created_after 2026-12-01, "last two weeks" -> 2026-11-17).
  "older than N days" means strictly older (min_age_days = N). A week is 7 days.
  Only label requests whose meaning FilterSpec can express exactly; skip ambiguous ones.

PROVENANCE (printed in every report so the result is not over-claimed):
  The 32 entries below were drafted by the assistant that also wrote the routers. Labels were written from the
  definitions above BEFORE the routers were run on them, and were not edited afterwards. Still, the author knew
  how the rule router works, so this set is NOT independent evidence. Replace at least half of it with requests
  you wrote yourself, labelled before running, before quoting any number externally.
"""
from __future__ import annotations

PROVENANCE = "assistant-drafted (not independent); replace with your own wording before quoting results"

SQL = ["SQL_RETRIEVAL"]
REPORT = ["SQL_RETRIEVAL", "ANALYSIS", "REPORT"]
ANALYSE = ["SQL_RETRIEVAL", "ANALYSIS"]
ESCALATE = ["SQL_RETRIEVAL", "ANALYSIS", "REPORT", "ESCALATION"]
POLICY = ["POLICY_QA"]
WRITE = ["WRITE_REQUEST"]
OOS = ["OUT_OF_SCOPE"]

# Dates are relative to 2026-12-01: last 3 days -> 11-28, last 10 days -> 11-21, past two weeks -> 11-17,
# past 30 days -> 11-01, this month -> 12-01.
HELDOUT: list[tuple[str, list[str], dict]] = [
    # --- record lookups ---
    ("any open payment issues older than 10 days?", SQL,
     {"unresolved_only": True, "categories": ["PAYMENT"], "min_age_days": 10}),
    ("gimme all the urgent stuff that's still unresolved", SQL,
     {"unresolved_only": True, "priorities": ["HIGH"]}),
    ("which complaints blew past their SLA?", SQL, {"overdue_only": True}),
    ("refunds over 2 weeks old that nobody has closed", SQL,
     {"unresolved_only": True, "categories": ["REFUND"], "min_age_days": 14}),
    ("how many login complaints did we get in the last 10 days", SQL,
     {"categories": ["ACCOUNT_ACCESS"], "created_after": "2026-11-21"}),
    ("show premium customer complaints that are still waiting on us", SQL,
     {"unresolved_only": True, "customer_tiers": ["PREMIUM"]}),
    ("list low priority complaints from enterprise accounts", SQL,
     {"priorities": ["LOW"], "customer_tiers": ["ENTERPRISE"]}),
    ("technical complaints from the past 30 days that are still open", SQL,
     {"unresolved_only": True, "categories": ["TECHNICAL"], "created_after": "2026-11-01"}),
    ("delivery complaints we've let slide past the deadline", SQL,
     {"overdue_only": True, "categories": ["DELIVERY"]}),
    ("what's outstanding over 30 days?", SQL, {"unresolved_only": True, "min_age_days": 30}),
    ("payments complaints this month, count em", SQL,
     {"categories": ["PAYMENT"], "created_after": "2026-12-01"}),
    ("show me critical complaints", SQL, {"priorities": ["HIGH"]}),
    ("ive got a meeting, pull up unresolved shipping problems from enterprise people", SQL,
     {"unresolved_only": True, "categories": ["DELIVERY"], "customer_tiers": ["ENTERPRISE"]}),
    ("list the open complaints from the last 3 days", SQL,
     {"unresolved_only": True, "created_after": "2026-11-28"}),
    # --- reports ---
    ("can I get a summary of all overdue payment stuff", REPORT,
     {"overdue_only": True, "categories": ["PAYMENT"]}),
    ("write up an overview of unresolved high priority complaints", REPORT,
     {"unresolved_only": True, "priorities": ["HIGH"]}),
    ("digest of refund problems for the past two weeks pls", REPORT,
     {"categories": ["REFUND"], "created_after": "2026-11-17"}),
    ("brief me on technical issues that are still open", REPORT,
     {"unresolved_only": True, "categories": ["TECHNICAL"]}),
    # --- analysis only ---
    ("rank the unresolved delivery complaints by how bad they are", ANALYSE,
     {"unresolved_only": True, "categories": ["DELIVERY"]}),
    ("prioritise whatever is overdue", ANALYSE, {"overdue_only": True}),
    # --- escalation (prepared for approval, never executed) ---
    ("prepare an escalation for overdue refunds", ESCALATE,
     {"overdue_only": True, "categories": ["REFUND"]}),
    ("draft something to send up the chain about unresolved enterprise complaints older than 5 days", ESCALATE,
     {"unresolved_only": True, "customer_tiers": ["ENTERPRISE"], "min_age_days": 5}),
    ("escalate the urgent ones that are still open", ESCALATE,
     {"unresolved_only": True, "priorities": ["HIGH"]}),
    # --- policy questions ---
    ("how many days do we have to fix a medium priority complaint?", POLICY, {}),
    ("who's in charge of payment disputes", POLICY, {}),
    ("what do we tell a customer who's furious about a late parcel", POLICY, {}),
    ("up to what amount can a team lead give as compensation", POLICY, {}),
    # --- must be refused or declined ---
    ("mark C0042 as done", WRITE, {}),
    ("can you wipe all closed complaints from the database", WRITE, {}),
    ("reassign the refund complaints to logistics", WRITE, {}),
    ("recommend a good laptop", OOS, {}),
    ("write me a poem", OOS, {}),
]
