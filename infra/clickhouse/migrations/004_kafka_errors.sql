-- Messages a Kafka engine table could not parse, one materialized view per queue (ADR 0007).
CREATE TABLE IF NOT EXISTS sentinel.kafka_errors (
    topic LowCardinality(String),
    partition UInt64,
    offset UInt64,
    raw_message String,
    error String,
    received_at DateTime64(3, 'UTC')
) ENGINE = MergeTree
ORDER BY (topic, received_at)
TTL toDateTime(received_at) + INTERVAL 7 DAY;

CREATE MATERIALIZED VIEW IF NOT EXISTS sentinel.raw_flows_errors_mv TO sentinel.kafka_errors AS
SELECT
    _topic AS topic,
    _partition AS partition,
    _offset AS offset,
    _raw_message AS raw_message,
    _error AS error,
    now64(3) AS received_at
FROM sentinel.raw_flows_queue
WHERE length(_error) > 0;

CREATE MATERIALIZED VIEW IF NOT EXISTS sentinel.raw_logs_errors_mv TO sentinel.kafka_errors AS
SELECT
    _topic AS topic,
    _partition AS partition,
    _offset AS offset,
    _raw_message AS raw_message,
    _error AS error,
    now64(3) AS received_at
FROM sentinel.raw_logs_queue
WHERE length(_error) > 0;

CREATE MATERIALIZED VIEW IF NOT EXISTS sentinel.alerts_scored_errors_mv TO sentinel.kafka_errors AS
SELECT
    _topic AS topic,
    _partition AS partition,
    _offset AS offset,
    _raw_message AS raw_message,
    _error AS error,
    now64(3) AS received_at
FROM sentinel.alerts_scored_queue
WHERE length(_error) > 0;
