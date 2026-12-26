"""Stand-ins for the graph's dependencies, and a driver that plays the outside world."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from investigator.admission import IncidentRow
from investigator.assets import load_assets
from investigator.config import ROOT, Price
from investigator.deps import Deps
from investigator.graph import pending_interrupts
from investigator.llm import ExchangeLLM, LLMClient, MemoryExchange, submit_answer
from investigator.prompts import PromptProvider
from investigator.sqlguard import ALLOWED_TABLES
from langgraph.types import Command

INCIDENT_ID = "4f9a6d3c-8b5e-4a7f-9ebc-6d5b0a2c3e41"
SOURCE = "198.18.5.7"
PRICES = {"cheap": Price(2.0, 10.0), "strong": Price(4.0, 20.0)}
COLUMNS = {
    table: {"event_id", "ts", "host", "line", "src_ip", "dst_ip", "label", "score"}
    for table in ALLOWED_TABLES
}


def incident(**changes: Any) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(
        (ROOT / "contracts/examples/incidents.open/valid-scan-then-bruteforce.json").read_text(
            encoding="utf-8"
        )
    )
    payload["correlation_key"] = {"type": "src_ip", "value": SOURCE}
    return payload | changes


class FakeAnalytics:
    def __init__(self, rows: dict[str, tuple[list[str], list[list[Any]]]] | None = None) -> None:
        self.rows = rows or {}
        self.queries: list[str] = []

    def query(
        self, sql: str, parameters: Mapping[str, Any] | None = None
    ) -> tuple[list[str], list[list[Any]]]:
        self.queries.append(sql)
        for marker, result in self.rows.items():
            if marker in sql:
                return result
        return [], []


@dataclass(frozen=True)
class Hit:
    doc_id: str
    title: str
    url: str
    text: str
    technique_ids: tuple[str, ...]


class FakeKnowledge:
    def search(self, query: str, *, k: int = 5, technique_id: str | None = None) -> Sequence[Hit]:
        technique = technique_id or "T1046"
        return [
            Hit(
                technique,
                f"Technique {technique}",
                f"https://example.invalid/{technique}",
                "Adversaries scan for services.",
                (technique,),
            )
        ]


class MemoryStore:
    """RunStore and IncidentRepo in dicts."""

    def __init__(self) -> None:
        self.proposals: dict[str, dict[str, Any]] = {}
        self.reports: dict[tuple[str, int], dict[str, Any]] = {}
        self.steps: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self.audit: dict[str, dict[str, Any]] = {}
        self.incidents: dict[tuple[str, int], IncidentRow] = {}

    def save_proposals(
        self, incident_id: str, revision: int, proposals: list[dict[str, Any]]
    ) -> None:
        for p in proposals:
            self.proposals.setdefault(p["proposal_id"], dict(p))

    def set_proposal_status(self, proposal_id: str, status: str) -> None:
        self.proposals[proposal_id]["status"] = status

    def save_report(self, report: dict[str, Any]) -> None:
        self.reports[report["incident_id"], report["revision"]] = report

    def save_steps(self, incident_id: str, revision: int, steps: list[dict[str, Any]]) -> None:
        self.steps[incident_id, revision] = steps

    def add_audit(self, entry: dict[str, Any]) -> None:
        self.audit.setdefault(entry["proposal_id"], entry)

    def revisions(self, incident_id: str) -> list[IncidentRow]:
        return [
            replace(r, has_report=key in self.reports)
            for key, r in self.incidents.items()
            if key[0] == incident_id
        ]

    def insert_queued(self, row: IncidentRow) -> None:
        self.incidents[row.incident_id, row.revision] = row

    def replace_queued(self, old_revision: int, row: IncidentRow) -> None:
        del self.incidents[row.incident_id, old_revision]
        self.incidents[row.incident_id, row.revision] = row

    def set_status(self, incident_id: str, revision: int, status: str) -> None:
        row = self.incidents[incident_id, revision]
        self.incidents[incident_id, revision] = replace(row, status=status)


class FakePublisher:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def publish(self, incident_id: str, message: dict[str, Any]) -> None:
        self.messages.append(message)


def make_deps(
    llm: LLMClient,
    *,
    analytics: FakeAnalytics | None = None,
    store: MemoryStore | None = None,
) -> Deps:
    return Deps(
        llm=llm,
        analytics=analytics or FakeAnalytics(),
        columns=COLUMNS,
        knowledge=FakeKnowledge(),
        assets=load_assets(ROOT / "infra/agents/assets.yaml"),
        quarantine_key="test-key",
        store=store or MemoryStore(),
        publisher=FakePublisher(),
    )


def exchange_llm(exchange: MemoryExchange, **kwargs: Any) -> ExchangeLLM:
    return ExchangeLLM(
        exchange, {"cheap": "cheap-model", "strong": "strong-model"}, PRICES, **kwargs
    )


def initial_state(payload: dict[str, Any], degraded: bool = False) -> dict[str, Any]:
    prompts = PromptProvider(ROOT / "services/investigator/prompts").fetch()
    return {
        "incident": payload,
        "revision": payload.get("revision", 1),
        "degraded": degraded,
        "prompts": prompts,
    }


ANSWERS: dict[str, Any] = {
    "triage": {
        "summary": "A scan followed by password guessing from one source.",
        "hypotheses": ["attack"],
        "priority_hint": "high",
        "investigate": True,
    },
    "investigator": {
        "queries": [
            {
                "purpose": "alerts",
                "sql": f"SELECT label FROM alerts_scored WHERE src_ip = '{SOURCE}'",  # noqa: S608
            }
        ]
    },
    "analyst": {
        "verdict": "malicious",
        "confidence": 0.8,
        "severity": "high",
        "techniques": ["T1046"],
        "report_md": "Scan then brute force.",
        "citations": [{"evidence_id": "kb:T1046", "claim": "scanning"}],
    },
    "responder": {
        "proposals": [
            {
                "action_type": "block_ip",
                "target": f"{SOURCE}/32",
                "rationale": "source of the attack",
                "evidence_id": "inc:correlation_key",
            }
        ]
    },
}


def message(request_id: str, value: Any, model: str = "test-model") -> dict[str, Any]:
    return {
        "id": request_id,
        "model": model,
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": json.dumps(value)}],
        "answered_at": "2026-12-24T10:00:00Z",
    }


def answer_open(exchange: MemoryExchange, answers: Callable[[str, int], Any]) -> list[str]:
    """Answer every open request; returns their nodes. `answers(node, asked)` gives the value."""
    nodes = []
    for record in exchange.open_records():
        asked = sum(r.node == record.node for r in exchange.records.values())
        ok, reasons = submit_answer(
            exchange, message(record.request_id, answers(record.node, asked))
        )
        assert ok, reasons
        nodes.append(record.node)
    return nodes


def drive(
    graph: Any,
    exchange: MemoryExchange,
    state: dict[str, Any],
    thread: str,
    answers: Callable[[str, int], Any] = lambda node, asked: ANSWERS[node],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Run until the end or an approval pause, answering model requests on the way."""
    config = {"configurable": {"thread_id": thread}}
    graph.invoke(state, config)
    nodes: list[str] = []
    for _ in range(20):
        interrupts = pending_interrupts(graph, config)
        if not interrupts or interrupts[0].value["kind"] == "approval":
            return nodes, [i.value for i in interrupts]
        nodes += answer_open(exchange, answers)
        graph.invoke(Command(resume={i.id: True for i in interrupts}), config)
    raise AssertionError("the run does not settle")


def decide(graph: Any, thread: str, decision: str = "approved") -> None:
    config = {"configurable": {"thread_id": thread}}
    interrupts = pending_interrupts(graph, config)
    decisions = [
        {
            "proposal_id": p["proposal_id"],
            "decision": decision,
            "decided_by": "analyst-1",
            "decided_at": "2026-12-24T10:05:00.000Z",
        }
        for i in interrupts
        for p in i.value["proposals"]
    ]
    graph.invoke(Command(resume={i.id: {"decisions": decisions} for i in interrupts}), config)
