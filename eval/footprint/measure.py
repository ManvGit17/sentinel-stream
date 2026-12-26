"""Measure idle RAM per container for a set of Compose profiles.

  uv run python -m eval.footprint.measure --profiles core,ops

Checks that every service in the chosen profiles is running and healthy, waits for the stack to
settle, takes several `docker stats` samples, and stores the median per container in
eval/footprint/results/<profiles>.json. It then regenerates eval/footprint/report.md from every
stored result. Numbers in the README and docs about memory come only from that report.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import sys
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
REPORT = HERE / "report.md"
KIND_NODE = "sentinelstream-control-plane"

_UNITS = {
    "b": 1,
    "kib": 1024,
    "mib": 1024**2,
    "gib": 1024**3,
    "kb": 1000,
    "mb": 1000**2,
    "gb": 1000**3,
}
_SIZE = re.compile(r"^\s*([0-9.]+)\s*([A-Za-z]+)\s*$")


# The scorers' metrics ports on the host, and the line that names each model being served.
SCORER_METRICS = {"flow-scorer": 9102, "log-scorer": 9103}
SERVED_MODEL = re.compile(r'^model_info\{model="([^"]+)"[^}]*\} 1\.0$', re.MULTILINE)


def stand_in_served(metrics: list[str]) -> bool | None:
    """Whether the scorers serve a stand-in (`dryrun-*`) model; None if no model could be read."""
    names = [name for text in metrics for name in SERVED_MODEL.findall(text)]
    return any(name.startswith("dryrun-") for name in names) if names else None


def scorer_metrics(services: list[str]) -> list[str]:
    texts = []
    for service, port in SCORER_METRICS.items():
        if service not in services:
            continue
        try:
            url = f"http://127.0.0.1:{port}/metrics"
            with urllib.request.urlopen(url, timeout=5) as response:
                texts.append(response.read().decode("utf-8"))
        except OSError:
            return []
    return texts


def parse_size(text: str) -> int:
    """'512.3MiB' -> bytes."""
    m = _SIZE.match(text)
    if not m or m[2].lower() not in _UNITS:
        raise ValueError(f"cannot parse size {text!r}")
    return int(float(m[1]) * _UNITS[m[2].lower()])


def parse_mem_usage(field: str) -> int:
    """docker stats MemUsage '123.4MiB / 900MiB' -> used bytes."""
    return parse_size(field.split("/")[0])


def mib(n: float) -> str:
    return f"{n / 1024**2:,.0f}"


def run(args: list[str]) -> str:
    out = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
    if out.returncode != 0:
        raise SystemExit(f"{' '.join(args)} failed:\n{out.stderr}")
    return out.stdout


def profile_flags(profiles: list[str]) -> list[str]:
    flags: list[str] = []
    for p in profiles:
        flags += ["--profile", p]
    return flags


def services_for(profiles: list[str]) -> dict[str, int | None]:
    """service name -> memory limit in bytes (None if unset), for services in the given profiles."""
    config = json.loads(run(["docker", "compose", "--profile", "*", "config", "--format", "json"]))
    selected: dict[str, int | None] = {}
    for name, svc in config["services"].items():
        if set(svc.get("profiles", [])) & set(profiles):
            limit = svc.get("deploy", {}).get("resources", {}).get("limits", {}).get("memory")
            if isinstance(limit, str):
                limit = parse_size(
                    limit if limit[-1].isalpha() and limit[-2].isalpha() else limit + "b"
                )
            selected[name] = int(limit) if limit is not None else None
    return selected


def parse_ps(output: str) -> list[dict[str, Any]]:
    """`docker compose ps --format json` prints one JSON object per line (or one array)."""
    output = output.strip()
    if not output:
        return []
    if output.startswith("["):
        rows: list[dict[str, Any]] = json.loads(output)
        return rows
    return [json.loads(line) for line in output.splitlines() if line.strip()]


def running_containers(profiles: list[str]) -> dict[str, dict[str, Any]]:
    rows = parse_ps(run(["docker", "compose", *profile_flags(profiles), "ps", "--format", "json"]))
    return {row["Service"]: row for row in rows}


def sample(names: list[str]) -> dict[str, int]:
    out = run(["docker", "stats", "--no-stream", "--format", "{{json .}}", *names])
    usage: dict[str, int] = {}
    for line in out.splitlines():
        if line.strip():
            row = json.loads(line)
            usage[row["Name"]] = parse_mem_usage(row["MemUsage"])
    return usage


def kind_node_running() -> bool:
    names = run(["docker", "ps", "--filter", f"name=^{KIND_NODE}$", "--format", "{{.Names}}"])
    return KIND_NODE in names.split()


def kind_pods() -> list[str]:
    """The app pods on the kind node, asked of the node itself."""
    out = run(
        [
            *("docker", "exec", KIND_NODE, "crictl", "pods", "--state", "ready"),
            *("--namespace", "sentinelstream", "-o", "json"),
        ]
    )
    return sorted(item["metadata"]["name"] for item in json.loads(out)["items"])


def render_report(results: list[dict[str, Any]]) -> str:
    lines = [
        "# Measured RAM per Compose profile",
        "",
        "Generated by `eval/footprint/measure.py`; do not edit by hand. Idle memory after the",
        "stack settled, median of several `docker stats` samples. `docker stats` reports the",
        "container's cgroup memory (page cache excluded), so it is close to, not identical with,",
        "what the WSL2 VM pays.",
        "",
    ]
    for r in sorted(results, key=lambda r: r["profiles"]):
        lines += [
            f"## Profiles: {', '.join(r['profiles'])}",
            "",
            f"- Measured: {r['measured_at']} (settle {r['settle_s']} s, {r['samples']} samples, "
            f"{r['interval_s']} s apart)",
            f"- Command: `{r['command']}`",
            f"- Docker {r['docker_version']}, VM memory {mib(r['vm_mem_bytes'])} MiB",
            "",
            "| Service | Profile | Median used (MiB) | Limit (MiB) |",
            "|---|---|---:|---:|",
        ]
        for row in r["containers"]:
            limit = mib(row["limit_bytes"]) if row["limit_bytes"] else "none"
            lines.append(
                f"| {row['service']} | {row['profile']} | {mib(row['median_bytes'])} | {limit} |"
            )
        profiles_in_run = sorted({row["profile"] for row in r["containers"]})
        if len(profiles_in_run) > 1:
            for prof in profiles_in_run:
                rows = [row for row in r["containers"] if row["profile"] == prof]
                used = sum(row["median_bytes"] for row in rows)
                limit_total = sum(row["limit_bytes"] or 0 for row in rows)
                lines.append(f"| *Subtotal {prof}* | | *{mib(used)}* | *{mib(limit_total)}* |")
        lines += [
            f"| **Total** | | **{mib(r['total_bytes'])}** | **{mib(r['total_limit_bytes'])}** |",
            "",
        ]
        if "app" in r["profiles"] or r.get("kind_node"):
            # Results from before this was recorded were all measured with the stand-ins.
            stand_in = r.get("stand_in_models", True)
            if stand_in:
                lines += [
                    "The scorers ran **stand-in models** (the small dry-run bundles), so the "
                    "scorer rows and the totals will be higher with the trained ones.",
                    "",
                ]
            elif stand_in is None:
                lines += ["Which models the scorers served was not recorded for this run.", ""]
        if kind := r.get("kind_node"):
            lines += [
                f"With the kind cluster running at the same time: its node container used "
                f"**{mib(kind['median_bytes'])} MiB** (median). That holds the control plane, "
                f"KEDA and these pods: {', '.join(kind['pods'])}. Together: "
                f"**{mib(r['total_bytes'] + kind['median_bytes'])} MiB**. The node has no limit "
                "of its own; its pods do.",
                "",
            ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure idle RAM per Compose profile.")
    parser.add_argument("--profiles", required=True, help="comma-separated, e.g. core,ops")
    parser.add_argument("--settle", type=int, default=60, help="seconds to wait before sampling")
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--interval", type=int, default=5, help="seconds between samples")
    args = parser.parse_args(argv)
    profiles = sorted(p.strip() for p in args.profiles.split(",") if p.strip())

    wanted = services_for(profiles)
    if not wanted:
        raise SystemExit(f"no services in profiles {profiles}")
    running = running_containers(profiles)
    problems = [
        f"{svc}: {running[svc].get('State')}/{running[svc].get('Health') or 'no healthcheck'}"
        if svc in running
        else f"{svc}: not running"
        for svc in wanted
        if svc not in running
        or running[svc].get("State") != "running"
        or running[svc].get("Health") not in ("healthy", "")
    ]
    if problems:
        raise SystemExit("not all services are up and healthy:\n  " + "\n  ".join(problems))

    print(f"All {len(wanted)} services healthy. Settling {args.settle} s before sampling...")
    time.sleep(args.settle)
    names = {svc: running[svc]["Name"] for svc in wanted}
    samples: dict[str, list[int]] = {svc: [] for svc in wanted}
    with_kind = kind_node_running()
    kind_samples: list[int] = []
    for i in range(args.samples):
        usage = sample([*names.values(), *([KIND_NODE] if with_kind else [])])
        if with_kind:
            kind_samples.append(usage[KIND_NODE])
        for svc, name in names.items():
            samples[svc].append(usage[name])
        if i < args.samples - 1:
            time.sleep(args.interval)

    config = json.loads(run(["docker", "compose", "--profile", "*", "config", "--format", "json"]))
    containers: list[dict[str, Any]] = []
    for svc in sorted(wanted):
        containers.append(
            {
                "service": svc,
                "profile": ",".join(config["services"][svc].get("profiles", [])),
                "median_bytes": int(statistics.median(samples[svc])),
                "samples_bytes": samples[svc],
                "limit_bytes": wanted[svc],
            }
        )
    total = sum(int(c["median_bytes"] or 0) for c in containers)
    total_limit = sum(int(c["limit_bytes"] or 0) for c in containers)
    result: dict[str, Any] = {
        "profiles": profiles,
        "measured_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "command": f"make footprint PROFILE={','.join(profiles)}",
        "settle_s": args.settle,
        "samples": args.samples,
        "interval_s": args.interval,
        "docker_version": run(["docker", "version", "--format", "{{.Server.Version}}"]).strip(),
        "vm_mem_bytes": int(run(["docker", "info", "--format", "{{.MemTotal}}"]).strip()),
        "containers": containers,
        "total_bytes": total,
        "total_limit_bytes": total_limit,
    }
    if "app" in profiles or with_kind:
        result["stand_in_models"] = stand_in_served(scorer_metrics(list(wanted)))
    if with_kind:
        result["kind_node"] = {
            "median_bytes": int(statistics.median(kind_samples)),
            "samples_bytes": kind_samples,
            "pods": kind_pods(),
        }
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{'_'.join(profiles)}.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    all_results = [
        json.loads(p.read_text(encoding="utf-8")) for p in sorted(RESULTS.glob("*.json"))
    ]
    REPORT.write_text(render_report(all_results) + "\n", encoding="utf-8", newline="\n")
    print(f"Total {mib(total)} MiB used, {mib(total_limit)} MiB limits.")
    print(f"Wrote {REPORT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
