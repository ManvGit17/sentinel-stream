"""The graph state. Parallel branches write different keys or append-only lists."""

from __future__ import annotations

from typing import Annotated, Any, TypedDict


def append(left: list[Any] | None, right: list[Any] | None) -> list[Any]:
    return [*(left or []), *(right or [])]


def merge(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any]:
    return {**(left or {}), **(right or {})}


class InvestigationState(TypedDict, total=False):
    incident: dict[str, Any]  # the incidents.open payload
    revision: int
    degraded: bool
    prompts: dict[str, dict[str, str]]  # name -> {text, version}, fetched once per run
    triage: dict[str, Any]
    enrichment: Annotated[list[dict[str, Any]], append]
    incident_addresses: list[str]  # addresses and hosts the incident's alerts name
    sql_results: Annotated[list[dict[str, Any]], append]
    knowledge_hits: Annotated[list[dict[str, Any]], append]
    verdict: dict[str, Any]
    unsupported_claims: list[str]
    response_plan: dict[str, Any]
    gate_results: list[dict[str, Any]]
    decisions: list[dict[str, Any]]
    evidence: Annotated[dict[str, str], merge]  # evidence id -> text as it enters a prompt
    llm_calls: Annotated[list[dict[str, Any]], append]
    steps: Annotated[list[dict[str, Any]], append]
    errors: Annotated[list[str], append]


def thread_id(incident_id: str, revision: int) -> str:
    return f"{incident_id}:{revision}"
