"""The scorer load ladders (`make load`, docs/adr/0039).

  make load ARGS="--path flows"          # 500, 1000, 2000, 5000 offered events/s
  make load ARGS="--path logs"
  make load ARGS="--smoke"               # one short step with stand-in models: a harness check

Needs `make up PROFILE=core,ml,app,ops` with the scorers running and the data downloaded. Each
step waits for the consumer backlog to drain, runs one replayer at a fixed cap, warms up, then
measures. A full ladder needs the trained models and refuses stand-ins (`dryrun-*`).
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from confluent_kafka import TIMESTAMP_CREATE_TIME, Consumer, TopicPartition
from investigator.clickhouse import _connect
from investigator.config import Config

from eval import groups, stats
from eval.agents import common
from eval.load import load_math
from eval.probe import require_ingestion
from scripts.topics import BOOTSTRAP, KAFKA_BIN, kafka_exec

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RESULTS = HERE / "results"
SMOKE = HERE / "smoke"
RATES = (500, 1000, 2000, 5000)
FLOW_DAYS = ("tuesday", "wednesday", "thursday", "friday")
WARMUP_S, MEASURE_S = 60, 180
SAMPLE_S = 5.0
REPLAYER_PORT = 9101
SPEED = 100_000  # far faster than real time, so the events-per-second cap is what binds
PATHS: dict[str, dict[str, Any]] = {
    "flows": {
        "scorer": "flow",
        "port": 9102,
        "group": "flow-scorer",
        "topic": "raw.flows",
        "table": "raw_flows",
        "args": [
            "--flows",
            *(f"data/raw/cicids2017/{d}.csv" for d in FLOW_DAYS),
            "--flow-start", "2017-07-04T12:00:00Z", "--duration", "96h",
        ],
    },
    "logs": {
        "scorer": "log",
        "port": 9103,
        "group": "log-scorer",
        "topic": "raw.logs",
        "table": "raw_logs",
        "args": [
            "--bgl", "data/raw/loghub/bgl/BGL.log", "--ssh", "data/raw/loghub/ssh/SSH.log",
            "--log-start", "2005-06-04T00:00:00Z", "--ssh-start", "2017-12-10T00:00:00Z",
            "--duration", "5000h",
        ],
    },
}  # fmt: skip
GROUPS = ("correlator", "clickhouse-raw-flows", "clickhouse-raw-logs", "clickhouse-alerts-scored")
CONTAINER = "sentinelstream-{}-1"
STANDIN_BANNER = "**Stand-in models: not representative, not a result**"


def metrics_page(port: int) -> str:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5) as response:
        text: str = response.read().decode()
    return text


def group_lags() -> dict[str, int]:
    text = kafka_exec(
        f"{KAFKA_BIN}/kafka-consumer-groups.sh --bootstrap-server {BOOTSTRAP} "
        "--describe --all-groups"
    )
    return groups.parse_lag(text)


def command(*args: str) -> str:
    return subprocess.run(
        list(args), capture_output=True, text=True, encoding="utf-8", check=True, cwd=ROOT
    ).stdout.strip()


def model_versions(port: int) -> list[str]:
    found = []
    for line in metrics_page(port).splitlines():
        if line.startswith("model_info{") and line.endswith(" 1.0"):
            labels = dict(
                part.split("=", 1) for part in line[11 : line.index("}")].split(",") if "=" in part
            )
            found.append(f"{labels['model'].strip(chr(34))}@{labels['version'].strip(chr(34))}")
    return sorted(found)


def conditions(path: str) -> dict[str, Any]:
    spec = PATHS[path]
    info = json.loads(command("docker", "info", "--format", "{{json .}}"))
    env = command(
        "docker", "compose", "--profile", "app", "exec", "-T", f"{spec['scorer']}-scorer", "env"
    )
    settings = dict(
        line.split("=", 1)
        for line in env.splitlines()
        if line.split("=")[0].endswith("_MODEL")
        or line.startswith(("ORT_", "SHAP_", "BATCH", "MAX_BATCH", "MODEL_ALIAS"))
    )
    topics = json.loads((ROOT / "infra/kafka/topics.json").read_text(encoding="utf-8"))["topics"]
    return {
        "cpu": platform.processor(),
        "logical_cores_host": os.cpu_count(),
        "docker_cpus": info["NCPU"],
        "docker_memory_mib": round(info["MemTotal"] / 1024**2),
        "docker_version": info["ServerVersion"],
        "scorer_settings": settings,
        "model_versions": model_versions(spec["port"]),
        "partitions": {t["name"]: t["partitions"] for t in topics if t["name"] in
                       (spec["topic"], "alerts.scored")},
        "git_commit": command("git", "rev-parse", "--short", "HEAD"),
        "git_dirty": bool(command("git", "status", "--porcelain")),
        "containers": stats.sample(),
    }  # fmt: skip


class AlertTimes(threading.Thread):
    """When each alert reached Kafka: record timestamp by source event id."""

    def __init__(self, cfg: Config) -> None:
        super().__init__(daemon=True)
        self.times: dict[str, float] = {}
        self.stop_reading = threading.Event()
        self.consumer = Consumer(
            {
                "bootstrap.servers": cfg.kafka_bootstrap,
                "group.id": f"load-latency-{int(time.time())}",
                "auto.offset.reset": "latest",
                "enable.auto.commit": False,
            }
        )
        self.consumer.subscribe(["alerts.scored"])

    def run(self) -> None:
        while not self.stop_reading.is_set():
            message = self.consumer.poll(0.5)
            if message is None or message.error():
                continue
            value = message.value()
            kind, stamp = message.timestamp()
            if value is None or not kind:
                continue
            event = json.loads(value).get("source_event_id")
            if event:
                self.times[str(event)] = stamp / 1000
        self.consumer.close()


def send_times(
    consumer: Any, topic: str, partitions: int, wanted: set[str], window: tuple[float, float]
) -> dict[str, float]:
    """Raw event id -> send time, for the wanted events sent inside the window.

    The send time is the raw record's CreateTime, which the replayer's producer sets as the rate
    cap releases the event. The `ts` inside the message is the scheduled replay time, which falls
    far behind the send time when the cap binds.
    """
    low, high = (int(edge * 1000) for edge in window)
    starts = consumer.offsets_for_times(
        [TopicPartition(topic, p, low) for p in range(partitions)], timeout=30
    )
    ends: dict[int, int] = {}
    reading = []
    for start in starts:
        if start.offset < 0:  # nothing was sent to this partition since the window opened
            continue
        _, end = consumer.get_watermark_offsets(TopicPartition(topic, start.partition), timeout=30)
        ends[start.partition] = end
        reading.append(start)
    consumer.assign(reading)
    sent: dict[str, float] = {}
    while ends and len(sent) < len(wanted):
        batch = consumer.consume(1000, timeout=30)
        if not batch:
            raise RuntimeError(f"reading {topic} stalled with partitions {sorted(ends)} unread")
        for message in batch:
            if message.error():
                raise RuntimeError(f"reading {topic} failed: {message.error()}")
            partition = message.partition()
            if partition not in ends:
                continue
            kind, stamp = message.timestamp()
            if kind != TIMESTAMP_CREATE_TIME:
                raise RuntimeError(f"{topic} records carry no CreateTime: not a send time")
            if stamp < high:
                event = str(json.loads(message.value())["event_id"])
                if event in wanted:
                    sent[event] = stamp / 1000
            if stamp >= high or message.offset() >= ends[partition] - 1:
                del ends[partition]
    return sent


def raw_send_times(
    cfg: Config, topic: str, wanted: set[str], window: tuple[float, float]
) -> dict[str, float]:
    """`send_times` with a throwaway consumer, run after a step so it costs the step nothing."""
    consumer = Consumer(
        {
            "bootstrap.servers": cfg.kafka_bootstrap,
            "group.id": f"load-send-times-{int(time.time())}",
            "enable.auto.commit": False,
        }
    )
    try:
        partitions = len(consumer.list_topics(topic, timeout=30).topics[topic].partitions)
        return send_times(consumer, topic, partitions, wanted, window)
    finally:
        consumer.close()


def clickhouse_times(cfg: Config, ids: list[str]) -> dict[str, float]:
    """Source event id -> time its alert was stored."""
    client = _connect(cfg, cfg.clickhouse_user, cfg.clickhouse_password)
    stored: dict[str, float] = {}
    try:
        for start in range(0, len(ids), 5000):
            chunk = ids[start : start + 5000]
            for event, moment in client.query(
                "SELECT source_event_id, toUnixTimestamp64Milli(ingested_at) FROM alerts_scored "
                "WHERE source_event_id IN {ids:Array(UUID)}",
                parameters={"ids": chunk},
            ).result_rows:
                stored[str(event)] = moment / 1000
    finally:
        client.close()
    return stored


def step(
    cfg: Config, path: str, offered: int, warmup: int, measure: int, log: Path
) -> dict[str, Any]:
    spec = PATHS[path]
    # Backlog from earlier work would be processed during the step and counted against it.
    # The probe comes second: behind a long alert backlog it would time out.
    raw_group = f"clickhouse-{spec['table'].replace('_', '-')}"
    needed = tuple(dict.fromkeys((spec["group"], raw_group, *GROUPS)))
    drain = load_math.wait_for_drain(groups.read_groups, needed)
    if drain["not_consuming"]:
        raise SystemExit("\n".join(drain["not_consuming"]))
    if drain["timed_out"]:
        print(f"  {backlog_text(drain)}")
    probe = require_ingestion(cfg)
    alerts = AlertTimes(cfg)
    alerts.start()
    sampler = stats.Sampler(SAMPLE_S)
    with log.open("w", encoding="utf-8") as handle:
        replayer = subprocess.Popen(
            [
                sys.executable, "-m", "replayer.cli", *spec["args"],
                *("--speed", str(SPEED), "--eps-cap", str(offered), "--jitter", "0"),
                *("--metrics-port", str(REPLAYER_PORT)),
            ],
            cwd=ROOT,
            stdout=handle,
            stderr=subprocess.STDOUT,
        )  # fmt: skip
    samples: list[dict[str, Any]] = []
    try:
        time.sleep(warmup)
        if replayer.poll() is not None:
            raise RuntimeError(f"the replayer stopped during the warm-up; see {log}")
        began_wall = time.time()
        began = time.monotonic()
        sampler.start()
        while True:
            now = time.monotonic() - began
            sent = load_math.metric_total(
                metrics_page(REPLAYER_PORT), "produced_total", topic=spec["topic"]
            )
            processed = load_math.metric_total(
                metrics_page(spec["port"]), "scorer_events_total", scorer=spec["scorer"]
            )
            lags = group_lags()
            samples.append({"t": round(now, 2), "sent": sent, "processed": processed, "lag": lags})
            if now >= measure:
                break
            time.sleep(max(0.0, SAMPLE_S - (time.monotonic() - began - now)))
        ended_wall = time.time()
    finally:
        sampler.stop()
        replayer.terminate()
        try:
            replayer.wait(timeout=30)
        except subprocess.TimeoutExpired:
            replayer.kill()
    time.sleep(10)  # the last alerts arrive and ClickHouse flushes them
    alerts.stop_reading.set()
    alerts.join(timeout=15)
    window = (began_wall, ended_wall)
    stored = clickhouse_times(cfg, sorted(alerts.times))
    raw = raw_send_times(cfg, spec["topic"], set(alerts.times), window)
    first, last = samples[0], samples[-1]
    lag_points = [(s["t"], float(s["lag"].get(spec["group"], 0))) for s in samples]
    slope = load_math.lag_slope(lag_points)
    processed_rate = load_math.rate(
        (first["t"], first["processed"]), (last["t"], last["processed"])
    )
    sent_rate = load_math.rate((first["t"], first["sent"]), (last["t"], last["sent"]))
    return {
        "offered_eps": offered,
        "drain": drain,
        "sent_eps": round(sent_rate, 1),
        "offered_reached": sent_rate >= 0.98 * offered,
        "processed_eps": round(processed_rate, 1),
        "lag_start": lag_points[0][1],
        "lag_end": lag_points[-1][1],
        "lag_slope_per_s": round(slope, 2),
        "sustained": load_math.sustained(offered, processed_rate, slope),
        "latency_to_kafka": load_math.summary(load_math.latencies(alerts.times, raw, window)),
        "latency_to_clickhouse": load_math.summary(load_math.latencies(stored, raw, window)),
        "max_lag_by_group": {
            g: max(s["lag"].get(g, 0) for s in samples) for g in (spec["group"], *GROUPS)
        },
        "containers": {
            name: stats.summarise(sampler.samples, CONTAINER.format(name))
            for name in (f"{spec['scorer']}-scorer", "kafka", "clickhouse", "correlator", "redis")
        },
        "warmup_s": warmup,
        "measure_s": measure,
        "ingestion_check": probe,
    }


def table_of(result: dict[str, Any]) -> list[str]:
    rows = [
        [
            s["offered_eps"], s["sent_eps"], s["processed_eps"], s["lag_start"], s["lag_end"],
            s["lag_slope_per_s"], s["latency_to_kafka"]["p95_s"],
            s["latency_to_clickhouse"]["p95_s"], "yes" if s["sustained"] else "no",
        ]
        for s in result["steps"]
    ]  # fmt: skip
    return common.table(
        ["Offered/s", "Sent/s", "Processed/s", "Lag start", "Lag end", "Lag slope/s",
         "p95 to Kafka (s)", "p95 to ClickHouse (s)", "Sustained"],
        rows,
    )  # fmt: skip


def backlog_text(drain: dict[str, Any]) -> str:
    behind = ", ".join(f"`{g}` {n}" for g, n in drain["lag"].items() if n > drain["threshold"])
    return (
        f"Started with leftover backlog after waiting {drain['waited_s']:.0f} s "
        f"(messages behind: {behind})"
    )


def drain_notes(result: dict[str, Any]) -> list[str]:
    """One line per step: how long it waited for backlog, and whether any was left."""
    lines = []
    for s in result["steps"]:
        drain = s["drain"]
        text = (
            f"**{backlog_text(drain)}. Its figures include that work.**"
            if drain["timed_out"]
            else f"Backlog drained before the step (waited {drain['waited_s']:.0f} s)."
        )
        lines += [f"- {s['offered_eps']}/s: {text}"]
    return [*lines, ""]


def missing_latency(result: dict[str, Any]) -> list[str]:
    """Say why a latency column is empty, so it is not read as a pass."""
    lines = []
    for s in result["steps"]:
        if not s["latency_to_kafka"]["count"]:
            group = PATHS[result["path"]]["group"]
            lines += [
                f"**No latencies at {s['offered_eps']}/s: no alert matched a raw event sent inside "
                f"the window.** The `{group}` group's lag reached "
                f"{s['max_lag_by_group'].get(group, 0)} messages.",
                "",
            ]
    return lines


def write_smoke(result: dict[str, Any]) -> None:
    SMOKE.mkdir(parents=True, exist_ok=True)
    common.write_json(SMOKE / "result.json", result)
    conditions_ = {k: v for k, v in result["conditions"].items() if k != "containers"}
    lines = [
        "# Load harness smoke run",
        "",
        STANDIN_BANNER,
        "",
        "This only shows that the harness runs end to end. Quote nothing from it. Command: "
        '`make load ARGS="--smoke"`.',
        "",
        *table_of(result),
        "",
        *drain_notes(result),
        *missing_latency(result),
        "Conditions:",
        "",
        "```json",
        json.dumps(conditions_, indent=2),
        "```",
    ]
    (SMOKE / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the scorer load test.")
    parser.add_argument("--path", choices=sorted(PATHS), default="flows")
    parser.add_argument("--rates", type=int, nargs="+", default=list(RATES))
    parser.add_argument("--warmup", type=int, default=WARMUP_S)
    parser.add_argument("--measure", type=int, default=MEASURE_S)
    parser.add_argument("--smoke", action="store_true", help="flows, 500/s, 30 s + 60 s")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)  # type: ignore[union-attr]
    if args.smoke:
        args.path, args.rates, args.warmup, args.measure = "flows", [500], 30, 60
    cfg = common.config()
    seen = conditions(args.path)
    stand_in = any(m.startswith("dryrun-") for m in seen["model_versions"])
    if stand_in and not args.smoke:
        raise SystemExit("stand-in models are served; a ladder needs the trained ones (or --smoke)")
    out_dir = SMOKE if args.smoke else RESULTS
    out_dir.mkdir(parents=True, exist_ok=True)
    started = datetime.now(UTC)
    result: dict[str, Any] = {
        "path": args.path,
        "smoke": args.smoke,
        "stand_in_models": stand_in,
        "started_at": started.isoformat(timespec="seconds"),
        "conditions": seen,
        "steps": [],
    }
    for offered in args.rates:
        print(f"{args.path}: {offered} events/s")
        log = cfg.exchange_dir.parent / f"replayer_{args.path}_{offered}.log"
        result["steps"].append(step(cfg, args.path, offered, args.warmup, args.measure, log))
        if args.smoke:
            write_smoke(result)
        else:
            stamp = started.strftime("%Y%m%dT%H%M%S")
            common.write_json(out_dir / f"{args.path}-{stamp}.json", result)
    print("\n".join([*table_of(result), "", *drain_notes(result)]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
