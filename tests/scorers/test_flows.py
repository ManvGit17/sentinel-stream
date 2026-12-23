from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
from prometheus_client import REGISTRY
from scorers import flows
from scorers.service import FlowHandler, Publisher

from tests.scorers.stubs import NAMES, FakeProducer, load_flow, raw_flow, record


def counter(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


class Holder:
    def __init__(self, models: Any) -> None:
        self.current = models


def run(models: Any, values: list[dict[str, Any]], cap: int = 32) -> FakeProducer:
    producer = FakeProducer()
    publisher = Publisher(producer, _NoDedupe(), "flow")
    FlowHandler(Holder(models), publisher, cap)([record(v, i) for i, v in enumerate(values)])
    return producer


class _NoDedupe:
    def filter_new(self, event_ids: Sequence[str]) -> list[bool]:
        return [True] * len(event_ids)

    def mark(self, event_ids: Sequence[str]) -> None:
        return None


def test_features_come_in_feature_list_order(flow_dirs: tuple[Path, Path]) -> None:
    models = load_flow(*flow_dirs)
    message = raw_flow(dst_port=443, protocol=17)
    message["features"] = {"f_a": 1.0, "f_b": 2.0, "f_c": 3.0, "f_d": 4.0}
    row = flows.feature_matrix([message], NAMES)[0]
    assert row.tolist() == [1.0, 2.0, 3.0, 4.0, 443.0, 17.0]
    assert models.features == NAMES


def test_null_and_missing_features_are_nan_and_counted() -> None:
    message = raw_flow()
    message["features"] = {"f_a": None, "f_b": 2.0, "f_c": 3.0}  # f_a null, f_d missing
    before = counter("flow_features_missing_total")
    row = flows.feature_matrix([message], NAMES)[0]
    assert np.isnan(row[0]) and np.isnan(row[3])
    assert counter("flow_features_missing_total") - before == 2


def test_gt_label_is_never_read(flow_dirs: tuple[Path, Path]) -> None:
    models = load_flow(*flow_dirs)
    flow = raw_flow(features={"f_a": 5.0, "f_b": 0.0, "f_c": 0.0, "f_d": 0.0})
    results = []
    for gt in ("BENIGN", "PortScan", None, "unexpected"):
        message = {**flow, "gt_label": gt}
        results.append(run(models, [message]).sent)
    del flow["gt_label"]
    results.append(run(models, [flow]).sent)
    assert all(r == results[0] for r in results) and results[0]


def test_classifier_alert_names_the_attack_class(flow_dirs: tuple[Path, Path]) -> None:
    models = load_flow(*flow_dirs)
    producer = run(models, [raw_flow(features={"f_a": 5.0, "f_b": 0.0, "f_c": 0.0, "f_d": 0.0})])
    topic, key, body, headers = producer.sent[0]
    assert (topic, key, body["label"]) == ("alerts.scored", "10.0.0.5", "PortScan")
    assert body["model_version"] == "flow-clf@1" and body["score"] > 0.5
    assert dict(headers) == {"model.flow-clf": b"flow-clf@1", "model.flow-ae": b"flow-ae@1"}


def test_benign_events_are_not_published(flow_dirs: tuple[Path, Path]) -> None:
    models = load_flow(*flow_dirs)
    assert run(models, [raw_flow()]).sent == []


def test_only_the_autoencoder_fires(flow_dirs: tuple[Path, Path]) -> None:
    models = load_flow(*flow_dirs)
    # f_c is not used by the classifier but dominates the reconstruction error.
    producer = run(models, [raw_flow(features={"f_a": 0.0, "f_b": 0.0, "f_c": 9.0, "f_d": 0.0})])
    body = producer.sent[0][2]
    assert body["label"] == "anomaly" and body["model_version"] == "flow-ae@1"
    assert body["top_features"] == [] and body["anomaly_score"] > 1.5


def test_attack_class_wins_even_when_benign_is_the_argmax(flow_dirs: tuple[Path, Path]) -> None:
    models = load_flow(*flow_dirs)
    probabilities = np.array([0.5, 0.2, 0.3])
    assert models.attack_class(probabilities) == 2


def test_alert_ts_and_ids_come_from_the_raw_event(flow_dirs: tuple[Path, Path]) -> None:
    models = load_flow(*flow_dirs)
    message = raw_flow(features={"f_a": 5.0, "f_b": 0.0, "f_c": 0.0, "f_d": 0.0})
    body = run(models, [message]).sent[0][2]
    assert body["ts"] == message["ts"] and body["source_event_id"] == message["event_id"]
    assert body["source"] == "flow-scorer" and body["kind"] == "flow" and body["host"] is None


def test_a_batch_is_scored_by_one_model_version(flow_dirs: tuple[Path, Path]) -> None:
    models = load_flow(*flow_dirs)
    values = [raw_flow(features={"f_a": 5.0, "f_b": 0.0, "f_c": 0.0, "f_d": 0.0}) for _ in range(3)]
    versions = {sent[2]["model_version"] for sent in run(models, values).sent}
    assert versions == {"flow-clf@1"}
