-- raw.logs -> sentinel.raw_logs. ClickHouse consumes the topic itself (ADR 0007).
-- Kafka engine: a consumer inside ClickHouse, group clickhouse-raw-logs.
CREATE TABLE IF NOT EXISTS sentinel.raw_logs_queue (
    event_id UUID,
    ts DateTime64(3, 'UTC'),
    source LowCardinality(String),
    schema_version LowCardinality(String),
    log_key String,
    dataset LowCardinality(String),
    host String,
    line String,
    orig_ts Nullable(DateTime64(3, 'UTC')),
    gt_label Nullable(String)
) ENGINE = Kafka
SETTINGS kafka_broker_list = 'kafka:9092', kafka_topic_list = 'raw.logs',
         kafka_group_name = 'clickhouse-raw-logs', kafka_format = 'JSONEachRow',
         kafka_num_consumers = 1, kafka_handle_error_mode = 'stream',
         date_time_input_format = 'best_effort', input_format_skip_unknown_fields = 1;

-- Storage: at-least-once duplicates collapse on merge because the sorting key includes event_id.
CREATE TABLE IF NOT EXISTS sentinel.raw_logs (
    event_id UUID,
    ts DateTime64(3, 'UTC'),
    source LowCardinality(String),
    schema_version LowCardinality(String),
    log_key String,
    dataset LowCardinality(String),
    host String,
    line String,
    orig_ts Nullable(DateTime64(3, 'UTC')),
    gt_label Nullable(String),
    ingested_at DateTime64(3, 'UTC') DEFAULT now64(3)
) ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMMDD(ts)
ORDER BY (host, ts, event_id)
TTL toDateTime(ts) + INTERVAL 7 DAY;

CREATE MATERIALIZED VIEW IF NOT EXISTS sentinel.raw_logs_mv TO sentinel.raw_logs AS
SELECT
    event_id,
    ts,
    source,
    schema_version,
    log_key,
    dataset,
    host,
    line,
    orig_ts,
    gt_label
FROM sentinel.raw_logs_queue
WHERE length(_error) = 0;
