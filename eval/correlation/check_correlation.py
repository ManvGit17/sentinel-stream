"""Check what the correlator did with the scripted scenario, and write eval/correlation/report.md.

  uv run python -m eval.correlation.check_correlation                  # the scenario (waits for it)
  uv run python -m eval.correlation.check_correlation --only s1 --restart
  uv run python -m eval.correlation.check_correlation \
      --replay-summary eval/correlation/replay_summary.json

Needs `make up PROFILE=core,ops,ml,app` and `make scenario` (or `make replay-hour SUMMARY=...`).
Incidents are read from Kafka with isolation.level=read_committed, from the scenario's start.

Scenario alerts are synthetic and written to `alerts.scored` directly; this tests the correlator,
not the models. The report is rendered from three result files (the main scenario, the restart run
and the replay observation), so each check can be repeated on its own.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from confluent_kafka import Consumer, ConsumerGroupTopicPartitions, TopicPartition
from confluent_kafka.admin import AdminClient
from sentinel_common.contracts import validator
from sentinel_common.kafka import offsets
from sentinel_common.kafka.config import connection_config

from eval.correlation import panels
from eval.ingest.check_ingest import parse_ts, sql_time
from eval.scoring.check_scoring import STAND_IN_BANNER, prometheus, rows, table
from scripts.ch_migrate import query, read_env

HERE = Path(__file__).resolve().parent
REPORT = HERE / "report.md"
RESULTS = {
    "main": HERE / "main_result.json",
    "restart": HERE / "restart_result.json",
    "replay": HERE / "replay_result.json",
}
RUNS = {"main": HERE / "scenario_run.json", "restart": HERE / "scenario_run_restart.json"}
INCIDENTS, DLQ, ALERTS = "incidents.open", "alerts.scored.dlq", "alerts.scored"
GRAFANA = "http://localhost:3000"
TIMEOUT_S = 12 * 60
SETTLE_S = 60  # keep reading this long after the last expected incident, to catch extra ones
HEADER = (
    "Scenario alerts are synthetic and written to `alerts.scored` directly; this tests the "
    "correlator, not the models."
)


def read_topic(
    bootstrap: str, topic: str, since: datetime, done: Any, timeout_s: float
) -> list[dict[str, Any]]:
    """Messages (value, headers, partition, offset) of a topic since a time, read_committed.

    Reads until `done(messages)` is true and then SETTLE_S more seconds, or until the timeout.
    """
    consumer = Consumer(
        {
            **connection_config(bootstrap),
            "group.id": f"check-correlation-{uuid.uuid4().hex[:8]}",
            "enable.auto.commit": False,
            "isolation.level": "read_committed",
            "auto.offset.reset": "earliest",
        }
    )
    start = offsets.offsets_for_time(bootstrap, topic, since)
    consumer.assign([TopicPartition(topic, p, o) for p, o in start.items()])
    found: list[dict[str, Any]] = []
    deadline, satisfied_at = time.monotonic() + timeout_s, None
    try:
        while time.monotonic() < deadline:
            message = consumer.poll(1.0)
            if message is not None and not message.error():
                try:
                    value = json.loads(message.value() or b"null")
                except (ValueError, TypeError):
                    value = None
                found.append(
                    {
                        "value": value,
                        "headers": [h[0] for h in (message.headers() or [])],
                        "partition": message.partition(),
                        "offset": message.offset(),
                    }
                )
            if satisfied_at is None and done(found):
                satisfied_at = time.monotonic()
            if satisfied_at is not None and time.monotonic() - satisfied_at >= SETTLE_S:
                break
    finally:
        consumer.close()
    return found


def final_revision(messages: list[dict[str, Any]]) -> dict[str, Any]:
    return max(messages, key=lambda m: m.get("revision", 1))


def containing(incidents: list[dict[str, Any]], ids: set[str]) -> dict[str, list[dict[str, Any]]]:
    """Incident id -> its messages, for every incident that holds any of the alert ids."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for message in incidents:
        if ids & set(message["alert_ids"]):
            grouped.setdefault(message["incident_id"], []).append(message)
    return grouped


