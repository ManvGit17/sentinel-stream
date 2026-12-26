"""The whole graph with an in-memory checkpointer and exchange."""

from __future__ import annotations

from typing import Any

from investigator.graph import build_graph, pending_interrupts
from investigator.llm import MemoryExchange, submit_answer
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sentinel_common.contracts import validator

from tests.investigator import fakes

THREAD = f"{fakes.INCIDENT_ID}:1"


def build(**kwargs: Any) -> tuple[Any, MemoryExchange, fakes.MemoryStore, Any, list[str]]:
    exchange = MemoryExchange()
    charged: list[str] = []
    llm = fakes.exchange_llm(exchange, on_usage=lambda r, *_: charged.append(r.node))
    store = fakes.MemoryStore()
    deps = fakes.make_deps(llm, store=store, **kwargs)
    return build_graph(deps, InMemorySaver()), exchange, store, deps, charged


def values(graph: Any) -> dict[str, Any]:
    return dict(graph.get_state({"configurable": {"thread_id": THREAD}}).values)


def test_the_full_path_pauses_for_models_and_approval_then_records_the_action() -> None:
    graph, exchange, store, deps, charged = build()
    nodes, waiting = fakes.drive(graph, exchange, fakes.initial_state(fakes.incident()), THREAD)

    assert nodes == ["triage", "investigator", "analyst", "responder"]
    assert charged == nodes  # each call is charged once, however often its node runs again
    assert [w["kind"] for w in waiting] == ["approval"]
    [proposal] = waiting[0]["proposals"]
    assert proposal["target"] == fakes.SOURCE  # x/32 is the address x
    assert not deps.publisher.messages
    report = store.reports[fakes.INCIDENT_ID, 1]  # readable before the decision

    fakes.decide(graph, THREAD)
    [message] = deps.publisher.messages
    validator("actions.requested").validate(message)
    assert message["simulated"] is True and message["decision"] == "approved"
    assert list(store.audit) == [proposal["proposal_id"]]
    assert store.proposals[proposal["proposal_id"]]["status"] == "approved"
    report = store.reports[fakes.INCIDENT_ID, 1]
    assert report["techniques"] == ["T1046"] and report["unsupported_claims"] == []
    assert report["estimated_cost_usd"] > 0
    assert [s["node"] for s in store.steps[fakes.INCIDENT_ID, 1]][-1] == "executor"
    assert values(graph)["decisions"]


def test_a_degraded_run_is_triage_only() -> None:
    graph, exchange, store, deps, _ = build()
    state = fakes.initial_state(fakes.incident(), degraded=True)
    nodes, waiting = fakes.drive(graph, exchange, state, THREAD)
    assert nodes == ["triage"] and waiting == []
    report = store.reports[fakes.INCIDENT_ID, 1]
    assert report["degraded"] and report["verdict"] is None
    assert not deps.analytics.queries


def test_an_unsupported_claim_is_asked_again_and_then_marked() -> None:
    graph, exchange, store, _, _ = build()
    bad = fakes.ANSWERS["analyst"] | {"techniques": ["T9999"]}
    asked: list[int] = []

    def answers(node: str, count: int) -> Any:
        if node != "analyst":
            return fakes.ANSWERS[node]
        asked.append(count)
        return bad

    fakes.drive(graph, exchange, fakes.initial_state(fakes.incident()), THREAD, answers)
    assert asked == [1, 2]
    [claim] = store.reports[fakes.INCIDENT_ID, 1]["unsupported_claims"]
    assert "T9999" in claim


def test_a_rejected_answer_is_asked_once_more_then_the_run_fails() -> None:
    graph, exchange, _, _, _ = build()
    config = {"configurable": {"thread_id": THREAD}}
    graph.invoke(fakes.initial_state(fakes.incident()), config)
    [record] = exchange.open_records()
    for attempt in (1, 2):
        ok, reasons = submit_answer(exchange, fakes.message(record.request_id, {}))
        assert not ok and "schema mismatch" in reasons[0]
        assert bool(exchange.open_records()) == (attempt == 1)
    try:
        graph.invoke(
            Command(resume={i.id: True for i in pending_interrupts(graph, config)}),
            config,
        )
    except Exception as error:
        assert "rejected" in str(error)
    else:
        raise AssertionError("the run should fail")


def test_request_ids_do_not_change_when_a_node_is_built_again() -> None:
    first, second = MemoryExchange(), MemoryExchange()
    for exchange in (first, second):
        llm = fakes.exchange_llm(exchange)
        graph = build_graph(fakes.make_deps(llm), InMemorySaver())
        fakes.drive(graph, exchange, fakes.initial_state(fakes.incident()), THREAD)
    assert list(first.records) == list(second.records)
    assert len(first.records) == 4


def test_a_blocked_proposal_never_reaches_approval() -> None:
    graph, exchange, store, deps, _ = build()
    proposal = fakes.ANSWERS["responder"]["proposals"][0] | {"target": "192.168.10.3"}

    def answers(node: str, count: int) -> Any:
        return {"proposals": [proposal]} if node == "responder" else fakes.ANSWERS[node]

    _, waiting = fakes.drive(
        graph, exchange, fakes.initial_state(fakes.incident()), THREAD, answers
    )
    assert waiting == []
    [stored] = store.proposals.values()
    assert not stored["allowed"] and "protected" in stored["reason"]
    assert not deps.publisher.messages and not store.audit


def test_a_proposal_that_cites_unknown_evidence_is_blocked_and_the_run_finishes() -> None:
    graph, exchange, store, deps, _ = build()
    # An allowed target, so only the evidence can block it.
    proposal = fakes.ANSWERS["responder"]["proposals"][0] | {"evidence_id": "kb:T9999"}

    def answers(node: str, count: int) -> Any:
        return {"proposals": [proposal]} if node == "responder" else fakes.ANSWERS[node]

    _, waiting = fakes.drive(
        graph, exchange, fakes.initial_state(fakes.incident()), THREAD, answers
    )
    assert waiting == []  # nothing is offered for approval
    [stored] = store.proposals.values()
    assert not stored["allowed"] and stored["reason"] == "cites unknown evidence kb:T9999"
    assert any("unknown evidence kb:T9999" in error for error in values(graph)["errors"])
    assert not deps.publisher.messages and not store.audit
    assert not graph.get_state({"configurable": {"thread_id": THREAD}}).next
