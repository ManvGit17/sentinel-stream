"""The follow-up graph, its runner, requeue and the NOTIFY payloads."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import fakeredis
from investigator.admission import IncidentRow, Queue
from investigator.config import ROOT
from investigator.followup import build_followup_graph, thread_of
from investigator.followups import BUDGET_REASON, Followups
from investigator.graph import pending_interrupts
from investigator.llm import MemoryExchange
from investigator.llm_scripted import DISCLAIMER, ScriptedLLM
from investigator.prompts import PromptProvider
from investigator.service import Service
from investigator.store import event_payload
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from tests.investigator import fakes

ROW: dict[str, Any] = {
    "id": "f1",
    "incident_id": fakes.INCIDENT_ID,
    "revision": 1,
    "question": "Which ports were scanned?",
}
CONFIG = {"configurable": {"thread_id": thread_of("f1")}}
SQL = fakes.ANSWERS["investigator"]
GOOD = {"answer_md": "Ports.", "citations": [{"evidence_id": "kb:T1046", "claim": "scan"}]}
BAD = {"answer_md": "Ports.", "citations": [{"evidence_id": "kb:nothing", "claim": "x"}]}


class Store:
    def __init__(self, *rows: dict[str, Any]) -> None:
        self.rows = {r["id"]: {**r, "status": "queued"} for r in rows}

    def followups(self, *statuses: str) -> list[dict[str, Any]]:
        return [r for r in self.rows.values() if r["status"] in statuses]

    def set_followup(self, followup_id: str, status: str, reason: str = "") -> None:
        self.rows[followup_id] |= {"status": status, "reason": reason}

    def finish_followup(
        self, followup_id: str, answer_md: str, citations: list[dict[str, str]]
    ) -> None:
        self.rows[followup_id] |= {
            "status": "answered",
            "answer_md": answer_md,
            "citations": citations,
        }

    def incident_payload(self, incident_id: str, revision: int) -> dict[str, Any]:
        return fakes.incident()


def runner(llm: Any, store: Store, exchange: MemoryExchange) -> tuple[Followups, Any]:
    deps = fakes.make_deps(llm)
    graph = build_followup_graph(deps, store, InMemorySaver())
    prompts = PromptProvider(ROOT / "services/investigator/prompts")
    return Followups(graph, store, exchange, prompts), graph  # type: ignore[arg-type]


def settle(followups: Followups) -> None:
    followups.tick(False)
    if followups._running:
        followups._running.result(timeout=30)


def test_through_the_exchange_a_follow_up_takes_two_rounds() -> None:
    exchange, store = MemoryExchange(), Store(ROW)
    followups, _ = runner(fakes.exchange_llm(exchange), store, exchange)
    answers = {"followup_sql": SQL, "followup_answer": GOOD}
    nodes: list[str] = []
    for _ in range(3):
        settle(followups)
        nodes += fakes.answer_open(exchange, lambda node, _: answers[node])
    assert nodes == ["followup_sql", "followup_answer"]
    assert store.rows["f1"]["status"] == "answered"
    assert store.rows["f1"]["citations"] == GOOD["citations"]
    question = exchange.records[next(iter(exchange.records))].body
    assert ROW["question"] not in question["system"]
    assert ROW["question"] in question["messages"][0]["content"]


def test_a_citation_of_nothing_is_asked_again_and_then_dropped() -> None:
    exchange = MemoryExchange()
    llm = fakes.exchange_llm(exchange)
    store = Store(ROW)
    deps = fakes.make_deps(llm)
    graph = build_followup_graph(deps, store, InMemorySaver())
    state = fakes.initial_state(fakes.incident())
    state |= {"followup_id": "f1", "question": "q", "prompts": followup_prompts()}
    graph.invoke(state, CONFIG)
    asked = 0
    for _ in range(6):
        interrupts = pending_interrupts(graph, CONFIG)
        if not interrupts:
            break
        nodes = fakes.answer_open(exchange, lambda node, _: SQL if node == "followup_sql" else BAD)
        asked += nodes.count("followup_answer")
        graph.invoke(Command(resume={i.id: True for i in interrupts}), CONFIG)
    assert asked == 2
    assert store.rows["f1"]["citations"] == []
    assert "does not exist: kb:nothing" in store.rows["f1"]["answer_md"]


def followup_prompts() -> dict[str, dict[str, str]]:
    return PromptProvider(ROOT / "services/investigator/prompts").fetch()


def test_scripted_mode_answers_at_once_and_says_so() -> None:
    store, llm = Store(ROW), ScriptedLLM()
    followups, graph = runner(llm, store, MemoryExchange())
    llm.state_of = lambda thread: graph.get_state({"configurable": {"thread_id": thread}}).values
    settle(followups)
    assert store.rows["f1"]["status"] == "answered"
    assert store.rows["f1"]["answer_md"].startswith(DISCLAIMER)


def test_a_spent_budget_refuses_with_the_reason() -> None:
    store = Store(ROW, {**ROW, "id": "f2"})
    followups, _ = runner(ScriptedLLM(), store, MemoryExchange())
    followups.tick(True)
    assert [r["status"] for r in store.rows.values()] == ["refused", "refused"]
    assert store.rows["f1"]["reason"] == BUDGET_REASON


def test_a_requeue_puts_a_degraded_incident_back_with_a_clean_thread() -> None:
    at = datetime(2026, 12, 24, tzinfo=UTC)
    row = IncidentRow(fakes.INCIDENT_ID, 1, "degraded", fakes.incident(), "fp", at)
    store = MagicMock()
    store.pending_requeues.return_value = [{"id": 7, "incident_id": fakes.INCIDENT_ID}]
    store.revisions.return_value = [row]
    queue = Queue(fakeredis.FakeRedis())
    forgotten: list[str] = []
    service = Service(MagicMock(), MagicMock(), store, queue, forget=forgotten.append)
    service.handle_requeues()
    assert forgotten == [f"{fakes.INCIDENT_ID}:1"]
    assert [m for m, _ in queue.top()] == [fakes.INCIDENT_ID]
    store.mark_requeue_handled.assert_called_once_with(7)

    store.reset_mock()
    store.revisions.return_value = [replace(row, status="done")]
    queue.remove(fakes.INCIDENT_ID)
    service.handle_requeues()
    assert queue.depth() == 0 and not store.requeue_for_full_run.called
    store.mark_requeue_handled.assert_called_once_with(7)


def test_notify_payloads_are_small_and_name_their_type() -> None:
    text = event_payload("decision", fakes.INCIDENT_ID, 2, decision="approved")
    assert len(text) < 8000
    assert json.loads(text) == {
        "type": "decision",
        "incident_id": fakes.INCIDENT_ID,
        "revision": 2,
        "decision": "approved",
    }
