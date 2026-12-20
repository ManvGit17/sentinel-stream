-- raw.flows -> sentinel.raw_flows. ClickHouse consumes the topic itself (ADR 0007).
-- Kafka engine: a consumer inside ClickHouse, group clickhouse-raw-flows.
CREATE TABLE IF NOT EXISTS sentinel.raw_flows_queue (
    event_id UUID,
    ts DateTime64(3, 'UTC'),
    source LowCardinality(String),
    schema_version LowCardinality(String),
    flow_id String,
    orig_ts DateTime64(3, 'UTC'),
    src_ip String,
    src_port UInt16,
    dst_ip String,
    dst_port UInt16,
    protocol UInt8,
    features Map(String, Nullable(Float64)),
    gt_label Nullable(String)
) ENGINE = Kafka
SETTINGS kafka_broker_list = 'kafka:9092', kafka_topic_list = 'raw.flows',
         kafka_group_name = 'clickhouse-raw-flows', kafka_format = 'JSONEachRow',
         kafka_num_consumers = 1, kafka_handle_error_mode = 'stream',
         date_time_input_format = 'best_effort', input_format_skip_unknown_fields = 1;

-- Storage: at-least-once duplicates collapse on merge because the sorting key includes event_id.
CREATE TABLE IF NOT EXISTS sentinel.raw_flows (
    event_id UUID,
    ts DateTime64(3, 'UTC'),
    source LowCardinality(String),
    schema_version LowCardinality(String),
    flow_id String,
    orig_ts DateTime64(3, 'UTC'),
    src_ip String,
    src_port UInt16,
    dst_ip String,
    dst_port UInt16,
    protocol UInt8,
    features Map(String, Nullable(Float64)),
    gt_label Nullable(String),
    ingested_at DateTime64(3, 'UTC') DEFAULT now64(3)
) ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMMDD(ts)
ORDER BY (src_ip, ts, event_id)
TTL toDateTime(ts) + INTERVAL 7 DAY;

CREATE MATERIALIZED VIEW IF NOT EXISTS sentinel.raw_flows_mv TO sentinel.raw_flows AS
SELECT
    event_id,
    ts,
    source,
    schema_version,
    flow_id,
    orig_ts,
    src_ip,
    src_port,
    dst_ip,
    dst_port,
    protocol,
    features,
    gt_label
FROM sentinel.raw_flows_queue
WHERE length(_error) = 0;