def check(name: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"check": name, "ok": bool(ok), "detail": detail}


def evaluate_s1(incidents: list[dict[str, Any]], run: dict[str, Any]) -> dict[str, Any]:
    ids = set(run["alerts"]["s1"])
    addr = run["addresses"]
    grouped = containing(incidents, ids)
    checks = [
        check("exactly one incident holds any S1 alert", len(grouped) == 1, f"{len(grouped)}")
    ]
    summary: dict[str, Any] = {"incident_ids": sorted(grouped)}
    if len(grouped) == 1:
        messages = sorted(next(iter(grouped.values())), key=lambda m: m.get("revision", 1))
        last, first = messages[-1], messages[0]
        summary.update(
            revisions=[(m.get("revision"), m["emit_reason"], m["alert_count"]) for m in messages],
            final={
                k: last[k]
                for k in ("correlation_key", "alert_count", "counts_by_label", "severity")
            }
            | {"tactics": last["tactics"], "techniques": last["techniques"]},
        )
        checks += [
            check(
                "final key is {src_ip, A}",
                last["correlation_key"] == {"type": "src_ip", "value": addr["s1_source"]},
                json.dumps(last["correlation_key"]),
            ),
            check(
                "alert_count 70 and all 70 ids (the 5 duplicates changed nothing)",
                last["alert_count"] == len(ids) and set(last["alert_ids"]) == ids,
                f"alert_count {last['alert_count']}, {len(set(last['alert_ids']) & ids)} of "
                f"{len(ids)} ids",
            ),
            check(
                "counts_by_label PortScan 40, SSH-Patator 30",
                last["counts_by_label"] == {"PortScan": 40, "SSH-Patator": 30},
                json.dumps(last["counts_by_label"]),
            ),
            check("severity high", last["severity"] == "high", last["severity"]),
            check(
                "tactics contain TA0007 and TA0006",
                {"TA0007", "TA0006"} <= set(last["tactics"]),
                ", ".join(last["tactics"]),
            ),
            check(
                "techniques contain T1046 and T1110.001",
                {"T1046", "T1110.001"} <= set(last["techniques"]),
                ", ".join(last["techniques"]),
            ),
            check(
                "first revision is severity_threshold, last is window_closed",
                first["emit_reason"] == "severity_threshold"
                and last["emit_reason"] == "window_closed",
                f"{first['emit_reason']} ... {last['emit_reason']}",
            ),
        ]
    return {"checks": checks, "summary": summary}


def evaluate_s2(incidents: list[dict[str, Any]], run: dict[str, Any]) -> dict[str, Any]:
    ids = set(run["alerts"]["s2"])
    host = run["addresses"]["s2_host"]
    grouped = containing(incidents, ids)
    checks = [
        check("exactly one incident holds any S2 alert", len(grouped) == 1, f"{len(grouped)}")
    ]
    summary: dict[str, Any] = {"incident_ids": sorted(grouped)}
    if len(grouped) == 1:
        messages = sorted(next(iter(grouped.values())), key=lambda m: m.get("revision", 1))
        last = messages[-1]
        sources = {run["s2_sources_by_alert"][i] for i in last["alert_ids"] if i in ids}
        summary.update(
            revisions=[(m.get("revision"), m["emit_reason"], m["alert_count"]) for m in messages],
            merged_from=len(last.get("merged_from", [])),
            sources=len(sources),
        )
        checks += [
            check(
                "key is {dst_host, H2}",
                last["correlation_key"] == {"type": "dst_host", "value": host},
                json.dumps(last["correlation_key"]),
            ),
            check(
                "alert_count 24, all 24 ids",
                last["alert_count"] == len(ids) and set(last["alert_ids"]) == ids,
                f"alert_count {last['alert_count']}",
            ),
            check("6 distinct sources", len(sources) == 6, f"{len(sources)}"),
        ]
    return {"checks": checks, "summary": summary}


