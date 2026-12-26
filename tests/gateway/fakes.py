"""An in-memory Store and ClickHouse, and an app built on them."""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import fakeredis
from fastapi.testclient import TestClient
from gateway.app import Deps, create_app
from gateway.db import DecisionContext, IncidentFilter, Refused, Row, decision_refusal
from gateway.stream import Broadcaster
from gateway.users import hash_password
from investigator.config import ROOT

SECRET = "test-secret-" + "x" * 40
PASSWORD = "correct horse battery staple"  # noqa: S105
INCIDENT = "4f9a6d3c-8b5e-4a7f-9ebc-6d5b0a2c3e41"
ALLOWED = "11111111-1111-4111-8111-111111111111"
BLOCKED = "22222222-2222-4222-8222-222222222222"
NOW = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
HEADERS = {"X-Sentinel-Request": "1"}
_HASH = hash_password(PASSWORD)


def payload() -> dict[str, Any]:
    text = (ROOT / "contracts/examples/incidents.open/valid-scan-then-bruteforce.json").read_text(
        encoding="utf-8"
    )
    value: dict[str, Any] = json.loads(text)
    value["incident_id"] = INCIDENT
    return value


@dataclass
class FakeStore:
    users: dict[str, dict[str, Any]] = field(default_factory=dict)
    status: str = "awaiting_approval"
    latest_revision: int = 1
    needs_full_run: bool = False
    exhausted: bool = False
    backend: str = "exchange"
    report: bool = True
    decisions: list[dict[str, Any]] = field(default_factory=list)
    followups: list[dict[str, Any]] = field(default_factory=list)
    requeues: list[tuple[str, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        for name in ("analyst", "admin"):
            self.users[name] = {
                "username": name,
                "password_hash": _HASH,
                "role": name,
                "disabled": False,
            }

    async def ping(self) -> None:
        return None

    async def get_user(self, username: str) -> Row | None:
        return self.users.get(username)

    async def upsert_user(self, username: str, password_hash: str, role: str) -> None:
        self.users[username] = {
            "username": username,
            "password_hash": password_hash,
            "role": role,
            "disabled": False,
        }

    async def set_password_hash(self, username: str, password_hash: str) -> None:
        self.users[username]["password_hash"] = password_hash

    def _row(self) -> dict[str, Any]:
        return {
            "incident_id": INCIDENT,
            "revision": self.latest_revision,
            "status": self.status,
            "payload": payload(),
            "degraded": self.needs_full_run,
            "needs_full_run": self.needs_full_run,
            "verdict": {"verdict": "malicious"},
            "report_techniques": ["T1046"],
            "cached_from": None,
        }

    async def list_incidents(self, query: IncidentFilter) -> list[Row]:
        row = self._row()
        if query.status and row["status"] != query.status:
            return []
        if query.severity and row["payload"]["severity"] != query.severity:
            return []
        return [row]

    async def get_incident(self, incident_id: str) -> Row | None:
        return self._row() if incident_id == INCIDENT else None

    async def get_report(self, incident_id: str, revision: int) -> Row | None:
        return await self.latest_report(incident_id)

    async def latest_report(self, incident_id: str) -> Row | None:
        if not self.report:
            return None
        return {
            "incident_id": INCIDENT,
            "revision": 1,
            "verdict": {"verdict": "malicious", "confidence": 0.8, "severity": "high"},
            "report_md": "Scan then brute force.",
            "techniques": ["T1046"],
            "citations": [{"evidence_id": "kb:T1046", "claim": "scanning"}],
            "unsupported_claims": [],
            "models": {"cheap": "m"},
            "estimated_tokens": 10,
            "estimated_cost_usd": 0.001,
            "degraded": False,
            "cached_from": None,
            "prompt_versions": {"triage": "local"},
            "created_at": NOW,
            "langfuse_trace_id": "abc",
        }

    async def get_steps(self, incident_id: str, revision: int) -> list[Row]:
        return [
            {
                "seq": 1,
                "node": "triage",
                "started_at": NOW,
                "ended_at": NOW,
                "llm_request_ids": ["r1"],
                "note": "",
            }
        ]

    def _proposal(self, pid: str, allowed: bool) -> dict[str, Any]:
        return {
            "proposal_id": uuid.UUID(pid),
            "incident_id": INCIDENT,
            "revision": 1,
            "action_type": "block_ip",
            "target": "198.18.5.7",
            "rationale": "source",
            "evidence_id": "inc:correlation_key",
            "gate_allowed": allowed,
            "gate_reason": "" if allowed else "protected",
            "status": "proposed" if allowed else "blocked",
        }

    async def get_proposals(self, incident_id: str, revision: int) -> list[Row]:
        return [self._proposal(ALLOWED, True), self._proposal(BLOCKED, False)]

    async def get_decisions(self, incident_id: str) -> list[Row]:
        return list(self.decisions)

    async def get_audit(self, incident_id: str) -> list[Row]:
        return []

    async def get_followups(self, incident_id: str) -> list[Row]:
        return list(self.followups)

    async def add_decision(
        self, incident_id: str, proposal_id: str, decision: str, analyst: str, note: str
    ) -> Row:
        context = None
        if incident_id == INCIDENT and proposal_id in (ALLOWED, BLOCKED):
            context = DecisionContext(
                proposal_revision=1,
                latest_revision=self.latest_revision,
                run_status=self.status,
                gate_allowed=proposal_id == ALLOWED,
                decided=any(d["proposal_id"] == proposal_id for d in self.decisions),
            )
        if reason := decision_refusal(context):
            raise Refused(reason)
        row = {
            "proposal_id": proposal_id,
            "decision": decision,
            "analyst": analyst,
            "decided_at": NOW,
            "note": note or None,
        }
        self.decisions.append(row)
        return row

    async def add_followup(self, incident_id: str, question: str, asked_by: str) -> Row:
        if not self.report:
            raise Refused("this incident has no report to ask about yet")
        row = {
            "id": uuid.uuid4(),
            "revision": 1,
            "question": question,
            "asked_by": asked_by,
            "status": "queued",
            "answer_md": None,
            "citations": [],
            "reason": None,
            "created_at": NOW,
            "answered_at": None,
        }
        self.followups.append(row)
        return row

    async def add_requeue(self, incident_id: str, requested_by: str) -> None:
        self.requeues.append((incident_id, requested_by))

    async def service_info(self) -> Row | None:
        return {"llm_backend": self.backend, "budget_exhausted": self.exhausted}


class FakeAlerts:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def by_ids(self, ids: Sequence[str]) -> list[dict[str, Any]]:
        self.asked = list(ids)
        return [
            {
                "event_id": str(ids[0]),
                "ts": NOW,
                "kind": "flow",
                "label": "PortScan",
                "score": 0.9,
                "anomaly_score": None,
                "src_ip": "198.18.5.7",
                "dst_ip": "198.19.5.10",
                "host": None,
                "top_features": [{"name": "f", "value": 1.0, "contribution": 0.2}],
            }
        ]


@dataclass
class App:
    client: TestClient
    store: FakeStore
    redis: Any
    broadcaster: Broadcaster
    alerts: FakeAlerts

    def login(self, username: str = "analyst", password: str = PASSWORD) -> Any:
        return self.client.post(
            "/auth/login", json={"username": username, "password": password}, headers=HEADERS
        )


def build(**store: Any) -> App:
    """The app on fakes. `docs=True` serves /docs; the rest goes to the FakeStore."""
    docs = bool(store.pop("docs", False))
    data = FakeStore(**store)
    redis = fakeredis.FakeAsyncRedis()
    broadcaster = Broadcaster()
    alerts = FakeAlerts()
    deps = Deps(
        store=data,
        redis=redis,
        alerts=alerts,
        broadcaster=broadcaster,
        jwt_secret=SECRET,
        langfuse_host="https://cloud.langfuse.com",
        langfuse_project_id="p1",
        docs=docs,
    )
    return App(TestClient(create_app(deps)), data, redis, broadcaster, alerts)
