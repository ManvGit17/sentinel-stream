"""The KEDA demo, measured (`make k8s-scale-demo`, docs/adr/0043).

Replays flows at a low rate, then at a rate one scorer cannot follow, then stops, and records every
few seconds how many flow-scorer pods there are and how far behind the consumer group is. It ends
when one replica is left again, or ten minutes after the load.

Needs `make up PROFILE=core,ml,ops`, `make k8s-up`, `make k8s-images`, `make k8s-install`, and the
flow data (`make data`). Writes eval/k8s/scale_report.md and scale_result.json.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

from eval import groups, stats
from eval.agents.common import table, write_json
from eval.k8s import scale_math
from eval.load import load_math
from eval.load.run_load import PATHS, REPLAYER_PORT, SPEED, command, group_lags, metrics_page
from scripts import k8s
from scripts.k8s_bridge import NAMESPACE
from scripts.k8s_tools import path_of

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REPORT = HERE / "scale_report.md"
RESULT = HERE / "scale_result.json"
GROUP = "flow-scorer"
LOW_EPS, HIGH_EPS = 100, 2000
LOW_S, HIGH_S = 60, 180
SAMPLE_S = 5.0
SETTLE_LIMIT_S = 600
NODE = k8s.NODE
MEMORY_OF = (
    NODE, "sentinelstream-kafka-1", "sentinelstream-clickhouse-1", "sentinelstream-mlflow-1",
    "sentinelstream-prometheus-1", "sentinelstream-grafana-1",
)  # fmt: skip


def get(kind: str, *args: str) -> dict[str, Any]:
    text = k8s.kubectl("get", kind, *args, "-n", NAMESPACE, "-o", "json", capture=True).stdout
    found: dict[str, Any] = json.loads(text)
    return found


def replicas() -> dict[str, int]:
    found = get(f"statefulset/{GROUP}", f"hpa/keda-hpa-{GROUP}")["items"]
    status, hpa = (item["status"] for item in found)
    return {
        "replicas": int(status.get("replicas", 0)),
        "ready": int(status.get("readyReplicas", 0)),
        "desired": int(hpa.get("desiredReplicas", 0)),
        "current": int(hpa.get("currentReplicas", 0)),
    }


class PodLogs:
    """Follows every flow-scorer pod from its start: a removed pod's log is gone with it."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.following: dict[str, tuple[subprocess.Popen[bytes], IO[bytes]]] = {}

    def update(self) -> None:
        pods = get("pods", "-l", f"app.kubernetes.io/name={GROUP}")["items"]
        for pod in pods:
            name = pod["metadata"]["uid"]
            states = pod.get("status", {}).get("containerStatuses", [])
            if name in self.following or not states or "running" not in states[0]["state"]:
                continue
            handle = (self.folder / f"{pod['metadata']['name']}.{name}.log").open("wb")
            process = subprocess.Popen(
                [
                    *(str(path_of("kubectl")), "logs", "-f", pod["metadata"]["name"]),
                    *("-n", NAMESPACE),
                ],
                env=k8s.environment(),
                stdout=handle,
                stderr=subprocess.DEVNULL,
            )
            self.following[name] = (process, handle)

    def events(self) -> dict[str, list[dict[str, Any]]]:
        for process, handle in self.following.values():
            process.terminate()
            process.wait(timeout=10)
            handle.close()
        found = {}
        for path in sorted(self.folder.glob("*.log")):
            text = path.read_text(encoding="utf-8", errors="replace")
            found[path.name.removesuffix(".log")] = scale_math.rebalance_events(text)
        return found


@contextmanager
def replayer(eps: int, log: Path) -> Iterator[subprocess.Popen[bytes]]:
    with log.open("wb") as handle:
        process = subprocess.Popen(
            [
                sys.executable, "-m", "replayer.cli", *PATHS["flows"]["args"],
                *("--speed", str(SPEED), "--eps-cap", str(eps), "--jitter", "0"),
                *("--metrics-port", str(REPLAYER_PORT)),
            ],
            cwd=ROOT,
            stdout=handle,
            stderr=subprocess.STDOUT,
        )  # fmt: skip
        try:
            yield process
        finally:
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()


