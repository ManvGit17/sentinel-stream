"""The topic spec is consistent with the contracts, and the topics script parses Kafka output."""

from __future__ import annotations

import json

from sentinel_common.contracts import TOPICS

from scripts.topics import SPEC_PATH, TopicSpec, check, create_command, load_spec, parse_describe

MAX_SCORER_REPLICAS = 6  # KEDA maxReplicaCount (ADR 0003)


def test_every_contract_has_a_topic_and_vice_versa() -> None:
    raw = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    with_contract = {t["contract"] for t in raw["topics"] if t["contract"] is not None}
    assert with_contract == set(TOPICS)


def test_every_consumed_topic_has_a_dlq() -> None:
    _, topics = load_spec()
    names = {t.name for t in topics}
    for consumed in ("raw.flows", "raw.logs", "alerts.scored", "incidents.open"):
        assert f"{consumed}.dlq" in names


def test_scorer_topics_have_one_partition_per_max_replica() -> None:
    _, topics = load_spec()
    by_name = {t.name: t for t in topics}
    for name in ("raw.flows", "raw.logs", "alerts.scored"):
        assert by_name[name].partitions == MAX_SCORER_REPLICAS


def test_actions_topic_is_single_partition_for_strict_order() -> None:
    _, topics = load_spec()
    assert next(t for t in topics if t.name == "actions.requested").partitions == 1


def test_topic_names_are_unique() -> None:
    _, topics = load_spec()
    assert len({t.name for t in topics}) == len(topics)


def test_create_command_is_idempotent_and_carries_config() -> None:
    cmd = create_command(1, TopicSpec("raw.flows", 6, {"retention.ms": "86400000"}))
    assert "--if-not-exists" in cmd
    assert "--partitions 6" in cmd
    assert "--config retention.ms=86400000" in cmd


DESCRIBE_SAMPLE = "\n".join(
    [
        "Topic: raw.flows\tTopicId: abc123\tPartitionCount: 6\tReplicationFactor: 1\t"
        "Configs: retention.ms=86400000",
        "\tTopic: raw.flows\tPartition: 0\tLeader: 1\tReplicas: 1\tIsr: 1\tElr: \tLastKnownElr: ",
        "Topic: actions.requested\tTopicId: def456\tPartitionCount: 1\tReplicationFactor: 1\t"
        "Configs: ",
        "\tTopic: actions.requested\tPartition: 0\tLeader: 1\tReplicas: 1\tIsr: 1\tElr: ",
    ]
)


def test_parse_describe_reads_topic_lines_only() -> None:
    assert parse_describe(DESCRIBE_SAMPLE) == {"raw.flows": (6, 1), "actions.requested": (1, 1)}


def test_check_reports_missing_and_mismatched_topics() -> None:
    spec = [TopicSpec("raw.flows", 6, {}), TopicSpec("raw.logs", 6, {})]
    problems = check(1, spec, {"raw.flows": (3, 1)})
    assert "raw.flows: 3 partitions, spec says 6" in problems
    assert "raw.logs: missing" in problems


def test_check_passes_when_everything_matches() -> None:
    spec = [TopicSpec("raw.flows", 6, {})]
    assert check(1, spec, {"raw.flows": (6, 1)}) == []


def test_check_ignores_topics_it_does_not_manage() -> None:
    """Kafka Streams creates its own internal topics (ADR 0017); verify must not trip on them."""
    spec = [TopicSpec("raw.flows", 6, {})]
    actual = {"raw.flows": (6, 1), "correlator-src-sessions-changelog": (6, 1)}
    assert check(1, spec, actual) == []
