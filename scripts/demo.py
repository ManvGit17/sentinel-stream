"""The demo, end to end (`make demo`, docs/demo.md).

  make demo                                    # you approve in the console
  make demo ARGS="--auto-approve --record"     # unattended, writes eval/demo/demo_run.md
  make agents-exchange                         # back to the default model backend

Needs `make up PROFILE=core,ml,app,agents,ui` and the migrations and users. It stops at once if
both investigator run slots are taken, incidents are still awaiting approval, or ClickHouse is
not ingesting. It switches the agent
service to the scripted backend (fixed rules, not a model), starts a low-rate replay and attack
scenario s1, waits for the correlator's incident, and waits for the decision to be recorded.
Every time it prints was measured in this run. Passwords are read from .env and never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from clickhouse_connect.driver.exceptions import ClickHouseError
from investigator.config import Config, load_environment
from investigator.store import ACTIVE_STATUSES

from eval.correlation.scenario import addresses
from eval.groups import not_consuming, read_groups
from eval.load import load_math
from eval.probe import ingestion_check
from scripts import pg_users
from scripts.ch_migrate import ROOT, query, read_env
from scripts.pg_migrate import psql

GATEWAY = "http://127.0.0.1:8000"
CONSOLE = "http://127.0.0.1:3100"
PROFILES = "core,ml,app,agents,ui"
SERVICES = (
    "kafka", "redis", "postgres", "clickhouse", "qdrant", "mlflow",
    "flow-scorer", "log-scorer", "correlator", "agent-service", "gateway", "console",
)  # fmt: skip
HEADERS = {"X-Sentinel-Request": "1"}
RECORD = ROOT / "eval" / "demo" / "demo_run.md"
APPEAR_TIMEOUT_S = 240  # scenario s1 raises its incident about 150 s after it starts
APPROVAL_TIMEOUT_S = 150
EXECUTE_TIMEOUT_S = 120
TARGET_S = 180
RAW_GROUP = "clickhouse-raw-flows"
RAW_LAG_LIMIT = 1000  # messages; more than this, for this long, and ClickHouse is not keeping up
RAW_LAG_TIMEOUT_S = 30.0
# Consumers the demo relies on besides ClickHouse's, which the ingestion probe checks.
SERVICE_GROUPS = ("flow-scorer", "log-scorer", "correlator", "agent-service")


class Failed(RuntimeError):
    """A step did not succeed; the text says what to do."""


@dataclass
class Run:
    started: float = field(default_factory=time.monotonic)
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    steps: list[tuple[str, float, float]] = field(default_factory=list)  # name, seconds, ended

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        print(f"[{time.monotonic() - self.started:6.1f} s] {name} ...", flush=True)
        begun = time.monotonic()
        yield
        now = time.monotonic()
        self.steps.append((name, now - begun, now - self.started))
        print(f"[{now - self.started:6.1f} s] {name}: {now - begun:.1f} s", flush=True)

    def total(self) -> float:
        return self.steps[-1][2] if self.steps else 0.0


def wait_for(check: Callable[[], Any], timeout: float, what: str, every: float = 1.0) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        if value := check():
            return value
        if time.monotonic() > deadline:
            raise Failed(f"{what} did not happen within {timeout:.0f} s")
        time.sleep(every)


def compose(*args: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT,
        env={**os.environ, "COMPOSE_PROFILES": PROFILES, **(env or {})},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if result.returncode != 0:
        raise Failed(f"docker compose {args[0]} failed: {result.stderr.strip()[-600:]}")
    return result.stdout


def preflight() -> None:
    """Every service healthy, and the migrations and users applied."""
    lines = compose("ps", "--format", "json").strip().splitlines()
    health = {row["Service"]: row.get("Health", "") for row in map(json.loads, lines)}
    down = [name for name in SERVICES if health.get(name) != "healthy"]
    if down:
        raise Failed(f"not healthy: {', '.join(down)}. Run: make up PROFILE={PROFILES}")
    users = psql(
        "SELECT CASE WHEN to_regclass('gateway.users') IS NULL "
        "OR to_regclass('investigator.followups') IS NULL THEN 'missing' ELSE 'ok' END;"
    ).strip()
    if users != "ok":
        raise Failed("Postgres tables are missing. Run: make pg-migrate")
    if int(psql("SELECT count(*) FROM gateway.users WHERE username = 'analyst';").strip()) < 1:
        raise Failed("the analyst user is missing. Run: make gateway-users")
    if roles := pg_users.cannot_log_in(read_env()):
        raise Failed(f"Postgres roles cannot log in: {', '.join(roles)}. Run: make pg-users")
    ready = query("SELECT count() FROM system.users WHERE name IN ('agent_ro', 'gateway_ro')")
    if ready.strip() != "2":
        raise Failed("ClickHouse users are missing. Run: make ch-agent-user ch-gateway-user")


def run_slots() -> tuple[int, int]:
    """Investigations holding a run slot, and how many slots there are."""
    statuses = ", ".join(f"'{s}'" for s in ACTIVE_STATUSES)
    taken = psql(
        f"SELECT count(*) FROM investigator.incidents WHERE status IN ({statuses});"  # noqa: S608
    )
    limit = os.environ.get("AGENT_MAX_ACTIVE") or read_env().get("AGENT_MAX_ACTIVE") or "2"
    return int(taken.strip()), int(limit)


def awaiting_approval() -> list[tuple[str, int, list[str]]]:
    """Incidents waiting for an analyst: id, revision and the proposals still to decide."""
    found = psql(
        "SELECT i.incident_id, i.revision, p.proposal_id FROM investigator.incidents i "
        "LEFT JOIN investigator.proposals p ON p.incident_id = i.incident_id "
        "AND p.revision = i.revision AND p.gate_allowed AND p.eval_run IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM investigator.decisions d "
        "WHERE d.proposal_id = p.proposal_id) "
        "WHERE i.status = 'awaiting_approval' ORDER BY i.enqueued_at, p.proposal_id;"
    )
    waiting: dict[tuple[str, int], list[str]] = {}
    for line in found.splitlines():
        if not line.strip():
            continue
        incident, revision, proposal = line.strip().split("|")
        proposals = waiting.setdefault((incident, int(revision)), [])
        if proposal:
            proposals.append(proposal)
    return [(incident, revision, p) for (incident, revision), p in waiting.items()]


def probe_ingestion() -> dict[str, Any]:
    load_environment()
    try:
        return ingestion_check(Config.from_env())
    except ClickHouseError as error:
        return {"ok": False, "reason": f"it did not answer ({type(error).__name__})"}


def raw_flows_drain() -> dict[str, Any]:
    return load_math.wait_for_drain(
        read_groups, (RAW_GROUP,), threshold=RAW_LAG_LIMIT, timeout=RAW_LAG_TIMEOUT_S
    )


def missing_members() -> list[str]:
    return not_consuming(read_groups(), SERVICE_GROUPS)


def readiness_problems(
    slots: Callable[[], tuple[int, int]] = run_slots,
    approvals: Callable[[], list[tuple[str, int, list[str]]]] = awaiting_approval,
    probe: Callable[[], dict[str, Any]] = probe_ingestion,
    drain: Callable[[], dict[str, Any]] = raw_flows_drain,
    members: Callable[[], list[str]] = missing_members,
) -> list[str]:
    """Why the demo would stall or mislead if it started now; empty when it can start."""
    problems = []
    taken, limit = slots()
    if taken >= limit:
        problems.append(
            f"all {limit} investigator run slots are taken, so the demo's incident would stay "
            "queued. See `make agents-status`. A run waiting for a model answer is released by "
            "`make llm-round`, answering the batch and `make llm-submit FILE=...`."
        )
    if waiting := approvals():
        lines = ["incidents left over from earlier work are awaiting approval:"]
        for incident, revision, proposals in waiting:
            lines.append(f"    incident {incident} revision {revision}")
            lines += [
                f'      make decide ARGS="--incident {incident} --proposal {proposal} '
                '--decision rejected --analyst <you>"'
                for proposal in proposals
            ]
        lines.append(
            "    Clear them by deciding each proposal (commands above, or in the console at "
            f"{CONSOLE}). Actions are simulated; rejecting executes nothing."
        )
        problems.append("\n".join(lines))
    problems += members()
    checked = probe()
    if not checked["ok"]:
        problems.append(
            f"ClickHouse is not ingesting alerts.scored: {checked['reason']}. Look at "
            "`docker compose logs clickhouse` and `make lag`."
        )
    drained = drain()
    # A group with no member is already named above; its lag would say nothing.
    if drained["timed_out"] and not drained.get("not_consuming"):
        problems.append(
            f"ClickHouse is {drained['lag'][RAW_GROUP]} messages behind on raw.flows after "
            f"{drained['waited_s']:.0f} s. Wait for it to catch up (`make lag`)."
        )
    return problems


def require_ready() -> None:
    if problems := readiness_problems():
        raise Failed("the demo cannot start:\n" + "\n".join(f"  - {p}" for p in problems))


def set_backend(backend: str) -> None:
    compose(
        "up", "-d", "--no-deps", "--force-recreate", "--wait", "--wait-timeout", "240",
        "agent-service",
        env={"AGENT_LLM_BACKEND": backend},
    )  # fmt: skip


def login(username: str, password: str) -> httpx.Client:
    client = httpx.Client(base_url=GATEWAY, headers=HEADERS, timeout=15)
    client.post("/auth/login", json={"username": username, "password": password}).raise_for_status()
    return client


def analyst() -> httpx.Client:
    password = read_env().get("GATEWAY_ANALYST_PASSWORD")
    if not password:
        raise Failed("GATEWAY_ANALYST_PASSWORD is not set; run `make env`")
    return login("analyst", password)


def wait_for_backend(client: httpx.Client, backend: str) -> None:
    wait_for(
        lambda: client.get("/meta").json().get("llm_backend") == backend,
        60,
        f"the gateway reporting the {backend} backend",
    )


def replay_command() -> list[str]:
    """A slow replay of the three datasets (20 events/s each) so the ticker moves."""
    data = ROOT / "data" / "raw"
    return [
        "uv", "run", "replayer",
        "--flows", str(data / "cicids2017" / "tuesday.csv"),
        "--bgl", str(data / "loghub" / "bgl" / "BGL.log"),
        "--ssh", str(data / "loghub" / "ssh" / "SSH.log"),
        "--flow-start", "2017-07-04T12:00:00Z",
        "--log-start", "2005-06-14T00:00:00Z",
        "--ssh-start", "2017-12-10T09:00:00Z",
        "--duration", "2h", "--speed", "30", "--eps-cap", "60", "--seed", "7",
    ]  # fmt: skip


@contextmanager
def background(command: Sequence[str], log: Path) -> Iterator[subprocess.Popen[bytes]]:
    """A child process that is stopped, with its children, when the block ends."""
    with log.open("wb") as handle:
        process = subprocess.Popen(command, cwd=ROOT, stdout=handle, stderr=subprocess.STDOUT)
    try:
        yield process
    finally:
        if process.poll() is None:
            if sys.platform == "win32":  # `uv run` starts a child that terminate() would leave
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    capture_output=True,
                    check=False,
                )
            else:
                process.terminate()
            process.wait(timeout=20)


def scenario_command(octet: int, out: Path) -> list[str]:
    return [
        "uv", "run", "python", "-m", "eval.correlation.scenario",
        "--only", "s1", "--octet", str(octet), "--out", str(out),
    ]  # fmt: skip


def find_incident(source: str, since: datetime) -> str | None:
    """The scenario's own incident: by its correlation key, queued since this run began."""
    found = psql(
        "SELECT incident_id FROM investigator.incidents "  # noqa: S608
        f"WHERE payload->'correlation_key'->>'value' = '{source}' "
        f"AND enqueued_at >= '{since.isoformat()}' ORDER BY enqueued_at LIMIT 1;"
    ).strip()
    return found or None


