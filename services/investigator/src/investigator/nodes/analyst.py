"""Analyst (strong model): the verdict, checked against the evidence it cites."""

from __future__ import annotations

from typing import Any

from investigator import render
from investigator.deps import Deps
from investigator.llm import LLMResult
from investigator.nodes.triage import state_ref
from investigator.schemas import Verdict
from investigator.state import InvestigationState


def allowed_techniques(state: InvestigationState) -> set[str]:
    allowed = set(state["incident"].get("techniques", []))
    for hit in state.get("knowledge_hits", []):
        allowed.update(hit["technique_ids"])
    return allowed


def unsupported(verdict: Verdict, state: InvestigationState) -> list[str]:
    """Claims the evidence in the state does not carry."""
    allowed = allowed_techniques(state)
    ids = render.evidence_ids(state)
    errors = [
        f"technique {t} is in no knowledge passage and not in the incident"
        for t in verdict.techniques
        if t not in allowed
    ]
    errors += [
        f"citation of an unknown evidence id: {c.evidence_id}"
        for c in verdict.citations
        if c.evidence_id not in ids
    ]
    return errors


def analyst_prompt(state: InvestigationState, deps: Deps) -> str:
    stack = render.stack_for(state, deps)
    return "\n\n".join(
        [
            render.incident_block(state, stack),
            f"Triage:\n{render.untrusted(stack, 'triage', state['triage'])}",
            render.evidence_blocks(state),
        ]
    )


def analyst(state: InvestigationState, deps: Deps) -> dict[str, Any]:
    stack = render.stack_for(state, deps)
    system = render.system_prompt(state, "analyst", stack)
    user = analyst_prompt(state, deps)
    calls: list[LLMResult[Verdict]] = []

    def ask(prompt: str) -> Verdict:
        result = deps.llm.structured(
            role="strong",
            node="analyst",
            system=system,
            user=prompt,
            schema=Verdict,
            state_ref=state_ref(state),
        )
        calls.append(result)
        return result.value

    verdict = ask(user)
    errors = unsupported(verdict, state)
    if errors:
        verdict = ask(
            f"{user}\n\nYour previous answer had these problems. Answer again without them.\n"
            + "\n".join(f"- {e}" for e in errors)
        )
        errors = unsupported(verdict, state)
    return {
        "verdict": verdict.model_dump(),
        "unsupported_claims": errors,
        "llm_calls": [c.call_record() for c in calls],
    }
