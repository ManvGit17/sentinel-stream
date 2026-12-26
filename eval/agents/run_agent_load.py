"""The agent-tier load test (`make agent-load`, docs/adr/0038).

  make agent-load ARGS="--reset-leftovers"

12 runs: 10, 50 and 200 incidents a minute, each with a simulated model delay of 0, 2, 5 and
10 s. The agent service runs with the scripted backend, notional cost, its own verdict cache and a
cap of 2. **Model latency is a parameter, not a measurement, and the cost is notional.** The
harness plays the analyst: it rejects every allowed proposal at once, so runs finish and can be
cached. Nothing is executed. Results are saved after every run; a finished (rate, delay) is not
repeated. --reset-leftovers is needed when incidents from earlier work are not finished: they are
set to `failed` (nothing is deleted) and the queue, budget and cache keys are cleared.

--reset-only (`make agents-reset`) does that and nothing else: it prints the incidents per status,
closes what is unfinished, and writes no result or report. Run it with the agent service up, so
that it has taken in what waits on incidents.open before it is stopped.
"""

from __future__ import annotations

import argparse
import itertools
import math
import os
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import redis
from investigator.clickhouse import _connect
from investigator.config import Config
from investigator.service import open_pool
from investigator.store import PgStore
from psycopg_pool import ConnectionPool
from sentinel_common.kafka.producer import JsonProducer, make_producer

from eval import stats
from eval.agents import cases, common, load_feed, load_math
from eval.probe import require_ingestion
from scripts.topics import BOOTSTRAP, KAFKA_BIN, kafka_exec

RESULT = common.HERE / "load_result.json"
REPORT = common.HERE / "load_report.md"
RATES = (10, 50, 200)
DELAYS = (0, 2, 5, 10)
FEED_S = 180
OBSERVE_S = 300
STEADY = (60.0, 180.0)
CAP = 2
BUDGET_RUNS = 15  # full runs an hour; see budget_reason
SERVICE = "sentinelstream-agent-service-1"
ERROR = "reset before agent-load"
RESET_ONLY_ERROR = "reset before a new run"
UNFINISHED = "status NOT IN ('done', 'degraded', 'cached', 'failed')"


