"""Check an investigation's Langfuse trace through the public API.

  make check-trace ARGS="--incident <id>"
  make check-trace ARGS="--incident <id> --confirmed yes"   # after looking at the trace URL

Needs the Langfuse keys in .env. Writes eval/agents/trace_result.json and re-renders the
scenario report.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import UTC, datetime
from typing import Any

from investigator.graph import NODES
from investigator.state import thread_id
from investigator.tracing import Tracer

from eval.agents import check_scenario, common

FIELDS = "core,basic,model,usage,metadata,trace_context"
NOT_YET = "not confirmed by the user yet"


def observations(client: Any, **filters: Any) -> list[Any]:
    found: list[Any] = []
    cursor = None
    while True:
        page = client.api.observations.get_many(fields=FIELDS, limit=1000, cursor=cursor, **filters)
        found.extend(page.data)
        cursor = page.meta.cursor
        if not cursor:
            return found


def has_ancestor(observation: Any, by_id: dict[str, Any], name: str) -> bool:
    parent = by_id.get(observation.parent_observation_id or "")
    while parent is not None:
        if parent.name == name:
            return True
        parent = by_id.get(parent.parent_observation_id or "")
    return False


def checks(
    seen: list[Any], session: list[Any], trace_id: str, incident_id: str, requests: list[Any]
) -> list[tuple[str, bool]]:
    by_id = {o.id: o for o in seen}
    nodes = [o for o in seen if o.name in NODES and o.type != "GENERATION"]
    generations = [o for o in seen if o.type == "GENERATION"]
    tags = {t for o in seen for t in (o.tags or [])}
    answered = [r for r in requests if r["status"] == "answered"]
    return [
        ("one trace for the incident", {o.trace_id for o in session} == {trace_id}),
        (
            "node spans are nested under a root span",
            bool(nodes) and all(o.parent_observation_id in by_id for o in nodes),
        ),
        (
            f"one generation for each of the {len(answered)} model calls",
            len(generations) == len(answered),
        ),
        (
            "each generation sits under the span of its node",
            bool(generations)
            and all(has_ancestor(g, by_id, g.name.split(":")[0]) for g in generations),
        ),
        (
            "tags name the incident and its severity",
            f"incident_id:{incident_id}" in tags and any(t.startswith("severity:") for t in tags),
        ),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--incident", required=True)
    parser.add_argument("--confirmed", default=NOT_YET, help="what the user said about the trace")
    args = parser.parse_args(argv)
    cfg = common.config()
    tracer = Tracer.from_env()
    if tracer.client is None:
        print("no Langfuse keys in .env: the trace check cannot run", file=sys.stderr)
        return 2
    with common.connect(cfg) as conn:
        row = check_scenario.find_incident(conn, args.incident)
        thread = thread_id(str(row["incident_id"]), row["revision"])
        requests = conn.execute(
            "SELECT status FROM investigator.llm_exchange WHERE thread_id = %s", (thread,)
        ).fetchall()
    trace_id = tracer.trace_id(thread) or ""
    for attempt in range(12):  # ingestion takes a moment
        seen = observations(tracer.client, trace_id=trace_id)
        session = observations(tracer.client, session_id=args.incident)
        results = checks(seen, session, trace_id, args.incident, requests)
        if all(ok for _, ok in results) or attempt == 11:
            break
        time.sleep(10)
    result = {
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "incident_id": args.incident,
        "trace_id": trace_id,
        "url": tracer.client.get_trace_url(trace_id=trace_id),
        "observations": len(seen),
        "checks": results,
        "confirmed": args.confirmed,
    }
    common.write_json(check_scenario.TRACE, result)
    if check_scenario.RESULT.exists():
        check_scenario.write_report()
    for name, ok in results:
        print(f"{common.verdict_word(ok)}: {name}")
    print(result["url"])
    return 0 if all(ok for _, ok in results) else 1


if __name__ == "__main__":
    sys.exit(main())
