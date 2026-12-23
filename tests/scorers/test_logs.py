from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from prometheus_client import REGISTRY
from scorers import bundle, logs
from scorers.service import LogHandler, Publisher
from sentinel_common import logmask

from tests.scorers.stubs import FakeProducer, bgl_line, load_log, make_log, raw_log, record
from tests.scorers.test_flows import _NoDedupe


def value(name: str) -> float:
    return REGISTRY.get_sample_value(name) or 0.0


class Holder:
    def __init__(self, model: Any) -> None:
        self.current = model


def run(model: Any, values: list[dict[str, Any]]) -> FakeProducer:
    producer = FakeProducer()
    handler = LogHandler(Holder(model), Publisher(producer, _NoDedupe(), "log"), frozenset({"BGL"}))
    handler([record(v, i) for i, v in enumerate(values)])
    return producer


def test_the_message_is_what_training_normalised(log_dir: Path) -> None:
    line = bgl_line("fatal error 42")
    assert logmask.normalize("BGL", line) == "RAS KERNEL fatal error <NUM>"
    model = load_log(log_dir)
    probabilities, _ = model.score([("BGL", line)])
    assert probabilities[0] > 0.5


def test_a_fatal_line_alerts_and_an_ok_line_does_not(log_dir: Path) -> None:
    model = load_log(log_dir)
    producer = run(model, [raw_log("fatal error 1"), raw_log("info ok")])
    assert len(producer.sent) == 1
    _topic, key, body, headers = producer.sent[0]
    assert key == "R02-M1-N0-C:J12-U11" and body["src_ip"] is None
    assert (body["label"], body["kind"], body["anomaly_score"]) == ("anomaly", "log", None)
    assert body["model_version"] == "log-clf@1" and body["top_features"] == []
    assert headers == [("model.log-clf", b"log-clf@1")]


def test_a_repeated_message_hits_the_cache(log_dir: Path) -> None:
    model = load_log(log_dir)
    before_hits, before_models = value("log_cache_hits_total"), value("log_model_messages_total")
    # Numbers are masked, so these three lines are one template.
    model.score([("BGL", bgl_line(f"fatal error {n}")) for n in (1, 2, 3)])
    model.score([("BGL", bgl_line("fatal error 9"))])
    assert value("log_model_messages_total") - before_models == 1
    assert value("log_cache_hits_total") - before_hits == 1


def test_unique_misses_go_to_the_model_once_per_batch(log_dir: Path) -> None:
    model = load_log(log_dir)
    calls = []
    inner = model.session

    class Spy:
        def run(self, *args: Any) -> Any:
            calls.append(len(args[1]["input_ids"]))
            return inner.run(*args)

    model.session = Spy()
    model.score(
        [
            ("BGL", bgl_line("fatal error 1")),
            ("BGL", bgl_line("info ok")),
            ("BGL", bgl_line("fatal error 2")),
            ("BGL", bgl_line("info ok")),
        ]
    )
    assert calls == [2]  # two unique messages, one ONNX call


def test_cache_off_still_deduplicates_inside_a_batch(log_dir: Path) -> None:
    model = load_log(log_dir, cache_size=None)
    before = value("log_model_messages_total")
    model.score([("BGL", bgl_line(f"fatal error {n}")) for n in range(4)])
    model.score([("BGL", bgl_line("fatal error 7"))])
    assert value("log_model_messages_total") - before == 2  # once per batch, never cached


def test_a_new_model_starts_with_an_empty_cache(log_dir: Path, tmp_path: Path) -> None:
    first = load_log(log_dir)
    first.score([("BGL", bgl_line("fatal error 1"))])
    assert len(first.cache) == 1
    second = load_log(make_log(tmp_path / "v2", version="v2"))
    assert len(second.cache) == 0


def test_the_cache_evicts_the_least_recently_used() -> None:
    cache = logs.TemplateCache(2)
    cache.put(b"a", 0.1)
    cache.put(b"b", 0.2)
    cache.get(b"a")
    cache.put(b"c", 0.3)
    assert cache.get(b"b") is None and cache.get(b"a") == 0.1 and len(cache) == 2


def test_other_datasets_are_skipped_and_counted(log_dir: Path) -> None:
    model = load_log(log_dir)
    before = (
        REGISTRY.get_sample_value(
            "scorer_skipped_total", {"scorer": "log", "reason": "unsupported_dataset"}
        )
        or 0.0
    )
    producer = run(model, [raw_log("fatal error", dataset="OpenSSH")])
    after = REGISTRY.get_sample_value(
        "scorer_skipped_total", {"scorer": "log", "reason": "unsupported_dataset"}
    )
    assert producer.sent == [] and after is not None and after - before == 1


def test_another_normalizer_is_refused(tmp_path: Path) -> None:
    folder = make_log(tmp_path / "log", normalizer="something.else")
    with pytest.raises(bundle.BundleError, match="normalizer"):
        load_log(folder)


def test_probabilities_are_a_float64_softmax() -> None:
    logits = np.array([[0.0, 0.0], [10.0, -10.0]], dtype=np.float32)
    p = logs.anomaly_probability(logits)
    assert p.dtype == np.float64 and p[0] == 0.5 and p[1] < 1e-8