def queued_count() -> int:
    return int(psql("SELECT count(*) FROM investigator.incidents WHERE status = 'queued';").strip())


def waiting_count() -> int:
    sql = "SELECT count(*) FROM investigator.incidents WHERE status = 'waiting_llm';"
    return int(psql(sql).strip())


@dataclass
class Stack:
    """What the shared preparation started."""

    run: Run
    client: httpx.Client
    source: str
    queued_before: int
    waiting_before: int


@contextmanager
def prepared(run: Run) -> Iterator[Stack]:
    """Preflight, scripted backend, replay and scenario (`make demo` and `make e2e`)."""
    with run.step("check the stack"):
        preflight()
        require_ready()
        queued, waiting = queued_count(), waiting_count()
    print(f"  other incidents queued: {queued}; waiting for model answers: {waiting}")
    with run.step("switch the agent service to the scripted backend"):
        set_backend("scripted")
        client = analyst()
        wait_for_backend(client, "scripted")
    octet = random.randint(1, 254)  # noqa: S311  (an address, not a secret)
    source = str(addresses(octet)["s1_source"])
    with tempfile.TemporaryDirectory(prefix="sentinel-demo-") as folder:
        work = Path(folder)
        with (
            background(replay_command(), work / "replay.log"),
            background(scenario_command(octet, work / "scenario.json"), work / "scenario.log"),
        ):
            print(f"  replay and scenario s1 are running (source {source})")
            yield Stack(run, client, source, queued, waiting)


