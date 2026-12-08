"""Transparent, deterministic business rules (no LLM involved)."""
from __future__ import annotations

import re
from datetime import datetime

from . import config
from .domain import (AGE_POINTS_CAP, AGE_POINTS_PER_DAY, BASE_POINTS, ESCALATION_POINTS_CAP,
                     ESCALATION_POINTS_PER_LEVEL, HIGH_THRESHOLD, MEDIUM_THRESHOLD,
                     NEGATIVE_SENTIMENT_POINTS, OVERDUE_POINTS, TIER_POINTS, UNRESOLVED)

# --- age / overdue ---------------------------------------------------------------------------


def age_days(created: datetime, as_of: datetime | None = None) -> int:
    """Whole calendar days since creation. 'Older than N days' means age_days > N."""
    as_of = as_of or config.now()
    return (as_of - created).days


def is_overdue(status: str, deadline: datetime, as_of: datetime | None = None) -> bool:
    """Overdue = still unresolved AND past the resolution deadline."""
    as_of = as_of or config.now()
    return status in UNRESOLVED and deadline < as_of


# --- priority --------------------------------------------------------------------------------


def priority_score(original_priority: str, age: int, overdue: bool, tier: str,
                   escalation_level: int, sentiment: str | None) -> dict:
    """Additive, explainable score (0-100). Returns the score, level and the reasons."""
    reasons: list[str] = []
    total = BASE_POINTS[original_priority]
    reasons.append(f"original priority {original_priority}: +{total}")
    pts = min(age * AGE_POINTS_PER_DAY, AGE_POINTS_CAP)
    if pts:
        total += pts
        reasons.append(f"age {age}d: +{pts}")
    if overdue:
        total += OVERDUE_POINTS
        reasons.append(f"past resolution deadline: +{OVERDUE_POINTS}")
    pts = TIER_POINTS.get(tier, 0)
    if pts:
        total += pts
        reasons.append(f"{tier} customer: +{pts}")
    pts = min(escalation_level * ESCALATION_POINTS_PER_LEVEL, ESCALATION_POINTS_CAP)
    if pts:
        total += pts
        reasons.append(f"escalation level {escalation_level}: +{pts}")
    if sentiment == "negative":
        total += NEGATIVE_SENTIMENT_POINTS
        reasons.append(f"negative sentiment: +{NEGATIVE_SENTIMENT_POINTS}")
    total = min(total, 100)
    level = "HIGH" if total >= HIGH_THRESHOLD else "MEDIUM" if total >= MEDIUM_THRESHOLD else "LOW"
    return {"score": total, "level": level, "reasons": reasons}


# --- classification (keyword baseline) -------------------------------------------------------

_CAT_RULES: dict[str, list[tuple[str, float]]] = {
    "PAYMENT": [(r"\bcharged\b", 3), (r"\bpayments?\b", 2), (r"\bcard\b", 1.5), (r"\binvoices?\b", 1),
                (r"\bbilling\b", 2), (r"\bdeducted\b", 3), (r"\bdeclined\b", 2), (r"\bdouble charge", 3)],
    "REFUND": [(r"\brefund(ed|s)?\b", 3), (r"\bmoney back\b", 3), (r"\breturn(ed)?\b", 1),
               (r"\bcredit note\b", 2)],
    "DELIVERY": [(r"\bdeliver\w*", 3), (r"\b(parcel|package|courier|shipment|shipping|tracking)\b", 3),
                 (r"\barriv(e|ed|es|al)\b", 1), (r"\bdamaged\b", 1.5), (r"\bwrong address\b", 2)],
    "TECHNICAL": [(r"\b(app|website|site|server)\b", 2),
                  (r"\b(crash\w*|bug|glitch|error \d+|error|not working|freez\w*)\b", 3),
                  (r"\bupdate\b", 0.5), (r"\bnotifications?\b", 1)],
    "ACCOUNT_ACCESS": [(r"\blog ?in\b", 3), (r"\bpassword\b", 3), (r"\blocked\b", 2.5),
                       (r"\b(two-factor|2fa|otp)\b", 3), (r"\baccount\b", 1)],
}
_CAT_RE = {c: [(re.compile(p, re.I), w) for p, w in rules] for c, rules in _CAT_RULES.items()}
_MIN_CLASSIFY_SCORE = 2.0


def classify_text(text: str) -> dict:
    scores = {c: sum(w * len(rx.findall(text)) for rx, w in rules) for c, rules in _CAT_RE.items()}
    best = max(scores, key=scores.get)
    total = sum(scores.values())
    if scores[best] < _MIN_CLASSIFY_SCORE:
        return {"category": "OTHER", "confidence": 0.0, "scores": scores}
    return {"category": best, "confidence": round(scores[best] / total, 2), "scores": scores}


# --- sentiment -------------------------------------------------------------------------------

_EMOTION = ["unacceptable", "frustrat", "angry", "furious", "terrible", "awful", "worst", "disappoint",
            "ridiculous", "horrible", "outraged", "fed up", "useless", "scam", "never again", "not happy",
            "very upset", "appalling"]
_ISSUE = ["charged twice", "not arrived", "never arrives", "no update", "damaged", "deducted", "locked",
          "crash", "still not", "wrong address", "declined", "delayed"]
_POSITIVE = ["thank", "appreciate", "great", "pleased", "helpful", "happy with"]
_hf_pipe = None


def sentiment(text: str) -> str:
    """negative | neutral | positive. Lexicon by default; SENTIMENT_BACKEND=hf uses a 3-class model."""
    global _hf_pipe
    if config.sentiment_backend() == "hf":
        try:
            if _hf_pipe is None:
                from transformers import pipeline  # optional dependency
                _hf_pipe = pipeline("sentiment-analysis",
                                    model="cardiffnlp/twitter-roberta-base-sentiment-latest")
            return _hf_pipe(text[:512])[0]["label"].lower()
        except Exception:  # fall back silently to the lexicon
            pass
    t = text.lower()
    neg = sum(1.0 for w in _EMOTION if w in t) + sum(0.5 for w in _ISSUE if w in t)
    if t.count("!") >= 2:
        neg += 1
    pos = sum(1.0 for w in _POSITIVE if w in t)
    if neg >= 1.0 and neg > pos:
        return "negative"
    if pos > neg:
        return "positive"
    return "neutral"


# --- recurring issue patterns ------------------------------------------------------------------

ISSUE_PATTERNS = {
    "payment_failure": r"payment failed|card .*declined|charged twice|deducted",
    "delayed_refund": r"refund .*(not (arrived|received)|delayed|promised)",
    "partial_refund": r"refunded less",
    "late_or_missing_delivery": r"supposed to arrive|no update|never arrived|courier",
    "damaged_delivery": r"damaged",
    "wrong_address": r"wrong address",
    "login_failure": r"cannot log in|can't log in|password reset|account is locked|two-factor",
    "app_or_site_error": r"app crashes|error 500|not working after",
}
_ISSUE_RE = {k: re.compile(v, re.I) for k, v in ISSUE_PATTERNS.items()}


def issue_tags(text: str) -> list[str]:
    return [k for k, rx in _ISSUE_RE.items() if rx.search(text)]
