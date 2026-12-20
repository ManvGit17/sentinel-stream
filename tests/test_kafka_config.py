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
