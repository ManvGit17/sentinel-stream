"""Create and verify Kafka topics from infra/kafka/topics.json.

Runs kafka-topics.sh inside the `kafka` container, so nothing Kafka-related is needed on the host.

  python -m scripts.topics create   # create missing topics, then verify
  python -m scripts.topics verify   # fail if any topic is missing or has the wrong partition count
  python -m scripts.topics list     # print name, partitions, replication factor

Existing topics are never altered: a partition-count mismatch is reported as an error, because
changing it silently would remap keys to different partitions (see ADR 0003).
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC_PATH = ROOT / "infra" / "kafka" / "topics.json"
KAFKA_BIN = "/opt/kafka/bin"
BOOTSTRAP = "localhost:9092"


@dataclass(frozen=True)
class TopicSpec:
    name: str
    partitions: int
    config: dict[str, str]


def load_spec(path: Path = SPEC_PATH) -> tuple[int, list[TopicSpec]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    topics = [
        TopicSpec(name=t["name"], partitions=int(t["partitions"]), config=dict(t.get("config", {})))
        for t in raw["topics"]
    ]
    return int(raw["replication_factor"]), topics


def create_command(rf: int, topic: TopicSpec) -> str:
    parts = [
        f"{KAFKA_BIN}/kafka-topics.sh",
        "--bootstrap-server",
        BOOTSTRAP,
        "--create",
        "--if-not-exists",
        "--topic",
        topic.name,
        "--partitions",
        str(topic.partitions),
        "--replication-factor",
        str(rf),
    ]
    for key, value in sorted(topic.config.items()):
        parts += ["--config", f"{key}={value}"]
    return shlex.join(parts)


def kafka_exec(script: str) -> str:
    """Run a shell script inside the kafka container (one JVM start per command inside it)."""
    result = subprocess.run(
        ["docker", "compose", "exec", "-T", "kafka", "sh", "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        sys.stderr.write(result.stdout + result.stderr)
        raise SystemExit(f"command failed inside the kafka container (exit {result.returncode})")
    return result.stdout


_DESCRIBE = re.compile(
    r"^Topic:\s*(?P<name>\S+)\s+TopicId:\s*\S+\s+PartitionCount:\s*(?P<p>\d+)\s+"
    r"ReplicationFactor:\s*(?P<rf>\d+)",
    re.MULTILINE,
)


def parse_describe(output: str) -> dict[str, tuple[int, int]]:
    """Map topic name -> (partition count, replication factor) from `kafka-topics.sh --describe`."""
    return {m["name"]: (int(m["p"]), int(m["rf"])) for m in _DESCRIBE.finditer(output)}


def describe() -> dict[str, tuple[int, int]]:
    cmd = (
        f"{KAFKA_BIN}/kafka-topics.sh --bootstrap-server {BOOTSTRAP} --describe --exclude-internal"
    )
    return parse_describe(kafka_exec(cmd))


def check(rf: int, topics: list[TopicSpec], actual: dict[str, tuple[int, int]]) -> list[str]:
    problems: list[str] = []
    for t in topics:
        if t.name not in actual:
            problems.append(f"{t.name}: missing")
            continue
        partitions, replicas = actual[t.name]
        if partitions != t.partitions:
            problems.append(f"{t.name}: {partitions} partitions, spec says {t.partitions}")
        if replicas != rf:
            problems.append(f"{t.name}: replication factor {replicas}, spec says {rf}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=["create", "verify", "list"])
    args = parser.parse_args(argv)
    rf, topics = load_spec()

    if args.action == "create":
        script = " && ".join(create_command(rf, t) for t in topics)
        print(kafka_exec(script).strip() or "(no output)")

    actual = describe()
    if args.action == "list":
        for name in sorted(actual):
            p, r = actual[name]
            print(f"{name:<22} partitions={p:<3} rf={r}")
        return 0

    problems = check(rf, topics, actual)
    if problems:
        print("Topic check FAILED:")
        for line in problems:
            print(f"  - {line}")
        return 1
    print(f"Topic check passed: {len(topics)} topics match infra/kafka/topics.json")
    for t in topics:
        print(f"  {t.name:<22} partitions={t.partitions}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
