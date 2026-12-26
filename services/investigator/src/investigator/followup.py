"""A follow-up question about a reported incident (docs/adr/0036).

START -> retrieve -> sql_plan -> answer -> finalize

A small graph of its own, thread `followup:<id>`, with the investigation's model exchange, SQL
guard, read-only user and injection defences. It proposes no actions.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Protocol, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from investigator import render
from investigator.deps import Deps
from investigator.llm import LLMResult, StateRef
from investigator.nodes.investigator import numbered, plan_and_run, schema_text
from investigator.nodes.knowledge import MAX_TEXT_CHARS, PER_TECHNIQUE
from investigator.schemas import FollowupAnswer, SqlPlan
from investigator.state import append, merge

QUESTION_HITS = 5
THREAD_PREFIX = "followup:"


class FollowupStore(Protocol):
    def finish_followup(
        self, followup_id: str, answer_md: str, citations: list[dict[str, str]]
    ) -> None: ...


class FollowupState(TypedDict, total=False):
    followup_id: str
    question: str
    incident: dict[str, Any]
    revision: int
    prompts: dict[str, dict[str, str]]
    knowledge_hits: list[dict[str, Any]]
    sql_results: list[dict[str, Any]]
    evidence: Annotated[dict[str, str], merge]
    answer: dict[str, Any]
    llm_calls: Annotated[list[dict[str, Any]], append]


def thread_of(followup_id: str) -> str:
    return f"{THREAD_PREFIX}{followup_id}"


def _ref(state: FollowupState) -> StateRef:
    return StateRef(state["incident"]["incident_id"], thread_of(state["followup_id"]))


def _context(state: FollowupState, deps: Deps) -> tuple[Any, str]:
    stack = render.stack_for(state, deps)  # type: ignore[arg-type]
    block = render.incident_block(state, stack)  # type: ignore[arg-type]
    return stack, block


def _question(state: FollowupState) -> str:
    """The analyst's words: part of the user message, never of the system prompt."""
    return f"The analyst's question:\n{state['question']}"


def retrieve(state: FollowupState, deps: Deps) -> dict[str, Any]:
    searches: list[tuple[int, str | None]] = [(QUESTION_HITS, None)]
    searches += [(PER_TECHNIQUE, t) for t in sorted(state["incident"].get("techniques", []))]
    found: dict[str, dict[str, Any]] = {}
    for k, technique in searches:
        for hit in deps.knowledge.search(state["question"], k=k, technique_id=technique):
            found.setdefault(
                hit.doc_id,
                {
                    "doc_id": hit.doc_id,
                    "title": hit.title,
                    "url": hit.url,
                    "technique_ids": sorted(hit.technique_ids),
                    "text": hit.text[:MAX_TEXT_CHARS],
                },
            )
    evidence = render.incident_evidence(state["incident"])
    evidence |= {
        f"kb:{doc_id}": f"{hit['title']} ({hit['url']})\n{hit['text']}"
        for doc_id, hit in found.items()
    }
    return {"knowledge_hits": list(found.values()), "evidence": evidence}


def sql_plan(state: FollowupState, deps: Deps) -> dict[str, Any]:
    stack, block = _context(state, deps)
    system = render.system_prompt(state, "followup_sql", stack)  # type: ignore[arg-type]
    user = "\n\n".join(
        [block, f"Tables and columns:\n{schema_text(deps.columns)}", _question(state)]
    )
    calls: list[LLMResult[SqlPlan]] = []

    def ask(prompt: str) -> SqlPlan:
        result = deps.llm.structured(
            role="cheap",
            node="followup_sql",
            system=system,
            user=prompt,
            schema=SqlPlan,
            state_ref=_ref(state),
        )
        calls.append(result)
        return result.value

    results, evidence = numbered(plan_and_run(ask, user, stack, deps), stack)
    return {
        "sql_results": results,
        "evidence": evidence,
        "llm_calls": [c.call_record() for c in calls],
    }


def unknown_citations(answer: FollowupAnswer, state: FollowupState) -> list[str]:
    ids = set(state.get("evidence", {}))
    return [c.evidence_id for c in answer.citations if c.evidence_id not in ids]


def answer(state: FollowupState, deps: Deps) -> dict[str, Any]:
    stack, block = _context(state, deps)
    system = render.system_prompt(state, "followup_answer", stack)  # type: ignore[arg-type]
    evidence = render.evidence_blocks(state)  # type: ignore[arg-type]
    user = "\n\n".join([block, evidence, _question(state)])
    calls: list[LLMResult[FollowupAnswer]] = []

    def ask(prompt: str) -> FollowupAnswer:
        result = deps.llm.structured(
            role="cheap",
            node="followup_answer",
            system=system,
            user=prompt,
            schema=FollowupAnswer,
            state_ref=_ref(state),
        )
        calls.append(result)
        return result.value

    reply = ask(user)
    if unknown := unknown_citations(reply, state):
        reply = ask(
            f"{user}\n\nYour previous answer cited evidence ids that do not exist: "
            f"{', '.join(unknown)}. Answer again and cite only ids shown above."
        )
    value = reply.model_dump()
    if unknown := unknown_citations(reply, state):
        value["citations"] = [c for c in value["citations"] if c["evidence_id"] not in unknown]
        value["answer_md"] += f"\n\n_Cited evidence that does not exist: {', '.join(unknown)}._"
    return {"answer": value, "llm_calls": [c.call_record() for c in calls]}


def build_followup_graph(
    deps: Deps, store: FollowupStore, checkpointer: BaseCheckpointSaver[Any]
) -> Any:
    def finalize(state: FollowupState) -> dict[str, Any]:
        reply = state["answer"]
        store.finish_followup(state["followup_id"], reply["answer_md"], reply["citations"])
        return {}

    def bound(
        node: Callable[[FollowupState, Deps], dict[str, Any]],
    ) -> Callable[[FollowupState], dict[str, Any]]:
        return lambda state: node(state, deps)

    builder = StateGraph(FollowupState)
    builder.add_node("retrieve", bound(retrieve))  # type: ignore[call-overload]
    builder.add_node("sql_plan", bound(sql_plan))  # type: ignore[call-overload]
    builder.add_node("answer_question", bound(answer))  # type: ignore[call-overload]
    builder.add_node("finalize", finalize)
    builder.add_edge(START, "retrieve")
    builder.add_edge("retrieve", "sql_plan")
    builder.add_edge("sql_plan", "answer_question")
    builder.add_edge("answer_question", "finalize")
    builder.add_edge("finalize", END)
    return builder.compile(checkpointer=checkpointer)