def compose(*args: str, env: dict[str, str] | None = None) -> None:
    subprocess.run(
        ["docker", "compose", "--profile", "agents", "--profile", "core", *args],
        check=True,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def service_env(delay: float, budget: float) -> dict[str, str]:
    return {
        "AGENT_LLM_BACKEND": "scripted",
        "AGENT_SCRIPTED_COST": "notional",
        "AGENT_SCRIPTED_CACHE": "on",
        "AGENT_SCRIPTED_DELAY_S": str(delay),
        "AGENT_MAX_ACTIVE": str(CAP),
        "AGENT_BUDGET_USD_PER_HOUR": f"{budget:.6f}",
    }


def unfinished(pool: ConnectionPool) -> int:
    with pool.connection() as conn:
        row = conn.execute(
            f"SELECT count(*) FROM investigator.incidents WHERE {UNFINISHED}"  # noqa: S608
        ).fetchone()
    return int(row[0]) if row else 0


def intake_lag() -> int:
    """Messages on incidents.open the agent service has not yet taken."""
    text = kafka_exec(
        f"{KAFKA_BIN}/kafka-consumer-groups.sh --bootstrap-server {BOOTSTRAP} "
        "--describe --group agent-service"
    )
    lags = [
        p[5] for line in text.splitlines() if (p := line.split()) and p[:1] == ["agent-service"]
    ]
    return sum(int(v) for v in lags if v.isdigit())


def status_counts(pool: ConnectionPool) -> dict[str, int]:
    with pool.connection() as conn:
        found = conn.execute(
            "SELECT status, count(*) FROM investigator.incidents GROUP BY status ORDER BY status"
        ).fetchall()
    return {str(status): int(count) for status, count in found}


def reset(cfg: Config, pool: ConnectionPool, error: str = ERROR) -> int:
    """Close what is unfinished and clear the queue, budget and cache keys. Nothing is deleted."""
    with pool.connection() as conn:
        count = conn.execute(
            "UPDATE investigator.incidents SET status = 'failed', error = %s, "  # noqa: S608
            "released_at = coalesce(released_at, now()), finished_at = now() "
            f"WHERE {UNFINISHED}",
            (error,),
        ).rowcount
    store = redis.Redis.from_url(cfg.redis_url)
    keys = ["inv:queue", *store.scan_iter("inv:cache:*"), *store.scan_iter("inv:budget:*")]
    store.delete(*keys)
    return count


def start_service(pool: ConnectionPool, delay: float, budget: float) -> None:
    compose(
        "up", "-d", "--force-recreate", "--no-deps", "--wait", "agent-service",
        env=service_env(delay, budget),
    )  # fmt: skip
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        with pool.connection() as conn:
            row = conn.execute(
                "SELECT llm_backend, scripted_delay_s, scripted_cost, scripted_cache "
                "FROM investigator.service_info"
            ).fetchone()
        if row and tuple(row) == ("scripted", float(delay), "notional", True):
            return
        time.sleep(2)
    raise SystemExit("agent-service did not report the scripted settings")


class Analyst(threading.Thread):
    """Rejects every allowed proposal of this run's incidents as soon as it may be decided."""

    def __init__(self, pool: ConnectionPool, incidents: list[str]) -> None:
        super().__init__(daemon=True)
        self.pool, self.incidents, self.done = pool, incidents, threading.Event()
        self.decided = 0

    def waiting(self) -> list[tuple[str, str]]:
        with self.pool.connection() as conn:
            rows = conn.execute(
                "SELECT p.incident_id, p.proposal_id FROM investigator.proposals p "
                "JOIN investigator.incidents i ON i.incident_id = p.incident_id "
                "AND i.revision = p.revision "
                "LEFT JOIN investigator.decisions d ON d.proposal_id = p.proposal_id "
                "WHERE i.status = 'awaiting_approval' AND p.gate_allowed "
                "AND p.eval_run IS NULL AND d.proposal_id IS NULL "
                "AND p.incident_id = ANY(%s::uuid[])",
                (list(self.incidents),),
            ).fetchall()
        return [(str(i), str(p)) for i, p in rows]

    def run(self) -> None:
        store = PgStore(self.pool)
        while not self.done.wait(1.0):
            for incident, proposal in self.waiting():
                try:
                    store.add_decision(incident, proposal, "rejected", "agent-load")
                    self.decided += 1
                except ValueError:
                    pass  # decided or moved on between the read and the write


def rows_of(pool: ConnectionPool, ids: list[str]) -> list[dict[str, Any]]:
    keys = ("incident_id", "status", "degraded", "enqueued_at", "started_at", "released_at")
    with pool.connection() as conn:
        found = conn.execute(
            f"SELECT {', '.join(keys)} FROM investigator.incidents "  # noqa: S608
            "WHERE incident_id = ANY(%s::uuid[])",
            (ids,),
        ).fetchall()
    return [dict(zip(keys, r, strict=True)) for r in found]


def step_seconds(pool: ConnectionPool, ids: list[str]) -> dict[str, float]:
    """Mean seconds per node, over the runs that finished (steps are written at the end)."""
    with pool.connection() as conn:
        found = conn.execute(
            "SELECT node, avg(extract(epoch FROM ended_at - started_at)) "
            "FROM investigator.steps WHERE incident_id = ANY(%s::uuid[]) AND eval_run IS NULL "
            "GROUP BY node ORDER BY 2 DESC",
            (ids,),
        ).fetchall()
    return {str(n): round(float(v), 3) for n, v in found}


def cost_of(pool: ConnectionPool, ids: list[str]) -> float:
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT coalesce(sum(estimated_cost_usd), 0) FROM investigator.reports "
            "WHERE incident_id = ANY(%s::uuid[]) AND eval_run IS NULL",
            (ids,),
        ).fetchone()
    return float(row[0]) if row else 0.0


