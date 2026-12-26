"""The investigation graph (docs/adr/0026).

START -> triage -> (degraded) ------------------------------------------> finalize
                -> [enricher, investigator, knowledge] -> analyst -> responder -> gate
                   gate -> approval (interrupt) -> executor -> finalize
                   gate -> finalize                  (nothing to approve)
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from investigator.deps import Deps
from investigator.llm import now_iso
from investigator.nodes.analyst import analyst
from investigator.nodes.approval import approval, gate
from investigator.nodes.enricher import enricher
from investigator.nodes.executor import executor, finalize
from investigator.nodes.investigator import investigator
from investigator.nodes.knowledge import knowledge
from investigator.nodes.responder import responder
from investigator.nodes.triage import triage
from investigator.state import InvestigationState

Node = Callable[[InvestigationState, Deps], dict[str, Any]]
BRANCHES = ["enricher", "investigator", "knowledge"]
NODES: dict[str, Node] = {
    "triage": triage,
    "enricher": enricher,
    "investigator": investigator,
    "knowledge": knowledge,
    "analyst": analyst,
    "responder": responder,
    "gate": gate,
    "approval": approval,
    "executor": executor,
    "finalize": finalize,
}


def _recorded(name: str, node: Node, deps: Deps) -> Callable[[InvestigationState], dict[str, Any]]:
    """Run a node and add its step record. A paused node records only the run that completes."""

    def run(state: InvestigationState) -> dict[str, Any]:
        started = now_iso()
        update = node(state, deps)
        if name != "finalize":
            update["steps"] = [
                {
                    "node": name,
                    "started_at": started,
                    "ended_at": now_iso(),
                    "llm_request_ids": [c["request_id"] for c in update.get("llm_calls", [])],
                    "note": "; ".join(update.get("errors", [])),
                }
            ]
        return update

    return run


def route_after_triage(state: InvestigationState) -> list[str]:
    return ["finalize"] if state.get("degraded") else BRANCHES


def route_after_gate(state: InvestigationState) -> str:
    return "approval" if any(p["allowed"] for p in state["gate_results"]) else "finalize"


def build_graph(deps: Deps, checkpointer: BaseCheckpointSaver[Any]) -> Any:
    builder = StateGraph(InvestigationState)
    for name, node in NODES.items():
        builder.add_node(name, _recorded(name, node, deps))  # type: ignore[call-overload]
    builder.add_edge(START, "triage")
    builder.add_conditional_edges("triage", route_after_triage, [*BRANCHES, "finalize"])
    builder.add_edge(BRANCHES, "analyst")
    builder.add_edge("analyst", "responder")
    builder.add_edge("responder", "gate")
    builder.add_conditional_edges("gate", route_after_gate, ["approval", "finalize"])
    builder.add_edge("approval", "executor")
    builder.add_edge("executor", "finalize")
    builder.add_edge("finalize", END)
    return builder.compile(checkpointer=checkpointer)


def pending_interrupts(graph: Any, config: dict[str, Any]) -> list[Any]:
    """The interrupts a thread is waiting on."""
    snapshot = graph.get_state(config)
    return [i for task in snapshot.tasks for i in task.interrupts]
