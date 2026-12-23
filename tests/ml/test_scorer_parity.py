"""The scorers repeat a few lines of training code. This pins them to it, on the dry-run bundles."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from scorers import flows as scorer_flows
from scorers import logs as scorer_logs
from sentinel_ml.flows import scoring as training_flows
from sentinel_ml.logs import scoring as training_logs

BUNDLES = Path("ml/artifacts/_dryrun")

pytestmark = [
    pytest.mark.ml,
    pytest.mark.skipif(not (BUNDLES / "flow-clf").is_dir(), reason="no dry-run bundles"),
]


def load(name: str) -> dict[str, Any]:
    with np.load(BUNDLES / name / "parity_sample.npz") as stored:
        return {key: stored[key] for key in stored.files}


def read(name: str, file: str) -> dict[str, Any]:
    import json

    data: dict[str, Any] = json.loads((BUNDLES / name / file).read_text(encoding="utf-8"))
    return data


def test_calibration_and_the_alert_decision_equal_training() -> None:
    probabilities = load("flow-clf")["probabilities"]
    recon = load("flow-ae")["recon_error"]
    knots = read("flow-clf", "calibration.json")
    thresholds = read("flow-clf", "thresholds.json")

    expected = training_flows.calibrate(training_flows.p_attack(probabilities), knots)
    # The scorer's lines, exactly as they are in FlowModels.decide:
    attack = np.clip(1.0 - np.asarray(probabilities, dtype=np.float64)[:, 0], 0.0, 1.0)
    actual = np.interp(attack, np.asarray(knots["x"]), np.asarray(knots["y"]))
    assert np.array_equal(expected, actual)

    tau1, tau2 = thresholds["tau1"], thresholds["tau2"]
    training_alert = (expected > tau1) | (np.asarray(recon, dtype=np.float64) > tau2)
    assert np.array_equal(
        training_alert, (actual > tau1) | (np.asarray(recon, dtype=np.float64) > tau2)
    )


def test_the_scorer_loads_the_real_dry_run_pair_and_decides_like_training() -> None:
    from scorers.reloader import Member

    members = {
        "clf": Member("dryrun-flow-clf", "1", BUNDLES / "flow-clf"),
        "ae": Member("dryrun-flow-ae", "1", BUNDLES / "flow-ae"),
    }
    models = scorer_flows.load_models(members, "clf", "ae", 1)
    features = load("flow-clf")["features"]
    decision = models.decide(features)
    probabilities = load("flow-clf")["probabilities"]
    assert np.allclose(decision.probabilities, probabilities, atol=1e-5)
    expected = training_flows.calibrate(
        training_flows.p_attack(decision.probabilities), read("flow-clf", "calibration.json")
    )
    assert np.array_equal(decision.calibrated, expected)


def test_log_probabilities_equal_training() -> None:
    logits = load("log-clf")["logits"]
    assert np.array_equal(
        scorer_logs.anomaly_probability(logits), training_logs.anomaly_probability(logits)
    )
