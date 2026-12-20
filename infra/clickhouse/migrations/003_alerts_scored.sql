-- alerts.scored -> sentinel.alerts_scored. ClickHouse consumes the topic itself (ADR 0007).
-- top_features holds the raw JSON. The topic stays empty until the scorers exist.
-- Kafka engine: a consumer inside ClickHouse, group clickhouse-alerts-scored.
CREATE TABLE IF NOT EXISTS sentinel.alerts_scored_queue (
    event_id UUID,
    ts DateTime64(3, 'UTC'),
    source LowCardinality(String),
    schema_version LowCardinality(String),
    source_event_id UUID,
    kind LowCardinality(String),
    src_ip Nullable(String),
    dst_ip Nullable(String),
    host Nullable(String),
    score Float64,
    anomaly_score Nullable(Float64),
    label LowCardinality(String),
    model_version LowCardinality(String),
    top_features String
) ENGINE = Kafka
SETTINGS kafka_broker_list = 'kafka:9092', kafka_topic_list = 'alerts.scored',
         kafka_group_name = 'clickhouse-alerts-scored', kafka_format = 'JSONEachRow',
         kafka_num_consumers = 1, kafka_handle_error_mode = 'stream',
         date_time_input_format = 'best_effort', input_format_skip_unknown_fields = 1,
         input_format_json_read_objects_as_strings = 1,
         input_format_json_read_arrays_as_strings = 1;

-- Storage: at-least-once duplicates collapse on merge because the sorting key includes event_id.
CREATE TABLE IF NOT EXISTS sentinel.alerts_scored (
    event_id UUID,
    ts DateTime64(3, 'UTC'),
    source LowCardinality(String),
    schema_version LowCardinality(String),
    source_event_id UUID,
    kind LowCardinality(String),
    src_ip Nullable(String),
    dst_ip Nullable(String),
    host Nullable(String),
    score Float64,
    anomaly_score Nullable(Float64),
    label LowCardinality(String),
    model_version LowCardinality(String),
    top_features String,
    ingested_at DateTime64(3, 'UTC') DEFAULT now64(3)
) ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMMDD(ts)
ORDER BY (coalesce(src_ip, host, ''), ts, event_id)
TTL toDateTime(ts) + INTERVAL 7 DAY;

CREATE MATERIALIZED VIEW IF NOT EXISTS sentinel.alerts_scored_mv TO sentinel.alerts_scored AS
SELECT
    event_id,
    ts,
    source,
    schema_version,
    source_event_id,
    kind,
    src_ip,
    dst_ip,
    host,
    score,
    anomaly_score,
    label,
    model_version,
    top_features
FROM sentinel.alerts_scored_queue
WHERE length(_error) = 0;
