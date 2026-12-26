"""Check one scenario investigation and write eval/agents/scenario_report.md.

  make scenario ARGS="--only s1"          # then rounds and decisions (docs/architecture.md)
  make check-agent-scenario               # the incident of the last scenario run
  make check-agent-scenario ARGS="--incident <id> --restarted-at <UTC time>"

Reads the report, proposals, decisions, audit rows and model requests from Postgres, the graph
state from the checkpoint, and actions.requested from Kafka. The alerts behind the incident are
synthetic (the scenario script), so this tests the agent layer, not detection.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from confluent_kafka import OFFSET_BEGINNING, Consumer, TopicPartition
from investigator.state import thread_id
from langgraph.checkpoint.postgres import PostgresSaver
from sentinel_common.contracts import validator
from sentinel_common.kafka.config import connection_config

from eval.agents import common

REPORT = common.HERE / "scenario_report.md"
RESULT = common.HERE / "scenario_result.json"
TRACE = common.HERE / "trace_result.json"
SCENARIO_RUN = common.HERE.parent / "correlation" / "scenario_run.json"


def actions_for(bootstrap: str, incident_id: str, wait_s: float = 8.0) -> list[dict[str, Any]]:
    """The actions.requested messages of one incident, from the start of the topic."""
    consumer = Consumer(
        {
            **connection_config(bootstrap),
            "group.id": f"check-agents-{uuid.uuid4().hex[:8]}",
            "enable.auto.commit": False,
        }
    )
    consumer.assign([TopicPartition("actions.requested", 0, OFFSET_BEGINNING)])
    found, deadline = [], time.monotonic() + wait_s
    try:
        while time.monotonic() < deadline:
            message = consumer.poll(0.5)
            if message is not None and not message.error():
                value = json.loads(message.value() or b"{}")
                if value.get("incident_id") == incident_id:
                    found.append(value)
    finally:
        consumer.close()
    return found


def find_incident(conn: Any, incident: str | None) -> dict[str, Any]:
    if incident is None:
        source = common.read_json(SCENARIO_RUN)["addresses"]["s1_source"]
        row = conn.execute(
            "SELECT * FROM investigator.incidents WHERE payload->'correlation_key'->>'value' = %s "
            "AND status <> 'queued' ORDER BY revision DESC, enqueued_at DESC LIMIT 1",
            (source,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM investigator.incidents WHERE incident_id = %s "
            "ORDER BY revision DESC LIMIT 1",
            (incident,),
        ).fetchone()
    if row is None:
        raise SystemExit("no such investigation in Postgres")
    return dict(row)


def container_started_at() -> str:
    out = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.StartedAt}}", "sentinelstream-agent-service-1"],
        capture_output=True,
        text=True,
        check=False,
    )
    return out.stdout.strip()


def collect(incident: str | None, restarted_at: str | None) -> dict[str, Any]:
    cfg = common.config()
    with common.connect(cfg) as conn:
        row = find_incident(conn, incident)
        key = (row["incident_id"], row["revision"])
        where = "WHERE incident_id = %s AND revision = %s"
        report = conn.execute(f"SELECT * FROM investigator.reports {where}", key).fetchone()  # noqa: S608
        proposals = conn.execute(
            f"SELECT * FROM investigator.proposals {where} ORDER BY proposal_id",  # noqa: S608
            key,
        ).fetchall()
        audit = conn.execute(
            f"SELECT * FROM investigator.action_audit {where} ORDER BY proposal_id",  # noqa: S608
            key,
        ).fetchall()
        # decisions has no revision column, and both revisions share one incident_id.
        ids = [p["proposal_id"] for p in proposals]
        decisions = conn.execute(
            "SELECT * FROM investigator.decisions WHERE proposal_id = ANY(%s) ORDER BY proposal_id",
            (ids,),
        ).fetchall()
        steps = conn.execute(
            f"SELECT node, started_at, ended_at FROM investigator.steps {where} ORDER BY seq",  # noqa: S608
            key,
        ).fetchall()
        thread = thread_id(str(row["incident_id"]), row["revision"])
        requests = conn.execute(
            "SELECT request_id, role, node, status, answered_model, created_at, answered_at, "
            "reject_count FROM investigator.llm_exchange WHERE thread_id = %s ORDER BY created_at",
            (thread,),
        ).fetchall()
        # The restart may have happened while an earlier revision was waiting.
        waits = conn.execute(
            "SELECT e.node, e.created_at, e.answered_at, i.revision, i.status "
            "FROM investigator.llm_exchange e JOIN investigator.incidents i "
            "ON e.thread_id = i.incident_id::text || ':' || i.revision::text "
            "WHERE e.incident_id = %s ORDER BY e.created_at",
            (row["incident_id"],),
        ).fetchall()
        saver = PostgresSaver(conn)
        checkpoint = saver.get_tuple({"configurable": {"thread_id": thread}})
    state = checkpoint.checkpoint["channel_values"] if checkpoint else {}
    hits = {f"kb:{h['doc_id']}": h["technique_ids"] for h in state.get("knowledge_hits", [])}

    # The message carries no proposal id; its event_id is derived from one (nodes/executor.py).
    expected = {str(uuid.uuid5(p["proposal_id"], "actions.requested")) for p in proposals}
    actions = [
        a
        for a in actions_for(cfg.kafka_bootstrap, str(row["incident_id"]))
        if a.get("event_id") in expected
    ]
    contract = validator("actions.requested")
    citations = report["citations"] if report else []
    techniques = [
        {
            "technique": t,
            "kb_citations": sorted(
                c["evidence_id"] for c in citations if t in hits.get(c["evidence_id"], [])
            ),
        }
        for t in (report["techniques"] if report else [])
    ]
    restart = None
    if restarted_at:
        at = datetime.fromisoformat(restarted_at.replace("Z", "+00:00"))
        across = [
            w for w in waits if w["created_at"] < at and w["answered_at"] and w["answered_at"] > at
        ]
        restart = {
            "restarted_at": restarted_at,
            "container_started_at": container_started_at(),
            "requests_waiting_across_the_restart": [
                f"{w['node']} (revision {w['revision']})" for w in across
            ],
            "final_status": ", ".join(sorted({w["status"] for w in across})) or "-",
        }
    return {
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "incident_id": str(row["incident_id"]),
        "revision": row["revision"],
        "status": row["status"],
        "incident": row["payload"],
        "report": dict(report) if report else None,
        "techniques": techniques,
        "proposals": [dict(p) for p in proposals],
        "decisions": [dict(d) for d in decisions],
        "audit": [dict(a) for a in audit],
        "actions": actions,
        "actions_valid": [
            not list(contract.iter_errors(a)) and a.get("simulated") is True for a in actions
        ],
        "requests": [dict(r) for r in requests],
        "rounds": common.rounds_for(cfg, (r["request_id"] for r in requests)),
        "steps": [dict(s) for s in steps],
        "sql": [
            {k: r.get(k) for k in ("id", "ok", "sql", "row_count", "reason")}
            for r in state.get("sql_results", [])
        ],
        "restart": restart,
    }


def checks(result: dict[str, Any]) -> list[tuple[str, bool]]:
    report = result["report"]
    allowed = [p for p in result["proposals"] if p["gate_allowed"]]
    out = [
        ("a report row exists in Postgres", report is not None),
        ("the investigation finished", result["status"] == "done"),
        ("the report names at least one ATT&CK technique", bool(result["techniques"])),
        (
            "every technique is backed by a kb: citation of a passage that carries it",
            bool(result["techniques"]) and all(t["kb_citations"] for t in result["techniques"]),
        ),
        ("every allowed proposal has a decision", len(result["decisions"]) == len(allowed)),
        (
            "every decision has one contract-valid, simulated actions.requested message",
            len(result["actions"]) == len(result["decisions"]) and all(result["actions_valid"]),
        ),
        ("every decision has an audit row", len(result["audit"]) == len(result["decisions"])),
    ]
    if restart := result["restart"]:
        out.append(
            (
                "a run waiting at the restart resumed from its checkpoint and finished",
                bool(restart["requests_waiting_across_the_restart"])
                and restart["final_status"] == "done",
            )
        )
    return out


def render(result: dict[str, Any], trace: dict[str, Any] | None) -> str:
    report = result["report"] or {}
    payload = result["incident"]
    lines = [
        "# Scenario investigation",
        "",
        "Generated by `eval/agents/check_scenario.py` and `check_trace.py`; do not edit by hand.",
        'The alerts are synthetic (`make scenario ARGS="--only s1"`), sent to `alerts.scored`,',
        "grouped by the real correlator and investigated by the agent service. Model answers came",
        "through the exchange from Claude Code subagents. Token and cost figures are estimates.",
        "",
        f"Incident `{result['incident_id']}` revision {result['revision']}: "
        f"{payload['alert_count']} alerts {payload['counts_by_label']}, severity "
        f"{payload['severity']}. Checked {result['checked_at']}.",
        "",
        "## Checks",
        "",
        *common.table(
            ["Check", "Result"], [(c, common.verdict_word(o)) for c, o in checks(result)]
        ),
        "",
        "## Verdict",
        "",
    ]
    if verdict := report.get("verdict"):
        lines += [
            f"{verdict['verdict']}, confidence {verdict['confidence']}, severity "
            f"{verdict['severity']}. Unsupported claims: {report['unsupported_claims'] or 'none'}.",
            "",
            *common.table(
                ["Technique", "kb: citations carrying it"],
                [
                    (t["technique"], ", ".join(t["kb_citations"]) or "none")
                    for t in result["techniques"]
                ],
            ),
        ]
    lines += ["", "## Proposals, gate and decisions", ""]
    decided = {d["proposal_id"]: d for d in map(_stringed, result["decisions"])}
    lines += common.table(
        ["Action", "Target", "Gate", "Decision", "By"],
        [
            (
                p["action_type"],
                p["target"],
                "allowed" if p["gate_allowed"] else f"blocked: {p['gate_reason']}",
                decided.get(str(p["proposal_id"]), {}).get("decision", "-"),
                decided.get(str(p["proposal_id"]), {}).get("analyst", "-"),
            )
            for p in result["proposals"]
        ],
    )
    lines += [
        "",
        f"`actions.requested` messages read back from Kafka: {len(result['actions'])}, "
        f"contract-valid with `simulated: true`: {sum(result['actions_valid'])}. "
        f"Audit rows: {len(result['audit'])}.",
        "",
        "## Model requests",
        "",
        *common.table(
            ["Node", "Role", "Answered by", "Rejected answers"],
            [
                (r["node"], r["role"], r["answered_model"], r["reject_count"])
                for r in result["requests"]
            ],
        ),
        "",
        f"{len(result['requests'])} requests in {result['rounds']} rounds. Estimated tokens "
        f"{report.get('estimated_tokens')}, estimated cost ${report.get('estimated_cost_usd')}.",
        "",
        "## Queries the investigator ran",
        "",
        *common.table(
            ["Id", "Ran", "Rows", "SQL, or why not"],
            [
                (s["id"], "yes" if s["ok"] else "no", s["row_count"] if s["ok"] else "-",
                 s["sql"] if s["ok"] else s["reason"])
                for s in result["sql"]
            ],
        ),
    ]  # fmt: skip
    if restart := result["restart"]:
        waited = ", ".join(restart["requests_waiting_across_the_restart"]) or "none"
        lines += [
            "",
            "## Restart while waiting for a model",
            "",
            f"`docker compose restart agent-service` at {restart['restarted_at']} (container "
            f"started {restart['container_started_at']}). Requests created before and answered "
            f"after the restart: {waited}. Final status of those runs: "
            f"{restart['final_status']}.",
        ]
    lines += ["", "## Langfuse trace", ""]
    if trace and trace.get("incident_id") == result["incident_id"]:
        lines += common.table(
            ["Check", "Result"],
            [(c, common.verdict_word(o)) for c, o in trace["checks"]],
        )
        lines += ["", f"Trace: {trace['url']}", "", f"Seen by the user: {trace['confirmed']}."]
    else:
        lines.append("Not checked (`make check-trace`).")
    return "\n".join(lines) + "\n"


def _stringed(row: dict[str, Any]) -> dict[str, Any]:
    return {k: str(v) if k == "proposal_id" else v for k, v in row.items()}


def write_report() -> None:
    result = common.read_json(RESULT)
    REPORT.write_text(render(result, common.read_json(TRACE)), encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--incident")
    parser.add_argument("--restarted-at", help="UTC time of a restart made during the run")
    args = parser.parse_args(argv)
    common.write_json(RESULT, collect(args.incident, args.restarted_at))
    write_report()
    failed = [c for c, ok in checks(common.read_json(RESULT)) if not ok]
    print(f"wrote {REPORT}; failed checks: {failed or 'none'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