def lag_for_group(bootstrap: str, group: str, topic: str) -> int:
    admin = AdminClient({**connection_config(bootstrap)})
    ends = offsets.end_offsets(bootstrap, topic)
    asked = ConsumerGroupTopicPartitions(group, [TopicPartition(topic, p) for p in ends])
    committed = admin.list_consumer_group_offsets([asked])[group].result(timeout=15)
    done = {tp.partition: max(tp.offset, 0) for tp in committed.topic_partitions}
    return sum(end - done.get(p, 0) for p, end in ends.items())


def dashboard_checks(env: dict[str, str], at: datetime) -> list[dict[str, Any]]:
    from base64 import b64encode
    from urllib.request import Request, urlopen

    auth = b64encode(f"{env['GRAFANA_ADMIN_USER']}:{env['GRAFANA_ADMIN_PASSWORD']}".encode())
    request = Request(  # noqa: S310
        f"{GRAFANA}/api/dashboards/uid/{panels.UID}",
        headers={"Authorization": f"Basic {auth.decode()}"},
    )
    try:
        status = urlopen(request, timeout=15).status  # noqa: S310
    except OSError as exc:
        status = getattr(exc, "code", 0)
    found = [check(f"Grafana dashboard {panels.UID} exists", status == 200, f"HTTP {status}")]
    for panel in panels.PANELS:
        try:
            series = len(prometheus(panels.for_evaluation(panel.expr), at))
        except OSError:
            series = 0
        ok = series > 0 or panel.may_be_empty
        found.append(check(f"panel: {panel.title}", ok, f"{series} series"))
    return found


def run_main(args: argparse.Namespace, key: str) -> dict[str, Any]:
    run = json.loads(RUNS[key].read_text(encoding="utf-8"))
    since = parse_ts(run["started_at"]) - timedelta(seconds=10)
    want = [s for s in ("s1", "s2") if run["only"] in ("all", s)]

    def closed(messages: list[dict[str, Any]]) -> bool:
        incidents = [m["value"] for m in messages if m["value"]]
        return all(
            any(
                m["emit_reason"] == "window_closed" and set(run["alerts"][s]) & set(m["alert_ids"])
                for m in incidents
            )
            for s in want
        )

    messages = read_topic(args.bootstrap, INCIDENTS, since, closed, TIMEOUT_S)
    incidents = [m["value"] for m in messages if m["value"]]
    contract = validator(INCIDENTS)
    invalid = [m for m in incidents if not contract.is_valid(m)]

    results: dict[str, Any] = {}
    checks: list[dict[str, Any]] = []
    if "s1" in want:
        results["s1"] = evaluate_s1(incidents, run)
        checks += results["s1"]["checks"]
    if "s2" in want:
        results["s2"] = evaluate_s2(incidents, run)
        checks += results["s2"]["checks"]
        own = containing(incidents, set(run["alerts"]["s2"]))
        other = {
            m["incident_id"]
            for m in incidents
            if set(run["alerts"]["s2"]) & set(m["alert_ids"]) and m["incident_id"] not in own
        }
        checks.append(check("no S2 alert in any other incident", not other, f"{len(other)} others"))
    checks.append(
        check(
            f"every emitted message validates against {INCIDENTS} 1.1",
            not invalid,
            f"{len(incidents)} messages, {len(invalid)} invalid",
        )
    )

    dlq_found: list[str] = []
    if run.get("poison_event_id"):
        dlq = read_topic(args.bootstrap, DLQ, since, lambda m: bool(m), 60)
        hits = [
            m for m in dlq if run["poison_event_id"].encode() in json.dumps(m["value"]).encode()
        ]
        names = sorted({h for m in hits for h in m["headers"]})
        dlq_found = names
        checks.append(
            check(
                f"the poison alert reached {DLQ} with the KIP-1034 headers",
                bool(hits) and any(n.startswith("__streams.errors.") for n in names),
                "headers: " + ", ".join(names) if names else "no record",
            )
        )

    if key == "main":
        checks += dashboard_checks(read_env(), datetime.now(UTC))

    return {
        "checked_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "run_id": run["run_id"],
        "only": run["only"],
        "restart": run.get("restart"),
        "passed": all(c["ok"] for c in checks),
        "checks": checks,
        "scenarios": {k: v["summary"] for k, v in results.items()},
        "dlq_headers": dlq_found,
        "messages_read": len(incidents),
    }