def sent_so_far() -> float:
    try:
        page = metrics_page(REPLAYER_PORT)
    except OSError:
        return 0.0
    return load_math.metric_total(page, "produced_total", topic="raw.flows")


class Watch:
    def __init__(self, logs: PodLogs) -> None:
        self.began = time.monotonic()
        self.samples: list[dict[str, Any]] = []
        self.logs = logs
        self.pool = ThreadPoolExecutor(max_workers=3)

    def now(self) -> float:
        return round(time.monotonic() - self.began, 1)

    def take(self) -> dict[str, Any]:
        moment = self.now()
        # At the same time: one after the other they take longer than the sample interval.
        followed = self.pool.submit(self.logs.update)
        lags = self.pool.submit(group_lags)
        sample = {"t": moment, **replicas(), "lag": lags.result().get(GROUP)}
        followed.result()
        self.samples.append(sample)
        print(
            f"  {moment:6.0f} s  pods {sample['ready']}/{sample['replicas']}"
            f"  wanted {sample['desired']}  lag {sample['lag']}"
        )
        return sample

    def for_seconds(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            tick = time.monotonic()
            self.take()
            pause = min(end, tick + SAMPLE_S) - time.monotonic()
            time.sleep(max(0.0, pause))


def precheck() -> None:
    if not k8s.cluster_exists():
        raise SystemExit("no kind cluster; run `make k8s-up`")
    if clash := sorted(k8s.running_services(k8s.compose_containers()) & set(k8s.CONFLICTS)):
        raise SystemExit(f"also running in Compose, in the same consumer groups: {clash}")
    if not k8s.bridge_answers():
        raise SystemExit("the bridge check failed; run `python -m scripts.k8s bridge`")
    state = replicas()
    if state["replicas"] != 1 or state["ready"] != 1:
        raise SystemExit(f"the flow scorer must be at one ready replica first: {state}")
    drain = load_math.wait_for_drain(groups.read_groups, (GROUP,))
    if drain["timed_out"]:
        raise SystemExit(f"the group is still behind: {drain['lag']}")


def model_versions() -> list[str]:
    script = "import urllib.request as u; print(u.urlopen('http://localhost:9102/metrics').read().decode())"
    page = k8s.kubectl(
        *("exec", "-n", NAMESPACE, "flow-scorer-0", "--", "python", "-c", script), capture=True
    ).stdout
    found = []
    for line in page.splitlines():
        if line.startswith("model_info{") and line.endswith(" 1.0"):
            labels = dict(p.split("=", 1) for p in line[11 : line.index("}")].split(","))
            found.append(f"{labels['model'].strip(chr(34))}@{labels['version'].strip(chr(34))}")
    return sorted(found)


def restarts() -> int:
    pods = get("pods", "-l", f"app.kubernetes.io/name={GROUP}")["items"]
    return sum(c["restartCount"] for p in pods for c in p["status"].get("containerStatuses", []))


def scaler_settings() -> dict[str, Any]:
    spec = get("scaledobject", GROUP)["spec"]
    behavior = spec["advanced"]["horizontalPodAutoscalerConfig"]["behavior"]
    return {
        "min_replicas": spec["minReplicaCount"],
        "max_replicas": spec["maxReplicaCount"],
        "lag_threshold": int(spec["triggers"][0]["metadata"]["lagThreshold"]),
        "polling_interval_s": spec["pollingInterval"],
        "scale_down_stabilization_s": behavior["scaleDown"]["stabilizationWindowSeconds"],
    }


def seconds(value: float | None) -> str:
    return "did not happen" if value is None else f"{value:.0f} s"


def scale_up_moment(value: float | None) -> str:
    if value is None:
        return "did not happen"
    if value < 0:
        return f"{-value:.0f} s before the high load, during the low load"
    return f"{value:.0f} s after the high load began"


def report(result: dict[str, Any]) -> str:
    t, r, s = result["timeline"], result["rebalances"], result["scaler"]
    counts = r["events"]
    verdict = (
        "Every rebalance was cooperative: no running member lost all its partitions."
        if r["cooperative"]
        else "**Not every rebalance was cooperative; see the counts.**"
    )
    rows = [
        [f"{x['t']:.0f}", x["replicas"], x["ready"], x["desired"], x["lag"]]
        for x in scale_math.changes(result["samples"])
    ]
    memory = [
        [name, m["mem_mean_mib"], m["mem_max_mib"], m["cpu_mean"], m["cpu_max"]]
        for name, m in result["containers"].items()
        if m
    ]
    load_end = result["load_end_s"]
    lines = [
        "# KEDA scaling demo: the flow scorer follows its consumer lag",
        "",
        f"Written by `eval/k8s/scale_demo.py` on {result['started_at'][:10]}; do not edit by hand. "
        "Command: `make k8s-scale-demo`"
        + (f' with `ARGS="{result["args"]}"`' if result["args"] else "")
        + ", after `make up PROFILE=core,ml,ops`, `make k8s-up`, `make k8s-images` and "
        "`make k8s-install`.",
        "",
        f"One run on one laptop, with {'stand-in' if result['stand_in_models'] else 'trained'} "
        f"models ({', '.join(result['model_versions'])}). It shows that the scaling works; the "
        "times depend on this machine and are not a benchmark.",
        "",
        f"Load: {result['low_eps']} events/s for {result['low_s']} s, then {result['high_eps']} "
        f"offered for {result['high_s']} s ({result['sent']:,} sent, {result['sent_eps']:.0f}/s), "
        "then nothing.",
        "",
        "## What happened",
        "",
        *table(
            ["Step", "Measured"],
            [
                ["First scale-up", scale_up_moment(t["first_scale_up_s"])],
                ["Most replicas", f"{t['peak_replicas']} ({t['peak_ready']} ready)"],
                ["High load to most replicas", seconds(t["peak_replicas_s"])],
                ["High load to all of them ready", seconds(t["all_ready_s"])],
                ["Highest lag", f"{t['peak_lag']:,} messages"],
                [
                    f"Load end to lag at or under {load_math.DRAINED_LAG}",
                    seconds(t["drained_after_load_s"]),
                ],
                [
                    "Drain rate after the load",
                    "unknown" if t["drain_rate_eps"] is None else f"{t['drain_rate_eps']:.0f}/s",
                ],
                ["Load end to one replica", seconds(t["back_to_min_after_load_s"])],
                ["Lag drained to one replica", seconds(t["back_to_min_after_drain_s"])],
                ["Container restarts", result["restarts"]],
            ],
        ),
        "",
        f"Samples are about {result['sample_gap_s']:.0f} s apart, so each time is that coarse.",
        "",
        "## Rebalancing",
        "",
        f"{verdict} From the `REBALANCE` lines during the run of {result['pods_seen']} pods: "
        f"{counts['assigned']} assignments, {counts['revoked']} revocations and {counts['lost']} "
        f"losses. {r['revocations_keeping_partitions']} revocations left the member with other "
        f"partitions, {r['revocations_taking_everything']} took everything from a member that "
        f"carried on, and {r['revocations_at_shutdown']} were a pod's own shutdown.",
        "",
        "## Replica changes",
        "",
        f"Seconds from the start; the high load ran from {result['load_start_s']:.0f} to "
        f"{load_end:.0f}. `Wanted` is the HPA's desired count.",
        "",
        *table(["Second", "Replicas", "Ready", "Wanted", "Lag"], rows),
        "",
        "## Memory and CPU during the run",
        "",
        "`docker stats`. The kind node holds the control plane, KEDA and every pod.",
        "",
        *table(["Container", "Mean MiB", "Max MiB", "Mean CPU %", "Max CPU %"], memory),
        "",
        f"All containers on the VM together: at most {result['vm_max_mib']:,.0f} MiB of "
        f"{result['vm_total_mib']:,.0f}.",
        "",
        "## Scaler settings",
        "",
        f"Replicas {s['min_replicas']} to {s['max_replicas']}, {s['lag_threshold']} messages of "
        f"lag per replica, read every {s['polling_interval_s']} s, scale-down after "
        f"{s['scale_down_stabilization_s']} s of a lower wish.",
    ]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure KEDA scaling the flow scorer.")
    parser.add_argument("--low-eps", type=int, default=LOW_EPS)
    parser.add_argument("--high-eps", type=int, default=HIGH_EPS)
    parser.add_argument("--low-seconds", type=int, default=LOW_S)
    parser.add_argument("--high-seconds", type=int, default=HIGH_S)
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="rewrite the report from the samples in scale_result.json; measures nothing",
    )
    given = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(given)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)  # type: ignore[union-attr]
    if args.report_only:
        return finish(json.loads(RESULT.read_text(encoding="utf-8")))
    precheck()
    versions = model_versions()
    started = datetime.now(UTC)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        logs = PodLogs(Path(folder))
        watch = Watch(logs)
        sampler = stats.Sampler(SAMPLE_S).start()
        try:
            print(f"low load: {args.low_eps}/s for {args.low_seconds} s")
            with replayer(args.low_eps, Path(folder) / "low.txt"):
                watch.for_seconds(args.low_seconds)
            print(f"high load: {args.high_eps}/s for {args.high_seconds} s")
            load_start = watch.now()
            with replayer(args.high_eps, Path(folder) / "high.txt") as process:
                watch.for_seconds(args.high_seconds)
                if process.poll() is not None:
                    tail = (Path(folder) / "high.txt").read_text(errors="replace")[-500:]
                    raise SystemExit(f"the replayer stopped early: {tail}")
                sent = sent_so_far()
            load_end = watch.now()
            print("no load: waiting for one replica")
            while watch.now() - load_end < SETTLE_LIMIT_S:
                tick = time.monotonic()
                last = watch.take()
                if last["replicas"] == 1 and (last["lag"] or 0) <= load_math.DRAINED_LAG:
                    break
                time.sleep(max(0.0, tick + SAMPLE_S - time.monotonic()))
        finally:
            sampler.stop()
            events = logs.events()
    samples = watch.samples
    info = json.loads(command("docker", "info", "--format", "{{json .}}"))
    result: dict[str, Any] = {
        "started_at": started.isoformat(timespec="seconds"),
        "args": " ".join(given),
        "stand_in_models": any(v.startswith("dryrun-") for v in versions),
        "model_versions": versions,
        "low_eps": args.low_eps,
        "low_s": args.low_seconds,
        "high_eps": args.high_eps,
        "high_s": args.high_seconds,
        "load_start_s": load_start,
        "load_end_s": load_end,
        "sent": round(sent),
        "sent_eps": round(sent / (load_end - load_start), 1),
        "sample_gap_s": round(samples[-1]["t"] / max(1, len(samples) - 1), 1),
        "pods_seen": len(events),
        "restarts": restarts(),
        "scaler": scaler_settings(),
        "containers": {name: stats.summarise(sampler.samples, name) for name in MEMORY_OF},
        "vm_max_mib": max(sum(r["mem_mib"] for r in batch) for _, batch in sampler.samples),
        "vm_total_mib": round(info["MemTotal"] / 1024**2),
        "git_commit": command("git", "rev-parse", "--short", "HEAD"),
        "git_dirty": bool(command("git", "status", "--porcelain")),
        "rebalance_events": events,
        "samples": samples,
    }
    return finish(result)


def finish(result: dict[str, Any]) -> int:
    """Work out the timeline and rebalances from the samples, write both files, give the verdict."""
    result["timeline"] = scale_math.timeline(
        result["samples"], result["load_start_s"], result["load_end_s"]
    )
    started = datetime.fromisoformat(result["started_at"])
    result["rebalances"] = scale_math.rebalances(
        result["rebalance_events"], started.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    )
    write_json(RESULT, result)
    REPORT.write_text(report(result), encoding="utf-8", newline="\n")
    print(REPORT.read_text(encoding="utf-8"))
    t = result["timeline"]
    ok = t["peak_replicas"] > 1 and None not in (
        t["drained_after_load_s"],
        t["back_to_min_after_load_s"],
    )
    print("scale demo: " + ("passed" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