def proposals_of(client: httpx.Client, incident: str) -> dict[str, Any]:
    response = client.get(f"/incidents/{incident}")
    response.raise_for_status()
    detail: dict[str, Any] = response.json()
    return detail


def approve_all(client: httpx.Client, incident: str) -> int:
    """Every allowed proposal: the investigator records nothing until all are decided."""
    allowed = [p for p in proposals_of(client, incident)["proposals"] if p["gate_allowed"]]
    if not allowed:
        raise Failed("the incident has no allowed proposal")
    for proposal in allowed:
        client.post(
            f"/incidents/{incident}/decision",
            json={"proposal_id": proposal["proposal_id"], "decision": "approved"},
        ).raise_for_status()
    return len(allowed)


def record(path: Path, stack: Stack, facts: dict[str, Any], problem: str) -> None:
    run = stack.run
    total = run.total()
    lines = [
        "# Demo run",
        "",
        "Written by `scripts/demo.py`. Reports and answers in this run came from the",
        "**scripted demo backend (fixed rules, not a model)**, and the alerts behind the incident",
        "are the synthetic scenario s1. It times the pipeline and the console API, not a model.",
        "",
        '- Command: `make demo ARGS="--auto-approve --record"`',
        f"- Started: {run.started_at.isoformat(timespec='seconds')}",
        f"- Result: {'every step succeeded' if not problem else 'FAILED: ' + problem}",
        f"- Total: {total:.1f} s (target: under {TARGET_S} s: "
        f"{'met' if total < TARGET_S and not problem else 'not met'})",
        f"- Other incidents queued at the start: {stack.queued_before}",
        f"- Incidents waiting for model answers at the start: {stack.waiting_before}",
        *(f"- {name}: {value}" for name, value in facts.items()),
        "",
        "| Step | Seconds | Ended at (s) |",
        "| --- | --- | --- |",
        *(f"| {name} | {seconds:.1f} | {ended:.1f} |" for name, seconds, ended in run.steps),
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def demo(auto_approve: bool, write_record: bool) -> int:
    run = Run()
    facts: dict[str, Any] = {}
    with prepared(run) as stack:
        problem = ""
        try:
            with run.step("correlator raises the scenario's incident"):
                incident = wait_for(
                    lambda: find_incident(stack.source, run.started_at),
                    APPEAR_TIMEOUT_S,
                    "the scenario's incident",
                )
            facts["Incident"] = incident
            client = stack.client
            with run.step("investigation reaches approval"):
                wait_for(
                    lambda: (
                        proposals_of(client, incident)["summary"]["status"] == "awaiting_approval"
                    ),
                    APPROVAL_TIMEOUT_S,
                    "awaiting_approval",
                )
            print(f"\n  Open {CONSOLE}/incidents/{incident}")
            print("  Log in as analyst; the password is GATEWAY_ANALYST_PASSWORD in .env.")
            print("  Approve the proposals in the console.\n")
            with run.step("decision and simulated execution"):
                if auto_approve:
                    facts["Proposals approved by the script"] = approve_all(client, incident)
                audit = wait_for(
                    lambda: proposals_of(client, incident)["audit"],
                    EXECUTE_TIMEOUT_S,
                    "the audit row",
                )
            facts["Decisions"] = ", ".join(
                f"{a['action_type']} {a['decision']} by {a['decided_by']} (simulated)"
                for a in audit
            )
            facts["actions.requested key"] = incident
        except (Failed, httpx.HTTPError) as error:
            problem = str(error)
            print(f"error: {problem}", file=sys.stderr)
        for name, value in facts.items():
            print(f"  {name}: {value}")
        print(f"\nTotal: {run.total():.1f} s")
        if write_record:
            record(RECORD, stack, facts, problem)
            print(f"wrote {RECORD.relative_to(ROOT).as_posix()}")
    print("The agent service is still scripted. Back to the exchange: make agents-exchange")
    return 1 if problem else 0


def restore_exchange() -> int:
    set_backend("exchange")
    wait_for_backend(analyst(), "exchange")
    print("agent service: exchange backend (/meta confirms it)")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--auto-approve", action="store_true")
    parser.add_argument("--record", action="store_true", help="write eval/demo/demo_run.md")
    parser.add_argument("--restore-exchange", action="store_true")
    args = parser.parse_args(argv)
    if args.record and not args.auto_approve:
        parser.error("--record needs --auto-approve: a person's reading time is not a measurement")
    try:
        if args.restore_exchange:
            return restore_exchange()
        return demo(args.auto_approve, args.record)
    except (Failed, httpx.HTTPError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