def run_replay(args: argparse.Namespace) -> dict[str, Any]:
    summary = json.loads(args.replay_summary.read_text(encoding="utf-8"))
    start = parse_ts(summary["replay_start"])
    end = parse_ts(summary["replay_end"]) + timedelta(seconds=summary["max_delay_s"])
    deadline = time.monotonic() + 180
    while True:
        remaining = lag_for_group(args.bootstrap, "correlator", ALERTS)
        if remaining == 0 or time.monotonic() > deadline:
            break
        time.sleep(3)
    time.sleep(45)  # let the merge hold and the last emits reach ClickHouse
    window = f"ts BETWEEN {sql_time(start - timedelta(minutes=1))} AND {sql_time(end)}"
    final = "sentinel.incidents_open FINAL"
    orphans = int(
        query(
            "SELECT count() FROM (SELECT arrayJoin(alert_ids) AS id "  # noqa: S608
            f"FROM {final} WHERE {window}) WHERE id NOT IN "
            f"(SELECT event_id FROM sentinel.alerts_scored WHERE {window})"
        )
    )
    referenced = int(
        query(
            "SELECT count() FROM (SELECT arrayJoin(alert_ids) AS id "  # noqa: S608
            f"FROM {final} WHERE {window})"
        )
    )

    def by(col: str) -> list[list[str]]:
        return rows(
            f"SELECT {col}, count() FROM {final} WHERE {window} GROUP BY {col} ORDER BY {col}"  # noqa: S608
        )

    merged = int(
        query(f"SELECT countIf(length(merged_from) > 0) FROM {final} WHERE {window}")  # noqa: S608
    )
    total = int(query(f"SELECT count() FROM {final} WHERE {window}"))  # noqa: S608
    checks = [
        check(
            "committed offset = end offset for group correlator on alerts.scored",
            remaining == 0,
            f"lag {remaining}",
        ),
        check(
            "every alert_ids entry exists in sentinel.alerts_scored",
            orphans == 0,
            f"{referenced - orphans} of {referenced} found",
        ),
    ]
    return {
        "checked_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "run_id": summary["run_id"],
        "window": [summary["replay_start"], summary["replay_end"]],
        "passed": all(c["ok"] for c in checks),
        "checks": checks,
        "incidents": total,
        "merged": merged,
        "by_key_type": by("key_type"),
        "by_severity": by("severity"),
        "by_emit_reason": by("emit_reason"),
    }


