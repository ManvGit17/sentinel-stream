"""Score flows: classifier + autoencoder, the alert decision, labels and SHAP (ADR 0013, 0016).

The decision is the one `sentinel_ml.flows.scoring` uses in evaluation (pinned by a test):
  calibrated = interp(p_attack, knots);  alert = calibrated > tau1  OR  recon_error > tau2
`gt_label` is never read.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import lightgbm as lgb
import numpy as np

from scorers import bundle, metrics
from scorers.reloader import Member

log = logging.getLogger(__name__)

Array = np.ndarray[Any, Any]
TOP_FEATURES = 5
BENIGN = "BENIGN"
ANOMALY = "anomaly"
TOP_LEVEL = ("dst_port", "protocol")  # the raw message carries these outside `features`


@dataclass(frozen=True)
class Decision:
    """The decision for one batch (arrays of length N)."""

    calibrated: Array
    recon: Array
    probabilities: Array
    by_classifier: Array
    by_autoencoder: Array

    @property
    def alerted(self) -> Array:
        return np.asarray(self.by_classifier | self.by_autoencoder)


@dataclass(frozen=True)
class FlowModels:
    clf: Any  # onnxruntime.InferenceSession
    ae: Any
    booster: lgb.Booster
    features: list[str]
    classes: list[str]
    knots_x: Array
    knots_y: Array
    tau1: float
    tau2: float
    clf_version: str  # "<name>@<version>", as it goes into alerts
    ae_version: str

    def decide(self, matrix: Array) -> Decision:
        probabilities = self.clf.run(["probabilities"], {"features": matrix})[0]
        recon = self.ae.run(["recon_error"], {"features": matrix})[0]
        attack = np.clip(1.0 - np.asarray(probabilities, dtype=np.float64)[:, 0], 0.0, 1.0)
        calibrated = np.interp(attack, self.knots_x, self.knots_y)
        return Decision(
            calibrated=calibrated,
            recon=np.asarray(recon, dtype=np.float64),
            probabilities=np.asarray(probabilities, dtype=np.float64),
            by_classifier=calibrated > self.tau1,
            by_autoencoder=np.asarray(recon, dtype=np.float64) > self.tau2,
        )

    def attack_class(self, probabilities: Array) -> int:
        """Index of the most likely attack class, even when BENIGN is the overall argmax."""
        return 1 + int(np.argmax(probabilities[1:]))

    def explain(self, matrix: Array, class_index: Sequence[int]) -> list[list[dict[str, Any]]]:
        """Top features per row for the class in `class_index`, in raw-margin (log-odds) space."""
        width = len(self.features) + 1  # contributions per class, then the bias
        contributions = self.booster.predict(matrix, pred_contrib=True)
        rows = []
        for i, (row, k) in enumerate(zip(contributions, class_index, strict=True)):
            block = row[k * width : (k + 1) * width - 1]
            top = np.argsort(-np.abs(block), kind="stable")[:TOP_FEATURES]
            value = matrix[i]
            rows.append(
                [
                    {
                        "name": self.features[j],
                        "value": None if math.isnan(value[j]) else float(value[j]),
                        "contribution": float(block[j]),
                    }
                    for j in top
                ]
            )
        return rows


def feature_matrix(values: Sequence[Mapping[str, Any]], names: Sequence[str]) -> Array:
    """float32 [N, F] in `names` order. A null or absent feature is NaN (the graphs accept it)."""
    matrix = np.full((len(values), len(names)), np.nan, dtype=np.float32)
    missing = 0
    for i, message in enumerate(values):
        features = message["features"]
        for j, name in enumerate(names):
            value = message.get(name) if name in TOP_LEVEL else features.get(name)
            if value is None:
                missing += 1
            else:
                matrix[i, j] = value
    if missing:
        metrics.FEATURES_MISSING.inc(missing)
    return matrix


def load_models(
    members: Mapping[str, Member], clf_key: str, ae_key: str, threads: int
) -> FlowModels:
    """Open, check and warm up the pair. Raises BundleError if anything is wrong."""
    clf_dir, ae_dir = members[clf_key].folder, members[ae_key].folder
    clf_manifest, ae_manifest = bundle.load_manifest(clf_dir), bundle.load_manifest(ae_dir)
    for name in ("feature_list.json", "thresholds.json"):
        if clf_manifest["files"].get(name) != ae_manifest["files"].get(name):
            raise bundle.BundleError(
                f"{clf_key} and {ae_key} were not trained together: {name} differs"
            )
    features: list[str] = bundle.read_json(clf_dir / "feature_list.json")
    classes: list[str] = bundle.read_json(clf_dir / "classes.json")
    calibration = bundle.read_json(clf_dir / "calibration.json")
    thresholds = bundle.read_json(clf_dir / "thresholds.json")
    if features[-2:] != list(TOP_LEVEL) or classes[0] != BENIGN:
        raise bundle.BundleError("feature_list.json or classes.json has an unexpected layout")

    clf = bundle.open_session(clf_dir / "model.onnx", threads)
    bundle.check_signature(
        clf,
        {"features": bundle.FLOAT},
        {"label": bundle.INT64, "probabilities": bundle.FLOAT},
        len(features),
    )
    ae = bundle.open_session(ae_dir / "model.onnx", threads)
    bundle.check_signature(
        ae, {"features": bundle.FLOAT}, {"recon_error": bundle.FLOAT}, len(features)
    )
    bundle.check_outputs(clf_dir, clf, "probabilities")
    bundle.check_outputs(ae_dir, ae, "recon_error")
    booster = lgb.Booster(model_file=str(clf_dir / "model.txt"))
    if booster.num_feature() != len(features) or booster.num_model_per_iteration() != len(classes):
        raise bundle.BundleError("model.txt does not match feature_list.json and classes.json")
    return FlowModels(
        clf=clf,
        ae=ae,
        booster=booster,
        features=features,
        classes=classes,
        knots_x=np.asarray(calibration["x"], dtype=np.float64),
        knots_y=np.asarray(calibration["y"], dtype=np.float64),
        tau1=float(thresholds["tau1"]),
        tau2=float(thresholds["tau2"]),
        clf_version=members[clf_key].label,
        ae_version=members[ae_key].label,
    )
