"""Triage (cheap model): what is this, and is it worth investigating?"""

from __future__ import annotations

from typing import Any

from investigator import render
from investigator.deps import Deps
from investigator.llm import StateRef
from investigator.schemas import TriageResult
from investigator.state import InvestigationState, thread_id


def state_ref(state: InvestigationState) -> StateRef:
    incident_id = state["incident"]["incident_id"]
    return StateRef(incident_id, thread_id(incident_id, state["revision"]))


def triage(state: InvestigationState, deps: Deps) -> dict[str, Any]:
    stack = render.stack_for(state, deps)
    result = deps.llm.structured(
        role="cheap",
        node="triage",
        system=render.system_prompt(state, "triage", stack),
        user=render.incident_block(state, stack),
        schema=TriageResult,
        state_ref=state_ref(state),
    )
    return {
        "triage": result.value.model_dump(),
        "evidence": render.incident_evidence(state["incident"]),
        "llm_calls": [result.call_record()],
    }
