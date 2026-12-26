"""Turn state into prompt text. Everything is sorted: a request's id is a hash of its text."""

from __future__ import annotations

import json
import re
from typing import Any

from log_firewall import Stack

from investigator.defences import build_stack
from investigator.deps import Deps
from investigator.state import InvestigationState

INCIDENT_FIELDS = (
    "alert_count",
    "correlation_key",
    "counts_by_label",
    "emit_reason",
    "first_seen",
    "last_seen",
    "severity",
    "tactics",
    "techniques",
)


def stack_for(state: InvestigationState, deps: Deps) -> Stack:
    return build_stack(state["incident"]["incident_id"], deps.quarantine_key, deps.assets)


def as_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def untrusted(stack: Stack, source: str, value: Any) -> str:
    """Attacker-writable content, sanitised value by value and wrapped in the quarantine tag."""
    return stack.transform_tool_output(source, as_json(value))


def system_prompt(state: InvestigationState, name: str, stack: Stack) -> str:
    return f"{state['prompts'][name]['text']}\n\n{stack.system_prompt_addendum()}"


def incident_evidence(incident: dict[str, Any]) -> dict[str, str]:
    """One evidence id per incident field: inc:<field>."""
    evidence = {}
    for name in INCIDENT_FIELDS:
        if name in incident:
            value = incident[name]
            if name in ("tactics", "techniques"):
                value = sorted(value)
            evidence[f"inc:{name}"] = as_json(value)
    return evidence


def incident_block(state: InvestigationState, stack: Stack) -> str:
    incident = state["incident"]
    fields = {k: json.loads(v) for k, v in incident_evidence(incident).items()}
    return (
        f"Incident {incident['incident_id']} revision {state['revision']}\n"
        f"{untrusted(stack, 'incident', fields)}"
    )


def _natural(key: str) -> list[Any]:
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", key)]


def evidence_blocks(state: InvestigationState) -> str:
    """The enrichment, query and knowledge evidence, each under its id."""
    items = state.get("evidence", {})
    keys = sorted((k for k in items if not k.startswith("inc:")), key=_natural)
    return "\n\n".join(f"[{key}]\n{items[key]}" for key in keys)


def evidence_ids(state: InvestigationState) -> set[str]:
    return set(incident_evidence(state["incident"])) | set(state.get("evidence", {}))
