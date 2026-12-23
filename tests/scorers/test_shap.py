from __future__ import annotations

from pathlib import Path

import numpy as np
from prometheus_client import REGISTRY

from tests.scorers.stubs import F, load_flow, raw_flow
from tests.scorers.test_flows import run


def test_contributions_plus_bias_equal_the_raw_margin(flow_dirs: tuple[Path, Path]) -> None:
    models = load_flow(*flow_dirs)
    rng = np.random.default_rng(1)
    x = rng.normal(size=(20, F)).astype(np.float32)
    contributions = models.booster.predict(x, pred_contrib=True)
    margin = models.booster.predict(x, raw_score=True)
    width = F + 1
    for k in range(margin.shape[1]):
        block = contributions[:, k * width : (k + 1) * width]
        assert np.allclose(block.sum(axis=1), margin[:, k], atol=1e-6)


def test_top_features_are_the_five_largest_by_magnitude(flow_dirs: tuple[Path, Path]) -> None:
    models = load_flow(*flow_dirs)
    x = np.array([[3.0, 0.0, 0.5, -0.5, 80.0, 6.0]], dtype=np.float32)
    top = models.explain(x, [1])[0]
    assert len(top) == 5
    magnitudes = [abs(item["contribution"]) for item in top]
    assert magnitudes == sorted(magnitudes, reverse=True)
    assert {"name", "value", "contribution"} == set(top[0])
    by_name = {item["name"]: item["value"] for item in top}
    assert by_name.get("f_a", 3.0) == 3.0


def test_a_nan_value_is_reported_as_null(flow_dirs: tuple[Path, Path]) -> None:
    models = load_flow(*flow_dirs)
    x = np.full((1, F), np.nan, dtype=np.float32)
    values = {item["value"] for item in models.explain(x, [1])[0]}
    assert values == {None}


def test_alerts_carry_top_features(flow_dirs: tuple[Path, Path]) -> None:
    models = load_flow(*flow_dirs)
    producer = run(models, [raw_flow(features={"f_a": 5.0, "f_b": 0.0, "f_c": 0.0, "f_d": 0.0})])
    top = producer.sent[0][2]["top_features"]
    assert 1 <= len(top) <= 5


def test_the_cap_limits_explained_alerts_and_counts_the_rest(
    flow_dirs: tuple[Path, Path],
) -> None:
    models = load_flow(*flow_dirs)
    values = [raw_flow(features={"f_a": 5.0, "f_b": 0.0, "f_c": 0.0, "f_d": 0.0}) for _ in range(5)]
    before = REGISTRY.get_sample_value("shap_skipped_total") or 0.0
    producer = run(models, values, cap=2)
    explained = [bool(sent[2]["top_features"]) for sent in producer.sent]
    assert explained == [True, True, False, False, False]
    assert (REGISTRY.get_sample_value("shap_skipped_total") or 0.0) - before == 3
