"""Every Prometheus metric the scorers add. BaseConsumer's own metrics come with it."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

INFERENCE_BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5)
LAG_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60)

EVENTS = Counter("scorer_events_total", "Events scored", ["scorer"])
ALERTS = Counter("scorer_alerts_total", "Alerts published", ["scorer", "label"])
SKIPPED = Counter("scorer_skipped_total", "Events not scored", ["scorer", "reason"])
INFERENCE = Histogram(
    "scorer_inference_seconds", "ONNX time per batch", ["scorer"], buckets=INFERENCE_BUCKETS
)
BATCH = Histogram(
    "scorer_batch_seconds", "Whole handler time per batch", ["scorer"], buckets=INFERENCE_BUCKETS
)
EVENT_LAG = Histogram(
    "scorer_event_lag_seconds", "Publish time minus event ts", ["scorer"], buckets=LAG_BUCKETS
)

FEATURES_MISSING = Counter(
    "flow_features_missing_total", "Feature names absent or null in a raw flow"
)
SHAP_SECONDS = Histogram("shap_seconds", "SHAP time per batch", buckets=INFERENCE_BUCKETS)
SHAP_SKIPPED = Counter("shap_skipped_total", "Alerts published without top_features (cap)")

LOG_CACHE_HITS = Counter("log_cache_hits_total", "Log lines answered from the template cache")
LOG_CACHE_MISSES = Counter("log_cache_misses_total", "Log lines not in the template cache")
LOG_CACHE_ENTRIES = Gauge("log_cache_entries", "Entries in the template cache")
LOG_MODEL_MESSAGES = Counter("log_model_messages_total", "Messages that reached the log model")

DEDUPE_SUPPRESSED = Counter("dedupe_suppressed_total", "Alerts not published (seen)", ["scorer"])
DEDUPE_UNAVAILABLE = Counter(
    "dedupe_unavailable_total", "Batches published without dedupe (Redis down)", ["scorer"]
)

MODEL_INFO = Gauge(
    "model_info", "1 for the serving model version, 0 for a previous one", ["model", "version"]
)
MODEL_RELOADS = Counter("model_reloads_total", "Model swaps", ["model"])
MODEL_RELOAD_FAILURES = Counter("model_reload_failures_total", "Failed model loads", ["model"])
