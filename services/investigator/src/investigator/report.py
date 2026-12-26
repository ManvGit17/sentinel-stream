"""The report row, built from the state."""

from __future__ import annotations

from typing import Any

from investigator.state import InvestigationState


def build_report(state: InvestigationState, *, trace_id: str | None = None) -> dict[str, Any]:
    incident = state["incident"]
    verdict = state.get("verdict")
    calls = state.get("llm_calls", [])
    if verdict:
        report_md = verdict["report_md"]
    else:
        summary = state.get("triage", {}).get("summary", "")
        report_md = f"Degraded run: triage only (the hourly budget was spent).\n\n{summary}"
    return {
        "incident_id": incident["incident_id"],
        "revision": state["revision"],
        "verdict": verdict,
        "report_md": report_md,
        "techniques": verdict["techniques"] if verdict else [],
        "citations": verdict["citations"] if verdict else [],
        "unsupported_claims": state.get("unsupported_claims", []),
        "models": {c["role"]: c["model"] for c in calls},
        "estimated_tokens": sum(c["input_tokens"] + c["output_tokens"] for c in calls),
        "estimated_cost_usd": round(sum(c["cost_usd"] for c in calls), 6),
        "degraded": state.get("degraded", False),
        "cached_from": None,
        "langfuse_trace_id": trace_id,
        "prompt_versions": {n: p["version"] for n, p in state.get("prompts", {}).items()},
    }
