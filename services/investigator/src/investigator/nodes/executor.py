"""Executor and finalize.

The executor only records: an `actions.requested` message with `simulated: true` and an audit
row. No executor in this project may ever act on a real firewall, host or network.
"""

from __future__ import annotations

import uuid
from typing import Any

from sentinel_common.contracts import validator

from investigator.deps import Deps
from investigator.report import build_report
from investigator.state import InvestigationState

SOURCE = "agent-service.executor"


def action_message(
    incident_id: str, proposal: dict[str, Any], decision: dict[str, Any]
) -> dict[str, Any]:
    message = {
        "event_id": str(uuid.uuid5(uuid.UUID(proposal["proposal_id"]), "actions.requested")),
        "ts": decision["decided_at"],
        "source": SOURCE,
        "schema_version": "1.0",
        "incident_id": incident_id,
        "action_type": proposal["action_type"],
        "target": proposal["target"],
        "rationale": proposal["rationale"] or "no rationale given",
        "proposed_by": "responder",
        "decision": decision["decision"],
        "decided_by": decision["decided_by"],
        "decided_at": decision["decided_at"],
        "simulated": True,
    }
    validator("actions.requested").validate(message)
    return message


def executor(state: InvestigationState, deps: Deps) -> dict[str, Any]:
    incident_id = state["incident"]["incident_id"]
    proposals = {p["proposal_id"]: p for p in state["gate_results"] if p["allowed"]}
    for decision in sorted(state["decisions"], key=lambda d: d["proposal_id"]):
        proposal = proposals.get(decision["proposal_id"])
        if proposal is None:
            continue  # a decision for a proposal the gate blocked changes nothing
        message = action_message(incident_id, proposal, decision)
        deps.publisher.publish(incident_id, message)
        deps.store.add_audit(
            {"proposal_id": proposal["proposal_id"], "revision": state["revision"], **message}
        )
        deps.store.set_proposal_status(proposal["proposal_id"], decision["decision"])
    return {}


def finalize(state: InvestigationState, deps: Deps) -> dict[str, Any]:
    deps.store.save_report(build_report(state))
    deps.store.save_steps(
        state["incident"]["incident_id"], state["revision"], state.get("steps", [])
    )
    return {}
