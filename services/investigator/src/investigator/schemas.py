"""The structured answers the models must give. The JSON schema goes into each request."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Severity = Literal["low", "medium", "high", "critical"]
ActionType = Literal["block_ip", "isolate_host", "open_ticket"]
TechniqueId = Annotated[str, StringConstraints(pattern=r"^T\d{4}(\.\d{3})?$")]


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TriageResult(_Answer):
    summary: str = Field(max_length=800)
    hypotheses: list[str] = Field(max_length=3)
    priority_hint: Severity
    investigate: bool


class SqlQuery(_Answer):
    purpose: str = Field(max_length=200)
    sql: str = Field(max_length=2000)


class SqlPlan(_Answer):
    queries: list[SqlQuery] = Field(min_length=1, max_length=3)


class Citation(_Answer):
    evidence_id: str
    claim: str = Field(max_length=300)


class Verdict(_Answer):
    verdict: Literal["malicious", "suspicious", "benign"]
    confidence: float = Field(ge=0, le=1)
    severity: Severity
    techniques: list[TechniqueId]
    report_md: str = Field(max_length=6000)
    citations: list[Citation] = Field(min_length=1)


class FollowupAnswer(_Answer):
    answer_md: str = Field(max_length=2000)
    citations: list[Citation] = Field(min_length=1)


class ActionProposal(_Answer):
    action_type: ActionType
    target: str = Field(max_length=255)
    rationale: str = Field(max_length=2000)
    evidence_id: str


class ResponsePlan(_Answer):
    proposals: list[ActionProposal] = Field(max_length=3)
