"""Batch handlers: score, build alerts, dedupe, publish, flush, then mark (ADR 0013, 0015).

BaseConsumer commits only after the handler returns. The order inside the handler is what makes
that safe for alerts:
  1. score;  2. build;  3. one pipelined Redis check;  4. send everything new and flush (raise if
  anything is undelivered, so nothing is committed);  5. one pipelined Redis mark.
A crash between 4 and 5 republishes the same alert ids after redelivery, which is harmless.
Marking before publishing could lose an alert after a crash.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

import numpy as np
from sentinel_common.kafka.consumer import Record

from scorers import alerts, flows, logs, metrics
from scorers.alerts import Alert
from scorers.flows import ANOMALY

FLUSH_TIMEOUT_S = 30.0


class SendsAlerts(Protocol):
    def send(
        self,
        topic: str,
        key: str,
        value: dict[str, Any],
        headers: Sequence[tuple[str, bytes]] | None = None,
    ) -> None: ...
    def flush(self, timeout: float = 30.0) -> int: ...
    def take_errors(self) -> list[str]: ...


class Dedupes(Protocol):
    def filter_new(self, event_ids: Sequence[str]) -> list[bool]: ...
    def mark(self, event_ids: Sequence[str]) -> None: ...


class Serves[T](Protocol):
    """A ModelHolder, or anything with a `current` model."""

    @property
    def current(self) -> T: ...


class PublishError(RuntimeError):
    """Alerts were not delivered; the batch must be retried, not committed."""


class Publisher:
    def __init__(self, producer: SendsAlerts, deduper: Dedupes, scorer: str) -> None:
        self._producer = producer
        self._deduper = deduper
        self._scorer = scorer

    def publish(self, batch: Sequence[Alert]) -> list[Alert]:
        """Returns the alerts that were published."""
        if not batch:
            return []
        fresh_flags = self._deduper.filter_new([a.event_id for a in batch])
        fresh = [a for a, new in zip(batch, fresh_flags, strict=True) if new]
        for alert in fresh:
            self._producer.send(alerts.TOPIC, alert.key, alert.body, alert.headers)
        remaining = self._producer.flush(FLUSH_TIMEOUT_S) if fresh else 0
        errors = self._producer.take_errors()
        if remaining or errors:
            raise PublishError(f"{remaining} alerts undelivered, errors: {errors[:3]}")
        self._deduper.mark([a.event_id for a in fresh])
        for alert in fresh:
            metrics.ALERTS.labels(self._scorer, alert.body["label"]).inc()
        return fresh


def observe_lag(records: Sequence[Record], scorer: str) -> None:
    now = datetime.now(UTC)
    for record in records:
        ts = datetime.fromisoformat(record.value["ts"])
        metrics.EVENT_LAG.labels(scorer).observe(max(0.0, (now - ts).total_seconds()))


class FlowHandler:
    scorer = "flow"

    def __init__(
        self, holder: Serves[flows.FlowModels], publisher: Publisher, shap_cap: int
    ) -> None:
        self._holder = holder
        self._publisher = publisher
        self._shap_cap = shap_cap

    def __call__(self, records: list[Record]) -> None:
        started = time.perf_counter()
        models = self._holder.current  # read once: one model version for the whole batch
        values = [r.value for r in records]
        matrix = flows.feature_matrix(values, models.features)
        tick = time.perf_counter()
        decision = models.decide(matrix)
        metrics.INFERENCE.labels(self.scorer).observe(time.perf_counter() - tick)

        rows = np.flatnonzero(decision.alerted)
        classes = {
            int(i): models.attack_class(decision.probabilities[i])
            for i in rows
            if decision.by_classifier[i]
        }
        explained: dict[int, list[dict[str, Any]]] = {}
        wanted = [int(i) for i in rows if int(i) in classes]
        if wanted:
            capped = wanted[: self._shap_cap]
            tick = time.perf_counter()
            result = models.explain(matrix[capped], [classes[i] for i in capped])
            metrics.SHAP_SECONDS.observe(time.perf_counter() - tick)
            explained = dict(zip(capped, result, strict=True))
            metrics.SHAP_SKIPPED.inc(len(wanted) - len(capped))

        batch = []
        for i in (int(r) for r in rows):
            raw = values[i]
            fired = i in classes
            version = models.clf_version if fired else models.ae_version
            batch.append(
                alerts.build_alert(
                    source="flow-scorer",
                    kind="flow",
                    raw=raw,
                    src_ip=raw["src_ip"],
                    dst_ip=raw["dst_ip"],
                    host=None,
                    score=float(decision.calibrated[i]),
                    anomaly_score=float(decision.recon[i]),
                    label=models.classes[classes[i]] if fired else ANOMALY,
                    model_version=version,
                    top_features=explained.get(i, []),
                    headers=(
                        ("model.flow-clf", models.clf_version.encode()),
                        ("model.flow-ae", models.ae_version.encode()),
                    ),
                )
            )
        self._publisher.publish(batch)
        metrics.EVENTS.labels(self.scorer).inc(len(records))
        observe_lag(records, self.scorer)
        metrics.BATCH.labels(self.scorer).observe(time.perf_counter() - started)


class LogHandler:
    scorer = "log"

    def __init__(
        self, holder: Serves[logs.LogModel], publisher: Publisher, datasets: frozenset[str]
    ) -> None:
        self._holder = holder
        self._publisher = publisher
        self._datasets = datasets

    def __call__(self, records: list[Record]) -> None:
        started = time.perf_counter()
        model = self._holder.current
        scored = [r for r in records if r.value["dataset"] in self._datasets]
        if skipped := len(records) - len(scored):
            metrics.SKIPPED.labels(self.scorer, "unsupported_dataset").inc(skipped)
        batch = []
        if scored:
            probabilities, onnx_seconds = model.score(
                [(r.value["dataset"], r.value["line"]) for r in scored]
            )
            if onnx_seconds:
                metrics.INFERENCE.labels(self.scorer).observe(onnx_seconds)
            for record, p in zip(scored, probabilities, strict=True):
                if p > logs.THRESHOLD:
                    raw = record.value
                    batch.append(
                        alerts.build_alert(
                            source="log-scorer",
                            kind="log",
                            raw=raw,
                            src_ip=None,
                            dst_ip=None,
                            host=raw["host"],
                            score=float(p),
                            anomaly_score=None,
                            label=ANOMALY,
                            model_version=model.version,
                            top_features=[],
                            headers=(("model.log-clf", model.version.encode()),),
                        )
                    )
        self._publisher.publish(batch)
        metrics.EVENTS.labels(self.scorer).inc(len(scored))
        observe_lag(records, self.scorer)
        metrics.BATCH.labels(self.scorer).observe(time.perf_counter() - started)
