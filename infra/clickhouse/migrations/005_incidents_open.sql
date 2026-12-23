-- incidents.open -> sentinel.incidents_open. ClickHouse consumes the topic itself (ADR 0007).
-- The correlator writes with exactly-once transactions (ADR 0020). The Kafka consumer reads
-- with isolation.level=read_committed (infra/clickhouse/config.d/kafka.xml), so messages from
-- aborted transactions never reach this table.
-- A Kafka engine table cannot have DEFAULT columns, so a missing revision reads as 0 and the view
-- turns it into 1. Each incident can be emitted several times; `revision` grows with each emit and the table keeps
-- the highest one per incident_id (query it with FINAL).
CREATE TABLE IF NOT EXISTS sentinel.incidents_open_queue (
    event_id UUID,
    ts DateTime64(3, 'UTC'),
    source LowCardinality(String),
    schema_version LowCardinality(String),
    incident_id UUID,
    revision UInt32,
    correlation_key String,
    first_seen DateTime64(3, 'UTC'),
    last_seen DateTime64(3, 'UTC'),
    alert_count UInt32,
    alert_ids Array(UUID),
    counts_by_label String,
    severity LowCardinality(String),
    tactics Array(String),
    techniques Array(String),
    merged_from Array(UUID),
    emit_reason LowCardinality(String)
) ENGINE = Kafka
SETTINGS kafka_broker_list = 'kafka:9092', kafka_topic_list = 'incidents.open',
         kafka_group_name = 'clickhouse-incidents-open', kafka_format = 'JSONEachRow',
         kafka_num_consumers = 1, kafka_handle_error_mode = 'stream',
         date_time_input_format = 'best_effort', input_format_skip_unknown_fields = 1,
         input_format_json_read_objects_as_strings = 1;

CREATE TABLE IF NOT EXISTS sentinel.incidents_open (
    event_id UUID,
    ts DateTime64(3, 'UTC'),
    source LowCardinality(String),
    schema_version LowCardinality(String),
    incident_id UUID,
    revision UInt32,
    correlation_key String,
    key_type LowCardinality(String) MATERIALIZED JSONExtractString(correlation_key, 'type'),
    key_value String MATERIALIZED JSONExtractString(correlation_key, 'value'),
    first_seen DateTime64(3, 'UTC'),
    last_seen DateTime64(3, 'UTC'),
    alert_count UInt32,
    alert_ids Array(UUID),
    counts_by_label String,
    severity LowCardinality(String),
    tactics Array(String),
    techniques Array(String),
    merged_from Array(UUID),
    emit_reason LowCardinality(String),
    ingested_at DateTime64(3, 'UTC') DEFAULT now64(3)
) ENGINE = ReplacingMergeTree(revision)
ORDER BY incident_id
TTL toDateTime(ts) + INTERVAL 30 DAY;

CREATE MATERIALIZED VIEW IF NOT EXISTS sentinel.incidents_open_mv TO sentinel.incidents_open AS
SELECT
    event_id,
    ts,
    source,
    schema_version,
    incident_id,
    greatest(revision, 1) AS revision,
    correlation_key,
    first_seen,
    last_seen,
    alert_count,
    alert_ids,
    counts_by_label,
    severity,
    tactics,
    techniques,
    merged_from,
    emit_reason
FROM sentinel.incidents_open_queue
WHERE length(_error) = 0;

CREATE MATERIALIZED VIEW IF NOT EXISTS sentinel.incidents_open_errors_mv TO sentinel.kafka_errors AS
SELECT
    _topic AS topic,
    _partition AS partition,
    _offset AS offset,
    _raw_message AS raw_message,
    _error AS error,
    now64(3) AS received_at
FROM sentinel.incidents_open_queue
WHERE length(_error) > 0;
