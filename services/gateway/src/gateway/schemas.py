"""Request and response models: everything in /openapi.json comes from here."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Role = Literal["analyst", "admin"]
Severity = Literal["low", "medium", "high", "critical"]
Choice = Literal["approved", "rejected"]
MAX_QUESTION = 500
MAX_NOTE = 500


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginRequest(_Request):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class DecisionRequest(_Request):
    proposal_id: str = Field(max_length=64)
    decision: Choice
    note: str = Field(default="", max_length=MAX_NOTE)


class FollowupRequest(_Request):
    question: str = Field(min_length=1, max_length=MAX_QUESTION)


class Me(BaseModel):
    username: str
    role: Role


class Meta(BaseModel):
    llm_backend: Literal["exchange", "scripted"]
    version: str


class IncidentSummary(BaseModel):
    incident_id: str
    revision: int
    status: str
    severity: Severity
    key_type: str
    key_value: str
    first_seen: datetime
    last_seen: datetime
    alert_count: int
    verdict: str | None
    techniques: list[str]
    degraded: bool
    needs_full_run: bool
    cached_from: str | None


class IncidentPage(BaseModel):
    items: list[IncidentSummary]
    next_cursor: str | None


class Report(BaseModel):
    revision: int
    verdict: str | None
    confidence: float | None
    severity: str | None
    report_md: str
    techniques: list[str]
    citations: list[dict[str, str]]
    unsupported_claims: list[str]
    models: dict[str, str]
    estimated_tokens: int
    estimated_cost_usd: float
    degraded: bool
    cached_from: str | None
    prompt_versions: dict[str, str]
    created_at: datetime


class Step(BaseModel):
    seq: int
    node: str
    started_at: datetime
    ended_at: datetime
    llm_requests: int
    note: str


class Proposal(BaseModel):
    proposal_id: str
    revision: int
    action_type: str
    target: str
    rationale: str
    evidence_id: str
    gate_allowed: bool
    gate_reason: str
    status: str


class Decision(BaseModel):
    proposal_id: str
    decision: Choice
    analyst: str
    decided_at: datetime
    note: str | None


class AuditRow(BaseModel):
    proposal_id: str
    action_type: str
    target: str
    decision: str
    decided_by: str
    decided_at: datetime
    simulated: bool
    recorded_at: datetime


class Followup(BaseModel):
    id: str
    revision: int
    question: str
    asked_by: str
    status: Literal["queued", "waiting_llm", "answered", "failed", "refused"]
    answer_md: str | None
    citations: list[dict[str, str]]
    reason: str | None
    created_at: datetime
    answered_at: datetime | None


class IncidentDetail(BaseModel):
    summary: IncidentSummary
    incident: dict[str, Any]
    report: Report | None
    steps: list[Step]
    proposals: list[Proposal]
    decisions: list[Decision]
    audit: list[AuditRow]
    followups: list[Followup]
    langfuse_url: str | None


class TopFeature(BaseModel):
    name: str
    value: float | str | None
    contribution: float


class Alert(BaseModel):
    event_id: str
    ts: datetime
    kind: str
    label: str
    score: float
    anomaly_score: float | None
    src_ip: str | None
    dst_ip: str | None
    host: str | None
    top_features: list[TopFeature]


class Requeued(BaseModel):
    incident_id: str
    requested_by: str


class Health(BaseModel):
    status: str
    checks: dict[str, bool]
