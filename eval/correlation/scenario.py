"""Write a scripted attack scenario to alerts.scored, to test the correlator on its own.

  uv run python -m eval.correlation.scenario                 # both scenarios (about 3.5 minutes)
  uv run python -m eval.correlation.scenario --only s1 --restart-correlator

The alerts are synthetic and contract-valid. The stand-in models do not promise to label anything
PortScan or SSH-Patator, so the scenario skips them and tests the correlator, not the models.

  S1  one source scans one host (40 PortScan alerts in 60 s), pauses 90 s, then brute-forces it
      (30 SSH-Patator alerts in 60 s). Five of the alerts are sent twice with the same event_id.
  S2  six sources brute-force one host, 4 SSH-Patator alerts each, interleaved over 120 s.
  poison  one alert breaks the contract (score 2.0): it must reach alerts.scored.dlq.

Addresses come from the benchmarking range 198.18.0.0/15 with a per-run octet, so a rerun never
joins an earlier run's sessions. Everything is recorded in scenario_run.json for the check.
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sentinel_common.contracts import validator
from sentinel_common.kafka.producer import JsonProducer, make_producer

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TOPIC = "alerts.scored"
SCAN_ALERTS, SCAN_SECONDS = 40, 60.0
PAUSE_SECONDS = 90.0
BRUTE_ALERTS, BRUTE_SECONDS = 30, 60.0
S2_SOURCES, S2_ROUNDS, S2_ROUND_SECONDS = 6, 4, 40.0
DUPLICATES = 5


@dataclass(frozen=True)
class Step:
    """One alert to send `offset` seconds after the start; `name` identifies it in the run file."""

    offset: float
    name: str
    scenario: str
    src_ip: str
    dst_ip: str
    label: str
    score: float = 0.95
    resend_of: str | None = None


def addresses(octet: int) -> dict[str, Any]:
    """Per-run addresses, all inside 198.18.0.0/15."""
    return {
        "s1_source": f"198.18.{octet}.7",
        "s1_host": f"198.19.{octet}.10",
        "s2_sources": [f"198.18.{octet}.{10 + i}" for i in range(1, S2_SOURCES + 1)],
        "s2_host": f"198.19.{octet}.20",
    }


def plan(addr: dict[str, Any], only: str = "all") -> list[Step]:
    """The scenario as a list of steps, sorted by send time."""
    steps: list[Step] = []
    if only in ("all", "s1"):
        src, host = addr["s1_source"], addr["s1_host"]
        for i in range(SCAN_ALERTS):
            steps.append(
                Step(i * SCAN_SECONDS / SCAN_ALERTS, f"s1-scan-{i}", "s1", src, host, "PortScan")
            )
        brute_start = SCAN_SECONDS + PAUSE_SECONDS
        for j in range(BRUTE_ALERTS):
            offset = brute_start + j * BRUTE_SECONDS / BRUTE_ALERTS
            steps.append(Step(offset, f"s1-ssh-{j}", "s1", src, host, "SSH-Patator"))
        resend_at = brute_start + BRUTE_SECONDS + 2
        for i in range(DUPLICATES):
            steps.append(
                Step(
                    resend_at, f"s1-dup-{i}", "s1", src, host, "PortScan", resend_of=f"s1-scan-{i}"
                )
            )
    if only in ("all", "s2"):
        host = addr["s2_host"]
        for rnd in range(S2_ROUNDS):
            for b, src in enumerate(addr["s2_sources"], start=1):
                offset = rnd * S2_ROUND_SECONDS + b * 2.0
                steps.append(Step(offset, f"s2-{rnd}-{b}", "s2", src, host, "SSH-Patator"))
    if only == "all":
        steps.append(
            Step(5.0, "poison", "poison", addr["s1_source"], addr["s1_host"], "PortScan", score=2.0)
        )
    return sorted(steps, key=lambda s: (s.offset, s.name))


def make_alert(step: Step, event_id: str, ts: datetime) -> dict[str, Any]:
    """A contract-valid alerts.scored message (schema_version 1.0)."""
    return {
        "event_id": event_id,
        "ts": ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{ts.microsecond // 1000:03d}Z",
        "source": "scenario",
        "schema_version": "1.0",
        "source_event_id": str(uuid.uuid4()),
        "kind": "flow",
        "src_ip": step.src_ip,
        "dst_ip": step.dst_ip,
        "host": None,
        "score": step.score,
        "anomaly_score": None,
        "label": step.label,
        "model_version": "scenario@1",
        "top_features": [],
    }


def restart_correlator() -> dict[str, Any]:
    started = datetime.now(UTC)
    result = subprocess.run(
        ["docker", "compose", "restart", "correlator"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return {
        "at": started.isoformat(),
        "seconds": round((datetime.now(UTC) - started).total_seconds(), 1),
        "exit_code": result.returncode,
    }


def run(args: argparse.Namespace) -> int:
    octet = args.octet or random.randint(1, 254)  # noqa: S311  (an address, not a secret)
    addr = addresses(octet)
    steps = plan(addr, args.only)
    run_id = uuid.uuid4().hex[:8]
    producer = JsonProducer(make_producer(args.bootstrap, "correlation-scenario"))
    check = validator(TOPIC)

    start = datetime.now(UTC)
    t0 = time.monotonic()
    sent: dict[str, dict[str, Any]] = {}
    record: dict[str, Any] = {
        "run_id": run_id,
        "only": args.only,
        "started_at": start.isoformat(),
        "addresses": addr,
        "restart": None,
        "alerts": {"s1": [], "s2": []},
        "s2_sources_by_alert": {},
        "duplicates": [],
        "poison_event_id": None,
        "poison_sent_at": None,
    }
    for step in steps:
        wait = step.offset - (time.monotonic() - t0)
        if wait > 0:
            time.sleep(wait)
        if step.resend_of:
            alert = sent[step.resend_of]  # unchanged: same event_id and ts
            record["duplicates"].append(alert["event_id"])
        else:
            alert = make_alert(step, str(uuid.uuid4()), datetime.now(UTC))
            sent[step.name] = alert
        errors = [e.message for e in check.iter_errors(alert)]
        if step.scenario == "poison":
            if not errors:
                raise SystemExit("the poison alert is valid; the scenario is wrong")
            record["poison_event_id"] = alert["event_id"]
            record["poison_sent_at"] = datetime.now(UTC).isoformat()
        elif errors:
            raise SystemExit(f"{step.name} breaks the contract: {errors[0]}")
        elif not step.resend_of:
            record["alerts"][step.scenario].append(alert["event_id"])
            if step.scenario == "s2":
                record["s2_sources_by_alert"][alert["event_id"]] = step.src_ip
        producer.send(TOPIC, step.src_ip, alert)
        if args.restart_correlator and step.name == f"s1-scan-{SCAN_ALERTS - 1}":
            producer.flush()
            print(f"restarting the correlator at +{time.monotonic() - t0:.0f}s", flush=True)
            record["restart"] = restart_correlator()
    undelivered = producer.flush(30)
    if undelivered or producer.take_errors():
        raise SystemExit(f"{undelivered} alerts were not delivered")
    record["finished_at"] = datetime.now(UTC).isoformat()
    record["window_closes_after"] = (
        datetime.now(UTC) + timedelta(minutes=7)
    ).isoformat()  # gap 5 min + grace 1 min + merge hold
    args.out.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(
        f"scenario {run_id}: {sum(len(v) for v in record['alerts'].values())} alerts, "
        f"{len(record['duplicates'])} duplicates, poison={record['poison_event_id'] is not None}"
        f"; wrote {args.out}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", choices=["all", "s1", "s2"], default="all")
    parser.add_argument("--bootstrap", default="localhost:9094")
    parser.add_argument(
        "--octet",
        type=int,
        choices=range(1, 255),
        metavar="1-254",
        help="third address octet; a caller that must know the addresses in advance sets it",
    )
    parser.add_argument(
        "--restart-correlator",
        action="store_true",
        help="restart the correlator container after the PortScan alerts (S1 only)",
    )
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.restart_correlator and args.only != "s1":
        parser.error("--restart-correlator needs --only s1")
    if args.out is None:
        name = "scenario_run_restart.json" if args.restart_correlator else "scenario_run.json"
        args.out = HERE / name
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
