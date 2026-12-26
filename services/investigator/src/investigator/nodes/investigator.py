"""Investigator (cheap model): writes SQL, the guard checks it, the read-only user runs it."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from log_firewall import Stack

from investigator import render, sqlguard
from investigator.clickhouse import MAX_ROWS_SHOWN, QueryError
from investigator.deps import Deps
from investigator.llm import LLMResult
from investigator.nodes.triage import state_ref
from investigator.schemas import SqlPlan, SqlQuery
from investigator.state import InvestigationState


def schema_text(columns: dict[str, set[str]]) -> str:
    return "\n".join(f"- sentinel.{t}: {', '.join(sorted(columns[t]))}" for t in sorted(columns))


def run_query(query: SqlQuery, deps: Deps) -> dict[str, Any]:
    record: dict[str, Any] = {"purpose": query.purpose, "sql": query.sql, "ok": False}
    guard = sqlguard.check(query.sql, deps.columns)
    if not guard.ok:
        return record | {"reason": "rejected by the guard: " + "; ".join(guard.reasons)}
    try:
        columns, rows = deps.analytics.query(guard.sql_to_run)
    except QueryError as error:
        return record | {"sql": guard.sql_to_run, "reason": f"ClickHouse: {error}"}
    return record | {
        "sql": guard.sql_to_run,
        "ok": True,
        "columns": columns,
        "rows": rows[:MAX_ROWS_SHOWN],
        "row_count": len(rows),
    }


def plan_and_run(
    ask: Callable[[str], SqlPlan], user: str, stack: Stack, deps: Deps
) -> list[dict[str, Any]]:
    """Ask for queries and run them; queries that failed are asked for once more."""
    records = [run_query(q, deps) for q in ask(user).queries]
    if rejected := [{"sql": r["sql"], "reason": r["reason"]} for r in records if not r["ok"]]:
        retry = (
            f"{user}\n\nThese queries failed. Write corrected queries to replace them.\n"
            f"{render.untrusted(stack, 'sql_errors', rejected)}"
        )
        records += [run_query(q, deps) for q in ask(retry).queries]
    return records


def numbered(
    records: list[dict[str, Any]], stack: Stack
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """The query records under their ids, and the evidence text of the ones that ran."""
    results, evidence = [], {}
    for number, record in enumerate(records, 1):
        results.append({"id": f"sql:{number}", **record})
        if record["ok"]:
            body = {k: record[k] for k in ("purpose", "sql", "columns", "rows", "row_count")}
            evidence[f"sql:{number}"] = (
                f"query result\n{render.untrusted(stack, 'sql_result', body)}"
            )
    return results, evidence


def investigator(state: InvestigationState, deps: Deps) -> dict[str, Any]:
    stack = render.stack_for(state, deps)
    system = render.system_prompt(state, "investigator", stack)
    user = "\n\n".join(
        [
            render.incident_block(state, stack),
            f"Triage:\n{render.untrusted(stack, 'triage', state['triage'])}",
            f"Tables and columns:\n{schema_text(deps.columns)}",
        ]
    )
    calls: list[LLMResult[SqlPlan]] = []

    def ask(prompt: str) -> SqlPlan:
        result = deps.llm.structured(
            role="cheap",
            node="investigator",
            system=system,
            user=prompt,
            schema=SqlPlan,
            state_ref=state_ref(state),
        )
        calls.append(result)
        return result.value

    results, evidence = numbered(plan_and_run(ask, user, stack, deps), stack)
    return {
        "sql_results": results,
        "evidence": evidence,
        "llm_calls": [c.call_record() for c in calls],
    }
