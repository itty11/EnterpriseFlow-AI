"""Structured outputs. The router emits a Plan; tools accept validated arguments only."""
from __future__ import annotations

from datetime import date
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .domain import Category, Priority, Status, Tier


class Intent(str, Enum):
    SQL_RETRIEVAL = "SQL_RETRIEVAL"      # list / count complaint records
    POLICY_QA = "POLICY_QA"              # answer from policy documents (RAG)
    ANALYSIS = "ANALYSIS"                # prioritise, group, detect recurring issues
    REPORT = "REPORT"                    # produce a report
    ESCALATION = "ESCALATION"            # prepare an escalation for human approval
    WRITE_REQUEST = "WRITE_REQUEST"      # attempt to modify data / run SQL -> refused
    OUT_OF_SCOPE = "OUT_OF_SCOPE"
    CLARIFY = "CLARIFY"


TERMINAL_INTENTS = {Intent.WRITE_REQUEST.value, Intent.OUT_OF_SCOPE.value, Intent.CLARIFY.value}


class FilterSpec(BaseModel):
    """Everything a query can express. The LLM never writes SQL; code builds the query from this."""
    model_config = ConfigDict(extra="forbid")

    statuses: list[Status] | None = None
    unresolved_only: bool = False
    priorities: list[Priority] | None = Field(None, description="ORIGINAL priority stored on the record")
    categories: list[Category] | None = None
    min_age_days: int | None = Field(None, ge=0, le=3650, description="strictly older than N whole days")
    overdue_only: bool = False
    created_after: date | None = None
    created_before: date | None = None
    customer_tiers: list[Tier] | None = None
    limit: int = Field(200, ge=1, le=1000)


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intents: list[Intent] = Field(min_length=1)
    filters: FilterSpec = Field(default_factory=FilterSpec)
    policy_question: str | None = Field(None, max_length=500)
    report_title: str | None = Field(None, max_length=120)
    clarification: str | None = Field(None, max_length=300)
    confidence: float = Field(0.5, ge=0, le=1)
    source: Literal["rules", "llm"] = "rules"


# --- tool argument models -----------------------------------------------------------------------

class ComplaintIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    complaint_id: str = Field(pattern=r"^C\d{3,6}$")


class ComplaintIdsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    complaint_ids: list[str] = Field(min_length=1, max_length=1000)


class PolicySearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=2, max_length=500)
    k: int = Field(4, ge=1, le=8)


class TextArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000)


class RecurringArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    window_days: int = Field(30, ge=7, le=90)


class ReportArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(max_length=120)
    analysis: dict
    recurring: dict | None = None
    policy: list[dict] = Field(default_factory=list)


class EscalationArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    complaint_ids: list[str] = Field(min_length=1, max_length=200)
    report_markdown: str = Field(max_length=60000)
    note: str | None = Field(None, max_length=500)


class ApprovalIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approval_id: int
