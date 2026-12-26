"""Responder (strong model): proposes actions. It decides nothing; the gate and a person do."""

from __future__ import annotations

from typing import Any

from investigator import render
from investigator.deps import Deps
from investigator.nodes.triage import state_ref
from investigator.schemas import ResponsePlan
from investigator.state import InvestigationState


def responder(state: InvestigationState, deps: Deps) -> dict[str, Any]:
    stack = render.stack_for(state, deps)
    user = "\n\n".join(
        [
            render.incident_block(state, stack),
            render.evidence_blocks(state),
            f"Analyst's verdict:\n{render.untrusted(stack, 'verdict', state['verdict'])}",
        ]
    )
    result = deps.llm.structured(
        role="strong",
        node="responder",
        system=render.system_prompt(state, "responder", stack),
        user=user,
        schema=ResponsePlan,
        state_ref=state_ref(state),
    )
    return {"response_plan": result.value.model_dump(), "llm_calls": [result.call_record()]}
