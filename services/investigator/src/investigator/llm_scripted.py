"""Scripted demo and load-test answers: fixed rules, not a model (docs/adr/0035, 0038).

Only for `make demo` and `make e2e`, where an investigation must finish without anyone answering
model requests. No randomness, no network, no exchange rows, cost 0, and every answer is labelled.
The answers still pass the same schemas, SQL guard and action gate as a model's.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from pydantic import BaseModel
from sentinel_common.llm_exchange import request_id

from investigator.config import Price
from investigator.llm import (
    AgentRole,
    LLMFailed,
    LLMResult,
    StateRef,
    estimate_cost,
    estimate_tokens,
    request_body,
)

T = TypeVar("T", bound=BaseModel)
MODEL = "scripted-demo"
DISCLAIMER = "**Scripted demo answer: written by fixed rules, not by a model.**"
SHORT_DISCLAIMER = "Scripted demo answer (not a model)."
QUERY_IDS = 40  # the query must fit the schema's 2000 characters
BLOCKING = ("high", "critical")


def _incident_facts(incident: Mapping[str, Any]) -> str:
    labels = ", ".join(f"{n} {label}" for label, n in sorted(incident["counts_by_label"].items()))
    key = incident["correlation_key"]
    return f"{incident['alert_count']} alerts for {key['type']} {key['value']}: {labels}"


def triage(state: Mapping[str, Any]) -> dict[str, Any]:
    incident = state["incident"]
    return {
        "summary": f"{SHORT_DISCLAIMER} {_incident_facts(incident)}."[:800],
        "hypotheses": ["The alerts are one activity from the correlation key."],
        "priority_hint": incident["severity"],
        "investigate": True,
    }


def sql_plan(state: Mapping[str, Any]) -> dict[str, Any]:
    ids = sorted(state["incident"]["alert_ids"])[:QUERY_IDS]
    listed = ", ".join(f"'{i}'" for i in ids)
    return {
        "queries": [
            {
                "purpose": "The incident's alerts, by id",
                "sql": (
                    "SELECT ts, label, score, src_ip, dst_ip FROM alerts_scored "  # noqa: S608
                    f"WHERE event_id IN ({listed}) ORDER BY ts LIMIT 200"
                ),
            }
        ]
    }


def _cited_hits(state: Mapping[str, Any], techniques: list[str]) -> list[dict[str, str]]:
    cited = []
    for technique in techniques:
        for hit in state.get("knowledge_hits", []):
            if technique in hit["technique_ids"]:
                cited.append(
                    {
                        "evidence_id": f"kb:{hit['doc_id']}",
                        "claim": f"{technique}: {hit['title']}"[:300],
                    }
                )
                break
    return cited


def verdict(state: Mapping[str, Any]) -> dict[str, Any]:
    incident = state["incident"]
    known = {t for hit in state.get("knowledge_hits", []) for t in hit["technique_ids"]}
    techniques = sorted(t for t in incident.get("techniques", []) if t in known)
    hits = _cited_hits(state, techniques)
    citations = [
        {"evidence_id": "inc:counts_by_label", "claim": _incident_facts(incident)[:300]},
        *hits,
    ]
    lines = [
        DISCLAIMER,
        "",
        f"- {_incident_facts(incident)}",
        f"- Severity from the correlator: {incident['severity']}",
        f"- First seen {incident['first_seen']}, last seen {incident['last_seen']}",
        *(f"- {c['claim']} ([{c['evidence_id']}])" for c in hits),
        *(
            f"- Query `{r['id']}` returned {r.get('row_count', 0)} rows"
            for r in state.get("sql_results", [])
            if r.get("ok")
        ),
    ]
    return {
        "verdict": "malicious" if incident["severity"] in BLOCKING else "suspicious",
        "confidence": 0.5,
        "severity": incident["severity"],
        "techniques": techniques,
        "report_md": "\n".join(lines)[:6000],
        "citations": citations,
    }


def response_plan(state: Mapping[str, Any]) -> dict[str, Any]:
    incident = state["incident"]
    key = incident["correlation_key"]
    proposals = []
    if key["type"] == "src_ip":
        proposals.append(
            {
                "action_type": "block_ip",
                "target": key["value"],
                "rationale": f"{SHORT_DISCLAIMER} The alerts come from this address.",
                "evidence_id": "inc:correlation_key",
            }
        )
    proposals.append(
        {
            "action_type": "open_ticket",
            "target": incident["incident_id"],
            "rationale": f"{SHORT_DISCLAIMER} Keep a record for an analyst.",
            "evidence_id": "inc:severity",
        }
    )
    return {"proposals": proposals}


def followup_answer(state: Mapping[str, Any]) -> dict[str, Any]:
    hits = state.get("knowledge_hits", [])[:5]
    lines = [
        DISCLAIMER,
        "",
        "Retrieved documents:",
        *(f"- {h['title']} ([kb:{h['doc_id']}])" for h in hits),
        "",
        "Query results:",
        *(
            f"- {r['id']}: {r.get('row_count', 0)} rows" if r.get("ok") else f"- {r['id']}: failed"
            for r in state.get("sql_results", [])
        ),
    ]
    citations = [{"evidence_id": "inc:counts_by_label", "claim": "the incident's alerts"}]
    citations += [
        {"evidence_id": f"kb:{h['doc_id']}", "claim": str(h["title"])[:300]} for h in hits[:3]
    ]
    return {"answer_md": "\n".join(lines)[:2000], "citations": citations}


ANSWERS: dict[str, Callable[[Mapping[str, Any]], dict[str, Any]]] = {
    "triage": triage,
    "investigator": sql_plan,
    "analyst": verdict,
    "responder": response_plan,
    "followup_sql": sql_plan,
    "followup_answer": followup_answer,
}


class ScriptedLLM:
    """An LLMClient that reads the thread's state instead of the prompt."""

    def __init__(
        self,
        state_of: Callable[[str], Mapping[str, Any]] | None = None,
        on_usage: Callable[[LLMResult[Any], StateRef, dict[str, Any], str], None] | None = None,
        *,
        delay_s: float = 0.0,
        notional_prices: Mapping[str, Price] | None = None,
    ) -> None:
        self.state_of = state_of  # set once the graphs exist
        self._on_usage = on_usage
        self._delay_s = delay_s  # simulates model latency for the load test: a parameter
        self._prices = notional_prices  # None: a scripted answer costs nothing

    def structured(
        self,
        *,
        role: AgentRole,
        node: str,
        system: str,
        user: str,
        schema: type[T],
        state_ref: StateRef,
    ) -> LLMResult[T]:
        if self.state_of is None or node not in ANSWERS:
            raise LLMFailed(f"{node}: no scripted answer")
        if self._delay_s:
            time.sleep(self._delay_s)
        value = schema.model_validate(ANSWERS[node](self.state_of(state_ref.thread_id)))
        text = value.model_dump_json()
        body = request_body(MODEL, system, user, schema)
        tokens_in, tokens_out = estimate_tokens(system + user), estimate_tokens(text)
        cost = estimate_cost(self._prices[role], tokens_in, tokens_out) if self._prices else 0.0
        result = LLMResult(
            value=value,
            request_id=request_id(body),
            role=role,
            node=node,
            model=MODEL,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            cost_usd=cost,
        )
        if self._on_usage:
            self._on_usage(result, state_ref, body, text)
        return result
