"""The scripted demo backend: labelled, free, deterministic and still behind the guards."""

from __future__ import annotations

from typing import Any

from investigator.graph import build_graph, pending_interrupts
from investigator.llm_scripted import DISCLAIMER, MODEL, ScriptedLLM
from langgraph.checkpoint.memory import InMemorySaver

from tests.investigator import fakes

THREAD = f"{fakes.INCIDENT_ID}:1"
CONFIG = {"configurable": {"thread_id": THREAD}}


def run(**changes: Any) -> tuple[Any, fakes.MemoryStore, list[str]]:
    used: list[str] = []
    llm = ScriptedLLM(on_usage=lambda result, *_: used.append(result.node))
    store = fakes.MemoryStore()
    graph = build_graph(fakes.make_deps(llm, store=store), InMemorySaver())
    llm.state_of = lambda thread: graph.get_state({"configurable": {"thread_id": thread}}).values
    graph.invoke(fakes.initial_state(fakes.incident(**changes)), CONFIG)
    return graph, store, used


def test_a_run_goes_straight_to_approval_without_asking_any_model() -> None:
    graph, store, used = run()
    assert [i.value["kind"] for i in pending_interrupts(graph, CONFIG)] == ["approval"]
    assert used == ["triage", "investigator", "analyst", "responder"]
    report = store.reports[fakes.INCIDENT_ID, 1]
    assert report["report_md"].startswith(DISCLAIMER)
    assert set(report["models"].values()) == {MODEL}
    assert report["estimated_cost_usd"] == 0 and report["estimated_tokens"] > 0
    assert report["unsupported_claims"] == []
    assert report["verdict"]["verdict"] == "malicious"


def test_the_proposals_still_go_through_the_gate() -> None:
    _, store, _ = run()
    assert sorted(p["action_type"] for p in store.proposals.values()) == ["block_ip", "open_ticket"]
    assert all(p["allowed"] for p in store.proposals.values())
    _, protected, _ = run(correlation_key={"type": "src_ip", "value": "192.168.10.3"})
    [block] = [p for p in protected.proposals.values() if p["action_type"] == "block_ip"]
    assert not block["allowed"] and "protected" in block["reason"]


def test_a_destination_key_gets_only_a_ticket() -> None:
    _, store, _ = run(correlation_key={"type": "dst_host", "value": "198.19.5.10"})
    assert [p["action_type"] for p in store.proposals.values()] == ["open_ticket"]


def test_a_degraded_report_says_it_was_scripted_too() -> None:
    llm = ScriptedLLM()
    store = fakes.MemoryStore()
    graph = build_graph(fakes.make_deps(llm, store=store), InMemorySaver())
    llm.state_of = lambda thread: graph.get_state({"configurable": {"thread_id": thread}}).values
    graph.invoke(fakes.initial_state(fakes.incident(), degraded=True), CONFIG)
    assert "not a model" in store.reports[fakes.INCIDENT_ID, 1]["report_md"]
