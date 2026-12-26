"""Recompute every detection metric from the shipped ONNX files and write the report.

uv run --group ml python -m eval.detection.evaluate            # -> eval/detection/report.md
uv run --group ml python -m eval.detection.evaluate --dryrun   # -> dryrun_report.md (ignored)
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np
import polars as pl
from sentinel_ml import bundle, config
from sentinel_ml.export import parity
from sentinel_ml.flows import scoring
from sentinel_ml.logs import scoring as log_scoring
from sentinel_ml.stages import read_json
from skl2onnx import convert_sklearn
from skl2onnx.common.data_types import FloatTensorType
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import precision_recall_curve
from sklearn.model_selection import train_test_split
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from tokenizers import Tokenizer

from eval.detection import latency
from eval.detection.data_report import table

matplotlib.use("Agg")
import matplotlib.pyplot as plt

log = logging.getLogger("eval.detection")

Array = np.ndarray[Any, Any]

HERE = Path(__file__).resolve().parent
BASELINE_ROWS = 300_000
TOLERANCE = 0.001
MODELS = ("flow-clf", "flow-clf-holdout", "flow-ae", "log-clf")


def squash(x: Array) -> Array:
    clean = np.nan_to_num(x, nan=0.0)
    return np.asarray(np.sign(clean) * np.log1p(np.abs(clean)), dtype=np.float32)


def num(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.4f}"


def cross_check(name: str, recorded: Any, recomputed: Any) -> list[str]:
    """Numeric leaves present in both must agree within TOLERANCE."""
    if isinstance(recorded, dict) and isinstance(recomputed, dict):
        found: list[str] = []
        for key in recorded.keys() & recomputed.keys():
            found += cross_check(f"{name}.{key}", recorded[key], recomputed[key])
        return found
    if isinstance(recorded, int | float) and isinstance(recomputed, int | float):
        if abs(recorded - recomputed) > TOLERANCE:
            return [f"{name}: bundle {recorded:.5f}, recomputed {recomputed:.5f}"]
    elif (recorded is None) != (recomputed is None):
        return [f"{name}: bundle {recorded}, recomputed {recomputed}"]
    return []


def baseline_probabilities(
    train: pl.DataFrame, test_x: Array, features: list[str], classes: Sequence[str], work: Path
) -> Array:
    """Multinomial logistic regression on the same features, exported and scored as ONNX."""
    train = train.filter(pl.col("class").is_in(list(classes)))
    y = train["class"].to_numpy().astype(str)
    keep = np.arange(len(y))
    if len(y) > BASELINE_ROWS:
        keep, _ = train_test_split(
            keep, train_size=BASELINE_ROWS, stratify=y, random_state=config.SEED
        )
    x = squash(train.select(features).to_numpy().astype(np.float32)[keep])
    codes = np.array([classes.index(name) for name in y[keep]])
    model = make_pipeline(StandardScaler(), LogisticRegression(max_iter=200))
    model.fit(x, codes)
    exported = convert_sklearn(
        model,
        initial_types=[("features", FloatTensorType([None, len(features)]))],
        options={id(model[-1]): {"zipmap": False}},
    )
    work.mkdir(parents=True, exist_ok=True)
    path = work / "baseline_lr.onnx"
    path.write_bytes(exported.SerializeToString())
    return parity.run_onnx(path, {"features": squash(test_x)}, "probabilities")


def flow_sections(
    data: Path, artifacts: Path, command: str, plots: Path
) -> tuple[list[str], list[str]]:
    train = pl.read_parquet(data / "flows" / "train.parquet")
    test = pl.read_parquet(data / "flows" / "test.parquet")
    truth = test["class"].to_numpy().astype(str)
    clf, hold, ae = (artifacts / name for name in ("flow-clf", "flow-clf-holdout", "flow-ae"))
    features: list[str] = read_json(clf / "feature_list.json")
    classes: list[str] = read_json(clf / "classes.json")
    hold_classes: list[str] = read_json(hold / "classes.json")
    x = test.select(features).to_numpy().astype(np.float32)
    feeds = {"features": x}
    probs = parity.run_onnx(clf / "model.onnx", feeds, "probabilities")
    hold_probs = parity.run_onnx(hold / "model.onnx", feeds, "probabilities")
    errors = parity.run_onnx(ae / "model.onnx", feeds, "recon_error")
    knots = read_json(clf / "calibration.json")
    limits = read_json(clf / "thresholds.json")
    hold_limits = read_json(hold / "thresholds.json")
    calibrated = scoring.calibrate(scoring.p_attack(probs), knots)
    hold_calibrated = scoring.calibrate(
        scoring.p_attack(hold_probs), read_json(hold / "calibration.json")
    )

    model = scoring.classifier_metrics(truth, probs, classes)
    base = scoring.classifier_metrics(
        truth, baseline_probabilities(train, x, features, classes, artifacts / "_eval"), classes
    )
    calibration = scoring.calibration_metrics(truth, probs, knots)
    point = scoring.operating_point(truth, calibrated, errors, limits["tau1"], limits["tau2"])
    held_out = scoring.held_out_recall(
        truth, hold_calibrated, errors, hold_limits["tau1"], hold_limits["tau2"]
    )

    recorded = {name: read_json(artifacts / name / "metrics.json") for name in MODELS[:3]}
    mismatches = cross_check(
        "flow-clf",
        recorded["flow-clf"],
        {"test": model, "calibration": calibration, "operating_point": point},
    )
    mismatches += cross_check(
        "flow-clf-holdout",
        recorded["flow-clf-holdout"],
        {
            "test": scoring.classifier_metrics(truth, hold_probs, hold_classes),
            "held_out_recall": held_out,
        },
    )
    mismatches += cross_check(
        "flow-ae",
        recorded["flow-ae"],
        {"operating_point": {"autoencoder": point["autoencoder"]}},
    )

    keys = ("precision", "recall", "f1", "pr_auc")
    header = ["Class", "Test rows"]
    header += [f"{who} {key}" for who in ("LR", "LightGBM") for key in ("P", "R", "F1", "PR-AUC")]
    rows = [
        [name, f"{model['per_class'][name]['support']:,}"]
        + [num(base["per_class"][name][k]) for k in keys]
        + [num(model["per_class"][name][k]) for k in keys]
        for name in classes
    ]
    for label, key in (("**Macro**", "macro"), ("**Attack vs benign**", "binary")):
        support = model[key].get("support")
        rows.append(
            [label, f"{support:,}" if support is not None else ""]
            + [num(base[key][k]) for k in keys]
            + [num(model[key][k]) for k in keys]
        )

    confusion = np.zeros((len(classes), len(classes)))
    known = np.isin(truth, classes)
    true_codes = np.array([classes.index(n) for n in truth[known]])
    np.add.at(confusion, (true_codes, probs[known].argmax(1)), 1)
    plots.mkdir(parents=True, exist_ok=True)
    figure, axis = plt.subplots(figsize=(8, 7))
    axis.imshow(confusion / np.maximum(confusion.sum(1, keepdims=True), 1), cmap="Blues")
    axis.set_xticks(range(len(classes)), classes, rotation=60, ha="right")
    axis.set_yticks(range(len(classes)), classes)
    axis.set_xlabel("Predicted")
    axis.set_ylabel("True (rows sum to 1)")
    figure.tight_layout()
    figure.savefig(plots / "flows_confusion.png", dpi=100)
    plt.close(figure)

    random_f1 = recorded["flow-clf"]["random_split_macro_f1"]
    lines = ["## Flows: baseline vs model", "", f"`{command}`", ""]
    lines += [
        "Test split (last 20% of each day and class). Per-class and macro rows cover the model's "
        "classes; attack vs benign also counts the rare classes (Heartbleed, Infiltration) as "
        "attack. LR is multinomial logistic regression on the same features.",
        "",
    ]
    lines += table(header, rows)
    lines += [f"![Confusion matrix]({plots.name}/flows_confusion.png)", ""]
    lines += ["## Calibration", "", f"`{command}`", ""]
    lines += table(
        ["p_attack on test", "Brier", "ECE (15 bins)"],
        [
            ["before isotonic", num(calibration["brier_before"]), num(calibration["ece_before"])],
            ["after isotonic", num(calibration["brier_after"]), num(calibration["ece_after"])],
        ],
    )
    lines += ["## Operating point", "", f"`{command}`", ""]
    lines += [
        f"tau1 = {limits['tau1']:.6g} (calibrated p_attack), tau2 = {limits['tau2']:.6g} "
        "(reconstruction error), both chosen on val.",
        "",
    ]
    lines += table(
        ["Detector", "Test false-positive rate", "Test recall (all attacks)"],
        [[name, num(v["fpr"]), num(v["recall"])] for name, v in point.items()],
    )
    lines += ["## Held-out family (Slowloris + Slowhttptest)", "", f"`{command}`", ""]
    lines += [
        f"{held_out['rows']:,} test flows. The classifier here never saw either class "
        "(`flow-clf-holdout`).",
        "",
    ]
    lines += table(
        ["Detector", "Recall"],
        [
            ["classifier only", num(held_out["classifier"])],
            ["autoencoder only", num(held_out["autoencoder"])],
            ["ensemble", num(held_out["ensemble"])],
        ],
    )
    lines += ["## Leakage gap", "", f"`{command}`", ""]
    lines += table(
        ["Split", "Macro-F1", "Source"],
        [
            ["temporal", num(model["macro"]["f1"]), "recomputed here from the ONNX file"],
            ["random", num(random_f1), "read from the flows bundle's metrics.json"],
        ],
    )
    return lines, mismatches


def encode(tokenizer: Tokenizer, messages: list[str]) -> dict[str, Array]:
    encoded = tokenizer.encode_batch(messages)
    return {
        "input_ids": np.array([e.ids for e in encoded], dtype=np.int64),
        "attention_mask": np.array([e.attention_mask for e in encoded], dtype=np.int64),
    }


def log_logits(path: Path, tokenizer: Tokenizer, messages: list[str]) -> Array:
    size = log_scoring.BATCH_ROWS  # as in training: int8 results depend on the batch
    batches = [encode(tokenizer, messages[i : i + size]) for i in range(0, len(messages), size)]
    return parity.run_onnx_batches(path, batches, "logits")


def load_tokenizer(folder: Path) -> Tokenizer:
    preprocess = read_json(folder / "preprocess.json")
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=preprocess["max_length"])
    tokenizer.enable_padding(pad_id=preprocess["pad_token_id"])
    return tokenizer


def log_sections(
    data: Path, artifacts: Path, command: str, plots: Path, dry: bool
) -> tuple[list[str], list[str]]:
    train = pl.read_parquet(data / "logs" / "train.parquet")
    test = pl.read_parquet(data / "logs" / "test.parquet")
    unseen = log_scoring.unseen_mask(train, test)
    if dry:
        test, unseen = log_scoring.dry_test(test, unseen)
    folder = artifacts / "log-clf"
    tokenizer = load_tokenizer(folder)
    messages = test["message"].to_list()

    vectoriser = TfidfVectorizer(ngram_range=(1, 2), min_df=2)
    baseline = LogisticRegression(class_weight="balanced", max_iter=1000, random_state=config.SEED)
    baseline.fit(
        vectoriser.fit_transform(train["message"].to_list()),
        train["label"].to_numpy(),
        sample_weight=train["count"].to_numpy(),
    )
    base_score = baseline.predict_proba(vectoriser.transform(messages))[:, 1]
    scores = {"TF-IDF + LR": (base_score, (base_score > 0.5).astype(int))}
    for name, file in (
        ("DistilBERT fp32", "model_fp32.onnx"),
        ("DistilBERT int8", "model_int8.onnx"),
    ):
        logits = log_logits(folder / file, tokenizer, messages)
        scores[name] = (log_scoring.anomaly_probability(logits), logits.argmax(1))
    results = {
        name: log_scoring.evaluate(test, score, predicted, unseen)
        for name, (score, predicted) in scores.items()
    }
    recorded = read_json(folder / "metrics.json")["test"]
    mismatches = cross_check("log-clf.fp32", recorded["fp32_native"], results["DistilBERT fp32"])
    mismatches += cross_check("log-clf.int8", recorded["int8"], results["DistilBERT int8"])

    plots.mkdir(parents=True, exist_ok=True)
    figure, axis = plt.subplots(figsize=(6, 5))
    for name, (score, _) in scores.items():
        precision, recall, _ = precision_recall_curve(
            test["label"].to_numpy(), score, sample_weight=test["count"].to_numpy()
        )
        axis.plot(recall, precision, label=name)
    axis.set_xlabel("Recall (anomaly lines)")
    axis.set_ylabel("Precision")
    axis.legend()
    figure.tight_layout()
    figure.savefig(plots / "logs_pr_curve.png", dpi=100)
    plt.close(figure)

    lines = ["## Logs: TF-IDF vs DistilBERT", "", f"`{command}`", ""]
    for title, view in (("All test lines", "all_lines"), ("Unseen messages", "unseen_messages")):
        lines += [f"### {title}", ""]
        lines += table(
            ["Model", "Precision", "Recall", "F1", "PR-AUC", "Anomaly lines"],
            [
                [
                    name,
                    *(num(r[view][k]) for k in ("precision", "recall", "f1", "pr_auc")),
                    f"{r[view]['support']:,}",
                ]
                for name, r in results.items()
            ],
        )
    lines += [f"![Precision-recall]({plots.name}/logs_pr_curve.png)", ""]

    lines += ["### Size and latency", "", f"`{command}`", ""]
    lines += [f"Laptop observations, not a benchmark. CPU: {latency.cpu()}.", ""]
    rows = []
    for name, file in (("log-clf fp32", "model_fp32.onnx"), ("log-clf int8", "model_int8.onnx")):
        size = (folder / file).stat().st_size / 1024**2
        for batch in (1, 32):
            sample = (messages * (batch // max(len(messages), 1) + 1))[:batch]
            timed = latency.measure(folder / file, encode(tokenizer, sample))
            rows.append(
                [name, batch, f"{size:.1f}", f"{timed['p50_ms']:.2f}", f"{timed['p95_ms']:.2f}"]
            )
    flow_test = pl.read_parquet(data / "flows" / "test.parquet")
    for name in ("flow-clf", "flow-ae"):
        features = read_json(artifacts / "flow-clf" / "feature_list.json")
        x = flow_test.select(features).head(64).to_numpy().astype(np.float32)
        path = artifacts / name / "model.onnx"
        timed = latency.measure(path, {"features": x})
        rows.append(
            [
                name,
                len(x),
                f"{path.stat().st_size / 1024**2:.1f}",
                f"{timed['p50_ms']:.2f}",
                f"{timed['p95_ms']:.2f}",
            ]
        )
    lines += table(["Model", "Batch", "Size (MiB)", "p50 ms per batch", "p95 ms per batch"], rows)
    return lines, mismatches


def bundle_table(artifacts: Path, command: str) -> list[str]:
    rows = []
    for name in MODELS:
        manifest = bundle.verify_bundle(artifacts / name)
        for file, digest in manifest["files"].items():
            if file.endswith((".onnx", ".txt")):
                rows.append([name, manifest["version_tag"], file, f"`{digest}`"])
    heading = ["## Bundles evaluated", "", f"`{command}`", ""]
    return [*heading, *table(["Model", "Version", "File", "sha256"], rows)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate the shipped detection models.")
    parser.add_argument("--dryrun", action="store_true")
    args = parser.parse_args(argv)
    config.setup_logging()
    data = Path("data/processed/_dryrun" if args.dryrun else "data/processed")
    artifacts = Path("ml/artifacts/_dryrun" if args.dryrun else "ml/artifacts")
    command = "uv run --group ml python -m eval.detection.evaluate" + (
        " --dryrun" if args.dryrun else ""
    )
    plots = HERE / ("dryrun_plots" if args.dryrun else "plots")
    lines = ["# Detection report", ""]
    if args.dryrun:
        lines += ["**DRY RUN — not results.** Tiny samples and barely trained models.", ""]
    lines += ["Generated by `eval/detection/evaluate.py`; do not edit by hand.", ""]
    lines += bundle_table(artifacts, command)
    flows, flow_mismatches = flow_sections(data, artifacts, command, plots)
    logs, log_mismatches = log_sections(data, artifacts, command, plots, args.dryrun)
    lines += flows + logs
    target = HERE / ("dryrun_report.md" if args.dryrun else "report.md")
    mismatches = flow_mismatches + log_mismatches
    if mismatches:
        print("metrics differ from the bundles:\n  " + "\n  ".join(mismatches), file=sys.stderr)
        return 1
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {target}; cross-check against bundle metrics passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
