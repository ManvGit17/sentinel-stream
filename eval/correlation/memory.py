"""Measure the correlator's memory under a long attack (`make correlator-memory`, ADR 0017).

  make correlator-memory ARGS="--fresh --label before"   # start a new report
  make correlator-memory ARGS="--label after"            # add a run to it

Needs `make up PROFILE=core,ml,app` with `agents` and `ui` down: the run opens many synthetic
incidents. It recreates the correlator, then every 2 s reads the container's cgroup memory and the
JVM metrics on port 9104 through these stages: idle; the scripted scenario; one hour of each
dataset replayed; 60,000 synthetic alerts from 4 sources against 1 host; and a quiet stretch in
which the sessions close. It writes memory.json and memory.md.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from confluent_kafka import Consumer, TopicPartition
from sentinel_common.contracts import validator
from sentinel_common.kafka.producer import JsonProducer, make_producer

from eval.correlation.scenario import Step, make_alert
from eval.groups import read_groups
from eval.load import load_math

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RESULT = HERE / "memory.json"
REPORT = HERE / "memory.md"
CONTAINER = "sentinelstream-correlator-1"
METRICS_URL = "http://127.0.0.1:9104/metrics"
BOOTSTRAP = "localhost:9094"
SAMPLE_S = 2.0
SERIES_EVERY_S = 30.0
IDLE_S = 60.0
QUIET_S = 8 * 60.0
ATTACK_ALERTS = 60_000
ATTACK_PER_S = 120.0
ATTACK_SOURCES = 4
INCIDENT_PARTITIONS = 3
MESSAGE_LIMIT_BYTES = 1_000_000  # below Kafka's default record limit of about 1 MiB
GROUPS = ("flow-scorer", "log-scorer", "correlator")
DRAIN_TIMEOUT_S = 600.0
STEP_MIB = 64
MIN_HEAP_MIB = 256
MIB = 1024 * 1024

_SAMPLE = re.compile(r"^(?P<name>[a-zA-Z_:][\w:]*)(\{(?P<labels>.*)\})?\s+(?P<value>\S+)")
_LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')
# Pool names differ by collector: G1 has "G1 Old Gen", the serial collector "Tenured Gen".
_OLD = ("Old Gen", "Tenured")


class MissingMetrics(RuntimeError):
    """The correlator does not publish what this script needs."""


@dataclass(frozen=True)
class Jvm:
    heap_used: float
    heap_committed: float
    old_used: float
    nonheap_used: float
    direct: float
    live_data: float  # 0 until a collection of the old generation has happened
    gc_pause_s: float
    major_gcs: float
    evicted: float
    merges: float


def parse_metrics(text: str) -> Jvm:
    found: dict[str, list[tuple[dict[str, str], float]]] = {}
    for line in text.splitlines():
        if line.startswith("#") or not (match := _SAMPLE.match(line)):
            continue
        labels = dict(_LABEL.findall(match["labels"] or ""))
        found.setdefault(match["name"], []).append((labels, float(match["value"])))

    def total(name: str, **where: str) -> float:
        return sum(
            value
            for labels, value in found.get(name, [])
            if all(labels.get(k) == v for k, v in where.items())
        )

    needed = ("jvm_memory_used_bytes", "jvm_memory_committed_bytes", "jvm_gc_live_data_size_bytes")
    if missing := [name for name in needed if name not in found]:
        raise MissingMetrics(f"not in the metrics: {', '.join(missing)}")
    pauses = found.get("jvm_gc_pause_seconds_count", [])
    return Jvm(
        heap_used=total("jvm_memory_used_bytes", area="heap"),
        heap_committed=total("jvm_memory_committed_bytes", area="heap"),
        old_used=sum(
            value
            for labels, value in found["jvm_memory_used_bytes"]
            if any(pool in labels.get("id", "") for pool in _OLD)
        ),
        nonheap_used=total("jvm_memory_used_bytes", area="nonheap"),
        direct=total("jvm_buffer_memory_used_bytes", id="direct"),
        live_data=total("jvm_gc_live_data_size_bytes"),
        gc_pause_s=total("jvm_gc_pause_seconds_sum"),
        major_gcs=sum(v for labels, v in pauses if "major" in labels.get("action", "")),
        evicted=total("correlator_evicted_incidents_total"),
        merges=total("correlator_merges_total"),
    )


@dataclass(frozen=True)
class Sample:
    at: float  # seconds since the run started
    current: int  # cgroup memory.current
    peak: int  # cgroup memory.peak, since the container started
    jvm: Jvm


def parse_cgroup(text: str) -> tuple[int, int]:
    """(memory.current, memory.peak) from `cat` of the two files."""
    current, peak = (int(value) for value in text.split())
    return current, peak


def summarise(name: str, samples: Sequence[Sample]) -> dict[str, Any]:
    """One stage: what was highest, what the old generation fell to, and the share spent pausing."""
    first, last = samples[0], samples[-1]
    seconds = last.at - first.at
    pause = last.jvm.gc_pause_s - first.jvm.gc_pause_s
    return {
        "stage": name,
        "seconds": round(seconds),
        "max_current_bytes": max(s.current for s in samples),
        "peak_so_far_bytes": last.peak,
        "max_heap_used_bytes": int(max(s.jvm.heap_used for s in samples)),
        "max_heap_committed_bytes": int(max(s.jvm.heap_committed for s in samples)),
        "min_old_used_bytes": int(min(s.jvm.old_used for s in samples)),
        "max_old_used_bytes": int(max(s.jvm.old_used for s in samples)),
        "max_live_data_bytes": int(max(s.jvm.live_data for s in samples)),
        "max_nonheap_bytes": int(max(s.jvm.nonheap_used for s in samples)),
        "max_direct_bytes": int(max(s.jvm.direct for s in samples)),
        "major_gcs": int(last.jvm.major_gcs - first.jvm.major_gcs),
        "gc_pause_s": round(pause, 3),
        "gc_pause_share": round(pause / seconds, 4) if seconds > 0 else 0.0,
    }


def live_data_bytes(stages: Sequence[Mapping[str, Any]]) -> tuple[int, str]:
    """The most that survived a full collection; without one, the old generation at its lowest."""
    if measured := max(int(s["max_live_data_bytes"]) for s in stages):
        return measured, "jvm_gc_live_data_size_bytes after an old-generation collection"
    last = stages[-1]
    return (
        int(last["min_old_used_bytes"]),
        f"no old-generation collection; lowest old-generation use in the {last['stage']} stage",
    )


def round_up_mib(amount: float) -> int:
    return math.ceil(amount / MIB / STEP_MIB) * STEP_MIB


def heap_mib(live_bytes: int) -> int:
    """-Xmx: twice the live data, rounded up, and at least 256 MiB (ADR 0017)."""
    return max(MIN_HEAP_MIB, round_up_mib(2 * live_bytes))


def limit_mib(peak_bytes: int) -> int:
    """The container limit: the measured peak plus 25%, rounded up."""
    return round_up_mib(1.25 * peak_bytes)


# ---- the running system


def run(args: Sequence[str]) -> str:
    result = subprocess.run(
        list(args), cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False
    )
    if result.returncode != 0:
        raise SystemExit(f"{' '.join(args[:4])} failed: {result.stderr.strip()[-600:]}")
    return result.stdout


def inspect() -> dict[str, Any]:
    found = json.loads(run(["docker", "inspect", CONTAINER]))[0]
    env = dict(item.partition("=")[::2] for item in found["Config"]["Env"])
    return {
        "started_at": found["State"]["StartedAt"],
        "restarts": found["RestartCount"],
        "oom_killed": found["State"]["OOMKilled"],
        "status": found["State"]["Status"],
        "limit_bytes": found["HostConfig"]["Memory"],
        "java_options": env.get("JAVA_TOOL_OPTIONS", ""),
    }


def read_sample(started: float) -> Sample:
    cgroup = run(
        [
            *("docker", "exec", CONTAINER, "cat"),
            *("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory.peak"),
        ]
    )
    with urllib.request.urlopen(METRICS_URL, timeout=10) as response:
        jvm = parse_metrics(response.read().decode("utf-8"))
    current, peak = parse_cgroup(cgroup)
    return Sample(time.monotonic() - started, current, peak, jvm)


class Sampler:
    """Reads the container every SAMPLE_S in a thread; each sample belongs to the current stage."""

    def __init__(self, take: Callable[[float], Sample] = read_sample) -> None:
        self._take = take
        self._started = time.monotonic()
        self._stage = ""
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.samples: dict[str, list[Sample]] = {}
        self.errors = 0
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self) -> None:
        while not self._stop.is_set():
            began = time.monotonic()
            try:
                self.one()
            except (OSError, SystemExit, MissingMetrics):
                self.errors += 1  # a sample lost; the stage check below fails if all are
            self._stop.wait(max(0.0, SAMPLE_S - (time.monotonic() - began)))

    def one(self) -> None:
        sample = self._take(self._started)
        with self._lock:
            if self._stage:
                self.samples[self._stage].append(sample)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=30)

    @contextmanager
    def stage(self, name: str) -> Any:
        print(f"[{time.monotonic() - self._started:6.0f} s] {name} ...", flush=True)
        with self._lock:
            self._stage = name
            self.samples[name] = []
        self.one()
        yield
        self.one()
        with self._lock:
            self._stage = ""
        summary = summarise(name, self.samples[name])
        print(
            f"    peak so far {summary['peak_so_far_bytes'] / MIB:.0f} MiB, heap used up to "
            f"{summary['max_heap_used_bytes'] / MIB:.0f} MiB, live data "
            f"{summary['max_live_data_bytes'] / MIB:.0f} MiB, GC pauses "
            f"{summary['gc_pause_share']:.1%}",
            flush=True,
        )


def drain() -> dict[str, Any]:
    return load_math.wait_for_drain(read_groups, GROUPS, threshold=0, timeout=DRAIN_TIMEOUT_S)


def scenario(folder: Path) -> None:
    run(
        [
            *(sys.executable, "-m", "eval.correlation.scenario"),
            *("--out", str(folder / "scenario_run.json")),
        ]
    )


def replay(folder: Path) -> None:
    # The Makefile's own arguments; SUMMARY elsewhere, so the tracked ingest record stays.
    summary = (folder / "replay_summary.json").as_posix()
    # ARGS= keeps the arguments of an outer `make correlator-memory` away from the replayer.
    run(["make", "replay-hour", f"SUMMARY={summary}", "ARGS="])
    drain()


def long_attack() -> None:
    octet = random.randint(1, 254)  # noqa: S311  (an address, not a secret)
    sources = [f"198.18.{octet}.{100 + i}" for i in range(ATTACK_SOURCES)]
    host = f"198.19.{octet}.100"
    producer = JsonProducer(make_producer(BOOTSTRAP, "correlator-memory"))
    check = validator("alerts.scored")
    began = time.monotonic()
    for i in range(ATTACK_ALERTS):
        wait = i / ATTACK_PER_S - (time.monotonic() - began)
        if wait > 0:
            time.sleep(wait)
        source = sources[i % ATTACK_SOURCES]
        step = Step(i / ATTACK_PER_S, f"attack-{i}", "attack", source, host, "SSH-Patator")
        alert = make_alert(step, str(uuid.uuid4()), datetime.now(UTC))
        if i % 1000 == 0:
            check.validate(alert)
        producer.send("alerts.scored", source, alert)
    if producer.flush(60) or producer.take_errors():
        raise SystemExit("not every alert of the long attack was delivered")
    drain()


def check_incidents(since_ms: int) -> dict[str, Any]:
    """Every incidents.open message written during the run against the contract and size limits."""
    consumer = Consumer(
        {
            "bootstrap.servers": BOOTSTRAP,
            "group.id": f"correlator-memory-{uuid.uuid4().hex[:8]}",
            "enable.auto.commit": False,
        }
    )
    check = validator("incidents.open")
    result = {"messages": 0, "invalid": 0, "max_bytes": 0, "max_alert_count": 0, "max_alert_ids": 0}
    try:
        wanted = [TopicPartition("incidents.open", p, since_ms) for p in range(INCIDENT_PARTITIONS)]
        starts = consumer.offsets_for_times(wanted, timeout=15)
        ends = {
            p: consumer.get_watermark_offsets(TopicPartition("incidents.open", p), timeout=15)[1]
            for p in range(INCIDENT_PARTITIONS)
        }
        left = {s.partition for s in starts if 0 <= s.offset < ends[s.partition]}
        consumer.assign([s for s in starts if s.partition in left])
        quiet = time.monotonic()
        while left and time.monotonic() - quiet < 15:
            message = consumer.poll(1.0)
            if message is None or message.error():
                # The last offsets can be transaction markers, which are never delivered.
                left = {
                    tp.partition
                    for tp in consumer.position(consumer.assignment())
                    if tp.offset < ends[tp.partition]
                }
                continue
            quiet = time.monotonic()
            raw = message.value() or b""
            body = json.loads(raw)
            result["messages"] += 1
            result["invalid"] += 1 if list(check.iter_errors(body)) else 0
            result["max_bytes"] = max(result["max_bytes"], len(raw))
            result["max_alert_count"] = max(result["max_alert_count"], body["alert_count"])
            result["max_alert_ids"] = max(result["max_alert_ids"], len(body["alert_ids"]))
    finally:
        consumer.close()
    return result


def require_quiet_profiles() -> None:
    running = run(["docker", "compose", "--profile", "*", "ps", "--services"]).split()
    if clash := sorted({"agent-service", "gateway", "console"} & set(running)):
        raise SystemExit(f"stop these first, the run opens many incidents: {', '.join(clash)}")
    if missing := sorted({"kafka", "flow-scorer", "log-scorer", "correlator"} - set(running)):
        raise SystemExit(f"not running: {', '.join(missing)}; run `make up PROFILE=core,ml,app`")


def measure(label: str) -> dict[str, Any]:
    require_quiet_profiles()
    print("recreating the correlator ...", flush=True)
    run(
        [
            *("docker", "compose", "--profile", "app", "up", "-d", "--no-deps"),
            *("--force-recreate", "--wait", "--wait-timeout", "240", "correlator"),
        ]
    )
    before = inspect()
    started_at = datetime.now(UTC)
    sampler = Sampler()
    sampler.one()  # fails at once if the metrics or the cgroup files are not there
    sampler.start()
    try:
        with tempfile.TemporaryDirectory() as folder:
            with sampler.stage("idle"):
                time.sleep(IDLE_S)
            with sampler.stage("scenario"):
                scenario(Path(folder))
            with sampler.stage("replay"):
                replay(Path(folder))
            with sampler.stage("long attack"):
                long_attack()
            with sampler.stage("quiet"):
                time.sleep(QUIET_S)
    finally:
        sampler.close()
    drained = drain()
    after = inspect()
    stages = [summarise(name, samples) for name, samples in sampler.samples.items()]
    every = [s for samples in sampler.samples.values() for s in samples]
    series: list[dict[str, int]] = []
    for sample in every:
        if not series or sample.at - series[-1]["at_s"] >= SERIES_EVERY_S:
            series.append(
                {
                    "at_s": round(sample.at),
                    "current_bytes": sample.current,
                    "old_used_bytes": int(sample.jvm.old_used),
                    "live_data_bytes": int(sample.jvm.live_data),
                }
            )
    live, how = live_data_bytes(stages)
    peak = every[-1].peak
    scenario_stage = next(s for s in stages if s["stage"] == "scenario")
    return {
        "label": label,
        "started_at": started_at.isoformat(timespec="seconds"),
        "command": "make correlator-memory",
        "java_options": before["java_options"],
        "limit_bytes": before["limit_bytes"],
        "stages": stages,
        "series": series,
        "live_data_bytes": live,
        "live_data_from": how,
        "peak_bytes": peak,
        "peak_after_scenario_bytes": scenario_stage["peak_so_far_bytes"],
        "evicted_incidents": int(every[-1].jvm.evicted),
        "merges": int(every[-1].jvm.merges),
        "lost_samples": sampler.errors,
        "lag_at_end": drained["lag"],
        "drained": not drained["timed_out"],
        "restarted": after["restarts"] != before["restarts"]
        or after["started_at"] != before["started_at"],
        "oom_killed": after["oom_killed"],
        "incidents": check_incidents(int(started_at.timestamp() * 1000)),
        "derived": {
            "heap_mib": heap_mib(live),
            "limit_mib": limit_mib(peak),
            "request_mib": round_up_mib(scenario_stage["peak_so_far_bytes"]),
        },
    }


def mib(amount: float) -> str:
    return f"{amount / MIB:,.0f}"


def render(runs: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        "# The correlator's memory",
        "",
        "Generated by `eval/correlation/memory.py` (`make correlator-memory`); do not edit by "
        "hand.",
        "Each run recreates the correlator and drives it through five stages with `core`, `ml` and "
        "`app` up and the scorers on **stand-in models**. The long attack is 60,000 synthetic "
        "alerts at 120 a second from 4 sources against 1 host, past the cap of 50,000 retained "
        "alerts (ADR 0019). Peaks are the container's cgroup `memory.peak`, which counts from the "
        "container's start and includes the file cache the cgroup holds. The recreated correlator "
        "first restores its state from the changelogs, so a run also carries what the last 2 hours "
        "left there, an earlier run's long attack included.",
        "",
        "Live data is what survived the last collection of the old generation, so it can date "
        "from an earlier stage; the old generation's size at the end is given beside it. The heap "
        "rule is twice the live data, rounded up to 64 MiB, at least 256 MiB; the limit rule is "
        "the peak plus 25%, rounded up to 64 MiB (ADR 0017).",
        "",
    ]
    for r in runs:
        derived = r["derived"]
        incidents = r["incidents"]
        lines += [
            f"## Run: {r['label']}",
            "",
            f"- Started {r['started_at']} (`{r['command']}`)",
            f"- JVM options `{r['java_options']}`; container limit {mib(r['limit_bytes'])} MiB",
            f"- Peak **{mib(r['peak_bytes'])} MiB**; live data **{mib(r['live_data_bytes'])} MiB** "
            f"({r['live_data_from']}); old generation at its lowest in the last stage "
            f"{mib(r['stages'][-1]['min_old_used_bytes'])} MiB",
            f"- Evicted incidents: {r['evicted_incidents']}; merges: {r['merges']}",
            "- Lag at the end: "
            + ", ".join(f"{group} {lag}" for group, lag in r["lag_at_end"].items())
            + f"; restarted: {'yes' if r['restarted'] else 'no'}; "
            f"OOM killed: {'yes' if r['oom_killed'] else 'no'}",
            f"- incidents.open during the run: {incidents['messages']:,} messages, "
            f"{incidents['invalid']} against the contract, largest {incidents['max_bytes']:,} "
            f"bytes, at most {incidents['max_alert_count']:,} alerts in an incident and "
            f"{incidents['max_alert_ids']} ids listed",
            f"- By the rules: heap {derived['heap_mib']} MiB, limit {derived['limit_mib']} MiB, "
            f"request {derived['request_mib']} MiB (peak after the scenario stage)",
            "",
            "| Stage | Seconds | Peak so far (MiB) | Max in use (MiB) | Max heap used | "
            "Max heap committed | Old gen low / high | Live data | Non-heap | Direct | "
            "Full GCs | GC pauses |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for s in r["stages"]:
            lines.append(
                f"| {s['stage']} | {s['seconds']} | {mib(s['peak_so_far_bytes'])} | "
                f"{mib(s['max_current_bytes'])} | {mib(s['max_heap_used_bytes'])} | "
                f"{mib(s['max_heap_committed_bytes'])} | {mib(s['min_old_used_bytes'])} / "
                f"{mib(s['max_old_used_bytes'])} | {mib(s['max_live_data_bytes'])} | "
                f"{mib(s['max_nonheap_bytes'])} | {mib(s['max_direct_bytes'])} | "
                f"{s['major_gcs']} | {s['gc_pause_share']:.2%} |"
            )
        lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure the correlator's memory.")
    parser.add_argument("--label", default="run", help="what this run is, for the report")
    parser.add_argument("--fresh", action="store_true", help="start the report anew")
    args = parser.parse_args(argv)
    runs: list[dict[str, Any]] = []
    if RESULT.exists() and not args.fresh:
        runs = json.loads(RESULT.read_text(encoding="utf-8"))["runs"]
    try:
        result = measure(args.label)
    except MissingMetrics as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    result["command"] += f' ARGS="{" ".join(argv if argv is not None else sys.argv[1:])}"'
    runs.append(result)
    RESULT.write_text(json.dumps({"runs": runs}, indent=2) + "\n", encoding="utf-8", newline="\n")
    REPORT.write_text(render(runs), encoding="utf-8", newline="\n")
    print(json.dumps({k: result[k] for k in ("derived", "live_data_bytes", "peak_bytes")}))
    print(f"wrote {RESULT.name} and {REPORT.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