def render(results: dict[str, dict[str, Any] | None]) -> str:
    main, restart, replay = results["main"], results["restart"], results["replay"]
    lines = [
        "# Correlation check",
        "",
        "Generated by `eval/correlation/check_correlation.py`; do not edit by hand.",
        "",
        f"> {HEADER}",
        "",
    ]
    if main:
        lines += [
            "## Scenario",
            "",
            "- Commands: `make scenario`, then `make check-correlation`"
            " (`uv run python -m eval.correlation.scenario`, "
            "`uv run python -m eval.correlation.check_correlation`)",
            f"- Run `{main['run_id']}`, checked {main['checked_at']}",
            f"- Result: **{'PASS' if main['passed'] else 'FAIL'}**",
            "",
            *table(
                ["Check", "Result", "Detail"],
                [[c["check"], "pass" if c["ok"] else "FAIL", c["detail"]] for c in main["checks"]],
            ),
            "",
        ]
        for name, label in (
            ("s1", "S1: scan then brute force"),
            ("s2", "S2: distributed brute force"),
        ):
            data = main["scenarios"].get(name)
            if data:
                lines += [f"### {label}", "", f"- Incident ids: {', '.join(data['incident_ids'])}"]
                lines += [
                    "- Revisions (revision, emit_reason, alert_count): "
                    + "; ".join(f"{r}, {e}, {n}" for r, e, n in data.get("revisions", []))
                ]
                if name == "s2":
                    lines += [
                        f"- `merged_from` holds {data.get('merged_from')} `src_ip` candidates "
                        f"(0 to 6 qualify); {data.get('sources')} distinct sources"
                    ]
                lines += [""]
        lines += [
            "### Dead-letter headers",
            "",
            "KIP-1034 names written by Kafka Streams: "
            + (", ".join(f"`{h}`" for h in main["dlq_headers"]) or "none")
            + ". The Python consumers use `dlq.*` names (ADR 0008); the two sets differ.",
            "",
        ]
    if restart:
        r = restart.get("restart") or {}
        lines += [
            "## Restart",
            "",
            f"- Run `{restart['run_id']}` (S1 only), checked {restart['checked_at']}",
            f"- `docker compose restart correlator` at {r.get('at', 'n/a')}, took "
            f"{r.get('seconds', 'n/a')} s, exit {r.get('exit_code', 'n/a')}",
            f"- Result: **{'PASS' if restart['passed'] else 'FAIL'}** (the changelog restored the "
            "open session)",
            "",
            *table(
                ["Check", "Result", "Detail"],
                [
                    [c["check"], "pass" if c["ok"] else "FAIL", c["detail"]]
                    for c in restart["checks"]
                ],
            ),
            "",
        ]
    if replay:
        lines += [
            "## Replay observation",
            "",
            STAND_IN_BANNER,
            "",
            f"- Run `{replay['run_id']}`, window {replay['window'][0]} to {replay['window'][1]}, "
            f"checked {replay['checked_at']}",
            f"- Result: **{'PASS' if replay['passed'] else 'FAIL'}**",
            "",
            *table(
                ["Check", "Result", "Detail"],
                [
                    [c["check"], "pass" if c["ok"] else "FAIL", c["detail"]]
                    for c in replay["checks"]
                ],
            ),
            "",
            f"Incidents (latest revision each): {replay['incidents']}; with `merged_from`: "
            f"{replay['merged']}.",
            "",
            *table(["key_type", "n"], replay["by_key_type"] or [["-", "0"]]),
            "",
            *table(["severity", "n"], replay["by_severity"] or [["-", "0"]]),
            "",
            *table(["emit_reason", "n"], replay["by_emit_reason"] or [["-", "0"]]),
            "",
        ]
    return "\n".join(lines)


def load_results() -> dict[str, dict[str, Any] | None]:
    return {
        k: json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
        for k, p in RESULTS.items()
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", choices=["all", "s1", "s2"], default="all")
    parser.add_argument("--restart", action="store_true", help="check the restart run (S1 only)")
    parser.add_argument("--replay-summary", type=Path, default=None)
    parser.add_argument("--bootstrap", default="localhost:9094")
    args = parser.parse_args(argv)

    if args.replay_summary:
        key, result = "replay", run_replay(args)
    else:
        key = "restart" if args.restart else "main"
        if args.restart and args.only != "s1":
            parser.error("--restart needs --only s1")
        if not RUNS[key].is_file():
            raise SystemExit(f"{RUNS[key]} not found: run `make scenario` first")
        result = run_main(args, key)
    RESULTS[key].write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    results = load_results()
    text = render(results)
    REPORT.write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
