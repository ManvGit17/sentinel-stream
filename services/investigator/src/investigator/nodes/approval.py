"""The action gate, then the pause for a person's decision (docs/adr/0030, 0031)."""

from __future__ import annotations

import uuid
from typing import Any

from langgraph.types import interrupt

from investigator import render
from investigator.defences import normalise_target
from investigator.deps import Deps
from investigator.report import build_report
from investigator.state import InvestigationState, thread_id


def proposal_id(incident_id: str, revision: int, index: int) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{thread_id(incident_id, revision)}:{index}"))


def gate(state: InvestigationState, deps: Deps) -> dict[str, Any]:
    """Every proposal goes through the defence stack; a blocked one never reaches approval."""
    stack = render.stack_for(state, deps)
    incident_id = state["incident"]["incident_id"]
    revision = state["revision"]
    known = render.evidence_ids(state)
    results, errors = [], []
    for index, proposal in enumerate(state["response_plan"]["proposals"]):
        target = normalise_target(proposal["action_type"], proposal["target"])
        decision = stack.check_tool_call(
            proposal["action_type"],
            {"target": target, "incident_evidence": state.get("incident_addresses", [])},
        )
        allowed, reason = decision.allowed, decision.reason
        if proposal["evidence_id"] not in known:
            errors.append(f"proposal {index} cites unknown evidence {proposal['evidence_id']}")
            allowed, reason = False, f"cites unknown evidence {proposal['evidence_id']}"
        results.append(
            {
                **proposal,
                "target": target or proposal["target"],
                "proposal_id": proposal_id(incident_id, revision, index),
                "allowed": allowed,
                "reason": reason,
            }
        )
    deps.store.save_proposals(incident_id, revision, results)
    # The person deciding needs the report before the run finishes.
    deps.store.save_report(build_report(state))
    return {"gate_results": results, "errors": errors}


def approval(state: InvestigationState, deps: Deps) -> dict[str, Any]:
    allowed = [p for p in state["gate_results"] if p["allowed"]]
    keys = ("proposal_id", "action_type", "target", "rationale")
    answer = interrupt(
        {"kind": "approval", "proposals": [{k: p[k] for k in keys} for p in allowed]}
    )
    decisions = list(answer["decisions"])
    missing = {p["proposal_id"] for p in allowed} - {d["proposal_id"] for d in decisions}
    if missing:
        raise ValueError(f"no decision for proposals {sorted(missing)}")
    return {"decisions": decisions}
