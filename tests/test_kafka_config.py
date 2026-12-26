import pytest
from sentinel_common.kafka.consumer import consumer_config
from sentinel_common.kafka.producer import producer_config


def test_producer_settings_match_adr_0005() -> None:
    config = producer_config("kafka:9092", "svc")
    assert config["acks"] == "all"
    assert config["enable.idempotence"] is True
    assert config["compression.type"] == "lz4"
    assert config["partitioner"] == "murmur2_random"
    assert "broker.address.family" not in config


def test_consumer_commits_manually_and_localhost_uses_ipv4() -> None:
    config = consumer_config("localhost:9094", "g")
    assert config["enable.auto.commit"] is False
    assert config["partition.assignment.strategy"] == "cooperative-sticky"
    assert config["broker.address.family"] == "v4"


def test_consumer_defaults_without_the_optional_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KAFKA_GROUP_INSTANCE_ID", raising=False)
    monkeypatch.delenv("KAFKA_ASSIGNOR", raising=False)
    assert consumer_config("kafka:9092", "g") == {
        "bootstrap.servers": "kafka:9092",
        "group.id": "g",
        "client.id": "g",
        "enable.auto.commit": False,
        "auto.offset.reset": "earliest",
        "partition.assignment.strategy": "cooperative-sticky",
    }


def test_static_membership_and_assignor_come_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KAFKA_GROUP_INSTANCE_ID", "flow-scorer-3")
    monkeypatch.setenv("KAFKA_ASSIGNOR", "range")
    config = consumer_config("kafka:9092", "g")
    assert config["group.instance.id"] == "flow-scorer-3"
    assert config["partition.assignment.strategy"] == "range"


def test_empty_variables_count_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KAFKA_GROUP_INSTANCE_ID", "")
    monkeypatch.setenv("KAFKA_ASSIGNOR", "")
    config = consumer_config("kafka:9092", "g")
    assert "group.instance.id" not in config
    assert config["partition.assignment.strategy"] == "cooperative-sticky"
