"""Business vocabulary. Single source of truth for statuses, SLAs and scoring weights."""
from enum import Enum


class Status(str, Enum):
    OPEN = "OPEN"
    IN_PROGRESS = "IN_PROGRESS"
    PENDING_CUSTOMER = "PENDING_CUSTOMER"
    ESCALATED = "ESCALATED"
    RESOLVED = "RESOLVED"
    CLOSED = "CLOSED"
    REOPENED = "REOPENED"


class Priority(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class Category(str, Enum):
    PAYMENT = "PAYMENT"
    REFUND = "REFUND"
    DELIVERY = "DELIVERY"
    TECHNICAL = "TECHNICAL"
    ACCOUNT_ACCESS = "ACCOUNT_ACCESS"
    OTHER = "OTHER"


class Tier(str, Enum):
    STANDARD = "STANDARD"
    PREMIUM = "PREMIUM"
    ENTERPRISE = "ENTERPRISE"


# "Unresolved" = anything that still needs work. RESOLVED and CLOSED are terminal.
UNRESOLVED = {"OPEN", "IN_PROGRESS", "PENDING_CUSTOMER", "ESCALATED", "REOPENED"}
TERMINAL_STATUSES = {"RESOLVED", "CLOSED"}

# Resolution targets in calendar days, by ORIGINAL priority. Mirrored in
# data/policies/service_level_agreements.md (a test keeps them in sync).
SLA_DAYS = {"HIGH": 3, "MEDIUM": 7, "LOW": 14}

# Transparent priority score (see rules.priority_score and the complaint handling guidelines).
BASE_POINTS = {"LOW": 10, "MEDIUM": 30, "HIGH": 50}
TIER_POINTS = {"STANDARD": 0, "PREMIUM": 5, "ENTERPRISE": 10}
AGE_POINTS_PER_DAY, AGE_POINTS_CAP = 2, 20
OVERDUE_POINTS = 15
ESCALATION_POINTS_PER_LEVEL, ESCALATION_POINTS_CAP = 5, 10
NEGATIVE_SENTIMENT_POINTS = 5
HIGH_THRESHOLD, MEDIUM_THRESHOLD = 60, 35

DEPARTMENT_BY_CATEGORY = {
    "PAYMENT": "Finance",
    "REFUND": "Finance",
    "DELIVERY": "Logistics",
    "TECHNICAL": "Engineering",
    "ACCOUNT_ACCESS": "Support",
    "OTHER": "Support",
}