class Harness:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.pool = open_pool(cfg.postgres_dsn, size=4)
        self.clickhouse = _connect(cfg, cfg.clickhouse_user, cfg.clickhouse_password)
        self.producer = JsonProducer(make_producer(cfg.kafka_bootstrap, "agent-load"))

    def insert(self, rows: list[list[Any]]) -> None:
        self.clickhouse.insert("alerts_scored", rows, column_names=cases.ALERT_COLUMNS)

    def publish(self, message: dict[str, Any]) -> None:
        self.producer.send("incidents.open", message["incident_id"], message)
        if self.producer.flush(10) or self.producer.take_errors():
            raise RuntimeError("an incident was not delivered")

    def prepare(self, reset_leftovers: bool, error: str = ERROR) -> int:
        """Stop the service and clear what is left, so a run starts from nothing."""
        left = unfinished(self.pool)
        if left and not reset_leftovers:
            raise SystemExit(f"{left} incidents are not finished; use --reset-leftovers")
        for _ in range(60):
            if intake_lag() == 0:
                break
            time.sleep(1)
        compose("stop", "agent-service")
        return reset(self.cfg, self.pool, error)

    def calibrate(self) -> dict[str, Any]:
        """The notional cost of one full scripted run, which the fixed budget is taken from."""
        start_service(self.pool, 0, 1000.0)
        tag = f"calibration-{int(time.time())}"
        message, rows = load_feed.payload(load_feed.shapes()[0], tag, 0, datetime.now(UTC))
        analyst = Analyst(self.pool, [message["incident_id"]])
        analyst.start()
        self.insert(rows)
        self.publish(message)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            found = rows_of(self.pool, [message["incident_id"]])
            if found and found[0]["status"] == "done":
                break
            time.sleep(1)
        else:
            raise SystemExit("the calibration run did not finish")
        analyst.done.set()
        analyst.join()
        cost = cost_of(self.pool, [message["incident_id"]])
        budget = math.floor(cost * BUDGET_RUNS * 1_000_000) / 1_000_000
        distinct = {r: len(set(load_feed.zipf_choices(r * FEED_S // 60))) for r in RATES}
        return {
            "full_run_cost_usd": cost,
            "budget_usd_per_hour": budget,
            "budget_reason": (
                f"{BUDGET_RUNS} x the notional cost of one full scripted run: above the "
                f"{distinct[10]} distinct fingerprints a 3-minute feed at 10/min holds (each "
                f"needs a full run) and below the {distinct[50]} at 50/min, so 50/min and "
                "200/min should meet degraded mode"
            ),
            "distinct_fingerprints": {str(r): n for r, n in distinct.items()},
            "chosen_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }

    def run(self, rate: int, delay: int, budget: float, reset_count: int) -> dict[str, Any]:
        probe = require_ingestion(self.cfg)
        start_service(self.pool, delay, budget)
        conditions = stats.sample()
        tag = f"{rate}-{delay}-{int(time.time())}"
        sent_ids: list[str] = []
        analyst = Analyst(self.pool, sent_ids)
        sampler = stats.Sampler(5.0).start()
        analyst.start()
        began = datetime.now(UTC)

        def publish(message: dict[str, Any]) -> None:
            sent_ids.append(message["incident_id"])
            self.publish(message)

        sent = load_feed.feed(rate, FEED_S, tag, self.insert, publish)
        fed_s = (datetime.now(UTC) - began).total_seconds()
        deadline = time.monotonic() + OBSERVE_S
        drained = False
        while time.monotonic() < deadline:
            rows = rows_of(self.pool, sent_ids)
            busy = sum(r["status"] in ("queued", "running", "waiting_llm") for r in rows)
            if len(rows) == len(sent_ids) and not busy and not analyst.waiting():
                drained = True
                break
            time.sleep(3)
        rows = rows_of(self.pool, sent_ids)
        analyst.done.set()
        analyst.join()
        sampler.stop()
        measured = load_math.measures(rows, began=began, window=STEADY, feed_s=FEED_S)
        cost = cost_of(self.pool, sent_ids)
        elapsed = max((datetime.now(UTC) - began).total_seconds(), 1)
        released = [r["released_at"] for r in rows if r["released_at"]]
        span = (max(released) - began).total_seconds() if released else elapsed
        return {
            "rate_per_min": rate,
            "simulated_delay_s": delay,
            "started_at": began.isoformat(timespec="seconds"),
            "settings": service_env(delay, budget),
            "ingestion_check": probe,
            "leftovers_reset_before": reset_count,
            "feed_s": round(fed_s, 1),
            "published_count": len(sent),
            "drained": drained,
            "proposals_rejected_by_harness": analyst.decided,
            "notional_cost_usd": round(cost, 6),
            "notional_cost_per_hour_usd": round(cost * 3600 / max(span, FEED_S), 4),
            "crossed_a_budget_hour": began.hour != datetime.now(UTC).hour,
            **measured,
            "step_seconds": step_seconds(self.pool, sent_ids),
            "agent_service": stats.summarise(sampler.samples, SERVICE),
            "containers_at_start": conditions,
        }


def report(result: dict[str, Any]) -> str:
    runs = sorted(result["runs"], key=lambda r: (r["simulated_delay_s"], r["rate_per_min"]))
    lines = [
        "# Agent-tier load (simulated model latency)",
        "",
        "Generated by `eval/agents/run_agent_load.py` (`make agent-load "
        'ARGS="--reset-leftovers"`); do not edit by hand.',
        "",
        "**Model latency was simulated: each delay below is a parameter of the scripted backend, "
        "not a measurement of any model. Real investigations go through the exchange, answered by "
        "Claude Code subagents. Cost is notional (estimated tokens x list price).**",
        "",
        f"Cap: {CAP} active runs. Feed: {FEED_S} s at a fixed rate, then up to {OBSERVE_S} s to "
        "drain. 20 incident fingerprints, Zipf 1.1. The harness rejects every proposal at once, "
        "so no time is spent waiting for an analyst and nothing is executed. Scripted verdict "
        "cache on (its own `scripted:` keys).",
        f"Budget: ${result['calibration']['budget_usd_per_hour']:.6f} notional an hour, fixed "
        f"before the first run: {result['calibration']['budget_reason']}.",
        "",
        "## The runs",
        "",
    ]
    lines += common.table(
        [
            "Delay (simulated, s)", "Offered/min", "Published", "Investigated", "Full",
            "Cached", "Degraded", "Failed", "Investigated/min (60-180 s)", "Queue wait p50 (s)",
            "p95 (s)", "Backlog", "Drained", "Cache hit", "Degraded share",
            "Notional USD/h", "CPU mean %", "Memory max MiB",
        ],
        [
            [
                r["simulated_delay_s"], r["rate_per_min"], r["published_count"],
                r["investigated"], r["full"], r["cached"], r["degraded"], r["failed"],
                r["investigated_per_min_steady"], r["queue_wait_p50_s"], r["queue_wait_p95_s"],
                r["backlog_at_end"], "yes" if r["drained"] else "no", r["cache_hit_rate"],
                r["degraded_share"], r["notional_cost_per_hour_usd"],
                (r["agent_service"] or {}).get("cpu_mean", "-"),
                (r["agent_service"] or {}).get("mem_max_mib", "-"),
            ]
            for r in runs
        ],
    )  # fmt: skip
    lines += ["", "## Capacity (all with simulated model latency)", ""]
    for delay in DELAYS:
        chosen = [r for r in runs if r["simulated_delay_s"] == delay]
        if not chosen:
            lines.append(f"- {delay} s: not run.")
            continue
        drained = [r["rate_per_min"] for r in chosen if r["drained"]]
        best = max(r["investigated_per_min_steady"] for r in chosen)
        lines.append(
            f"- With a simulated {delay} s per model call, the tier completed at most "
            f"{best} incidents per minute in the steady window with the cap at {CAP}. Highest "
            f"offered rate that drained within the window: "
            f"{f'{max(drained)}/min' if drained else 'none'}."
        )
    lines += [
        "",
        "Completed includes cached and degraded incidents, which need no or one model call; the "
        "table gives the split. A full run makes four model calls one after another, so its delay "
        "is at least four times the parameter.",
        "",
        "## Slowest node with no simulated delay",
        "",
    ]
    zero = [r for r in runs if r["simulated_delay_s"] == 0 and r["step_seconds"]]
    lines += common.table(
        ["Offered/min", "Node: mean seconds (finished full and degraded runs)"],
        [
            [r["rate_per_min"], ", ".join(f"{n} {v}" for n, v in r["step_seconds"].items())]
            for r in zero
        ],
    )
    others = sorted({c["name"] for r in runs for c in r["containers_at_start"]} - {SERVICE})
    lines += [
        "",
        "## Compared with the scorers",
        "",
        "The scorer load test needs the trained models and has not been run.",
        "",
        "## Conditions",
        "",
        f"Other containers running on the same Docker VM: {', '.join(others)}. Their CPU and "
        "memory at the start of each run are in `load_result.json`.",
        f"Unfinished incidents closed as `failed` before the first run: "
        f"{result['leftovers_reset']}. ClickHouse ingestion was checked before every run.",
    ]
    if notes := [*result.get("notes", []), *backlog_note(runs)]:
        lines += ["", "## What happened during these runs", "", *(f"- {note}" for note in notes)]
    return "\n".join(lines) + "\n"


def backlog_note(runs: Sequence[Mapping[str, Any]]) -> list[str]:
    """What became of the incidents a run could not finish, counted from the runs themselves."""
    carried = [
        f"{run['backlog_at_end']} before the {after['rate_per_min']}/min, "
        f"{after['simulated_delay_s']} s run"
        for run, after in itertools.pairwise(runs)
        if run["backlog_at_end"]
    ]
    text = []
    if carried:
        text.append(
            "A run that does not drain leaves a backlog, which the harness closes as `failed` "
            f"before the next run: {', '.join(carried)}."
        )
    if runs and runs[-1]["backlog_at_end"]:
        text.append(f"The last run ended with {runs[-1]['backlog_at_end']} unfinished incidents.")
    return [" ".join(text)] if text else []


def save(result: dict[str, Any]) -> None:
    common.write_json(RESULT, result)
    REPORT.write_text(report(result), encoding="utf-8", newline="\n")


def reset_only() -> int:
    harness = Harness(common.config())
    try:
        print(f"incidents before: {status_counts(harness.pool)}")
        closed = harness.prepare(True, RESET_ONLY_ERROR)
        print(f"closed {closed} unfinished incidents as failed; agent-service is stopped")
        print(f"incidents after: {status_counts(harness.pool)}")
    finally:
        harness.pool.close()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the agent-tier load test.")
    parser.add_argument("--reset-leftovers", action="store_true")
    parser.add_argument("--rates", type=int, nargs="+", default=list(RATES))
    parser.add_argument("--delays", type=int, nargs="+", default=list(DELAYS))
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument("--reset-only", action="store_true")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)  # type: ignore[union-attr]
    if args.reset_only:
        return reset_only()
    result: dict[str, Any] = common.read_json(RESULT) or {
        "runs": [],
        "calibration": None,
        "leftovers_reset": 0,
    }
    if args.report_only:
        save(result)
        return 0
    harness = Harness(common.config())
    try:
        calibration: dict[str, Any] | None = result["calibration"]
        if calibration is None:
            result["leftovers_reset"] = harness.prepare(args.reset_leftovers)
            print(f"reset {result['leftovers_reset']} unfinished incidents")
            require_ingestion(harness.cfg)
            calibration = result["calibration"] = harness.calibrate()
            common.write_json(RESULT, result)  # the budget is on record before the first run
            print(calibration["budget_reason"])
        budget = calibration["budget_usd_per_hour"]
        done = {(r["rate_per_min"], r["simulated_delay_s"]) for r in result["runs"]}
        for delay in args.delays:
            for rate in args.rates:
                if (rate, delay) in done:
                    continue
                count = harness.prepare(args.reset_leftovers or bool(result["runs"]))
                print(f"run {rate}/min, delay {delay} s")
                run = harness.run(rate, delay, budget, count)
                result["runs"].append(run)
                save(result)
                print(
                    f"  investigated {run['investigated']}/{run['published_count']}, "
                    f"drained={run['drained']}"
                )
    finally:
        harness.pool.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
