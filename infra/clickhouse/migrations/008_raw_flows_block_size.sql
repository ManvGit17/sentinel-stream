-- only-if: SELECT count() FROM system.tables WHERE database = 'sentinel' AND name = 'raw_flows_queue' AND position(create_table_query, 'kafka_max_block_size = 16384') = 0
--
-- Recreate the raw.flows consumer with small blocks (ADR 0041). By default a Kafka table builds
-- blocks of about a million rows; a flow row carries some 80 features, so a backlog did not fit
-- under the server's memory cap and the consumer failed every poll (code 241).
--
-- The Kafka engine does not support ALTER ... MODIFY SETTING, so the table is dropped and created
-- again. The offsets stay in Kafka with the consumer group, so nothing is skipped. The line above
-- makes `make ch-migrate` run this file only while the table still has the old settings.
DROP TABLE IF EXISTS sentinel.raw_flows_mv;
DROP TABLE IF EXISTS sentinel.raw_flows_errors_mv;
DROP TABLE IF EXISTS sentinel.raw_flows_queue;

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
         kafka_max_block_size = 16384, kafka_poll_max_batch_size = 4096,
         date_time_input_format = 'best_effort', input_format_skip_unknown_fields = 1;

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
