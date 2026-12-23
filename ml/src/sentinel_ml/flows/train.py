"""Train the flow classifier and autoencoder, export to ONNX, check parity and bundle.

python -m sentinel_ml.flows.train    # DATA_DIR, OUT_DIR, DRY_RUN from the environment
"""

from __future__ import annotations

import logging
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
import polars as pl
import torch
from imblearn.over_sampling import SMOTE
from onnxmltools.convert import convert_lightgbm
from onnxmltools.convert.common.data_types import FloatTensorType
from sklearn.metrics import f1_score
from sklearn.model_selection import train_test_split

from sentinel_ml import bundle, config
from sentinel_ml.export import parity
from sentinel_ml.flows import autoencoder, labels, prepare, scoring
from sentinel_ml.stages import Stages, read_json, write_json

log = logging.getLogger("flows.train")

Array = np.ndarray[Any, Any]

LGB_PARAMS: dict[str, Any] = {
    "objective": "multiclass",
    "metric": "multi_logloss",
    "num_leaves": 63,
    "learning_rate": 0.05,
    "feature_fraction": 0.8,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "min_child_samples": 50,
    "seed": config.SEED,
    "deterministic": True,
    "force_row_wise": True,
    "num_threads": 0,
    "verbosity": -1,
}
MAX_ROUNDS = 3000
DRY_ROUNDS = 30
EARLY_STOPPING = 100
WEIGHT_CAP = 50.0
SMOTE_TARGET = 20_000
DRY_CAP_ROWS = 50_000
PARITY_ROWS = 5_000
ONNX_OPSET = 15  # the newest onnxmltools 1.17 converts to


@dataclass
class Split:
    x: Array  # float32 [N, F]
    y: Array  # class names
    day: Array


def load_split(folder: Path, name: str, features: Sequence[str], dry: bool) -> Split:
    frame = pl.read_parquet(folder / f"{name}.parquet")
    if dry and frame.height > DRY_CAP_ROWS:  # a dry run over the full parquet (on Kaggle)
        frame = prepare.dry_sample(frame, ["day", "class"])
    return Split(
        x=frame.select(features).to_numpy().astype(np.float32),
        y=frame["class"].to_numpy().astype(str),
        day=frame["day"].to_numpy().astype(str),
    )


def encode(y: Array, classes: Sequence[str]) -> Array:
    index = {name: i for i, name in enumerate(classes)}
    return np.fromiter((index[name] for name in y), dtype=np.int32, count=len(y))


def class_weights(codes: Array, count: int) -> Array:
    """scikit-learn's "balanced" weights, capped."""
    sizes = np.bincount(codes, minlength=count)
    return np.asarray(np.minimum(len(codes) / (count * np.maximum(sizes, 1)), WEIGHT_CAP))


def oversample(x: Array, codes: Array, target: int = SMOTE_TARGET) -> tuple[Array, Array]:
    """SMOTE every class under `target` rows up to `target`. SMOTE needs finite values."""
    sizes = np.bincount(codes)
    wanted = {i: target for i, n in enumerate(sizes) if 0 < n < target}
    if not wanted:
        return x, codes
    neighbours = min(5, int(min(sizes[i] for i in wanted)) - 1)
    sampler = SMOTE(sampling_strategy=wanted, k_neighbors=neighbours, random_state=config.SEED)
    new_x, new_codes = sampler.fit_resample(np.nan_to_num(x, nan=0.0), codes)
    return np.asarray(new_x, dtype=np.float32), np.asarray(new_codes, dtype=np.int32)


def fit_classifier(
    train: Split, val: Split, classes: Sequence[str], method: str, dry: bool
) -> tuple[lgb.Booster, float]:
    """Train on rows of `classes`; returns the booster and its val macro-F1."""
    keep_train = np.isin(train.y, classes)
    keep_val = np.isin(val.y, classes)
    x, codes = train.x[keep_train], encode(train.y[keep_train], classes)
    x_val, val_codes = val.x[keep_val], encode(val.y[keep_val], classes)
    weight = None
    if method == "class_weight":
        weight = class_weights(codes, len(classes))[codes]
    else:
        x, codes = oversample(x, codes)
    params = {**LGB_PARAMS, "num_class": len(classes)}
    train_set = lgb.Dataset(x, label=codes, weight=weight)
    booster = lgb.train(
        params,
        train_set,
        num_boost_round=DRY_ROUNDS if dry else MAX_ROUNDS,
        valid_sets=[lgb.Dataset(x_val, label=val_codes, reference=train_set)],
        callbacks=[lgb.early_stopping(EARLY_STOPPING), lgb.log_evaluation(50)],
    )
    predicted = probabilities(booster, x_val).argmax(axis=1)
    return booster, float(f1_score(val_codes, predicted, average="macro"))


def probabilities(booster: lgb.Booster, x: Array) -> Array:
    return np.asarray(booster.predict(x, num_iteration=booster.best_iteration or None))


def save_booster(booster: lgb.Booster, path: Path) -> None:
    booster.save_model(path, num_iteration=booster.best_iteration or None)


def export_booster(path: Path, features: int, out: Path) -> None:
    booster = lgb.Booster(model_file=path)
    model = convert_lightgbm(
        booster,
        initial_types=[("features", FloatTensorType([None, features]))],
        zipmap=False,
        target_opset=ONNX_OPSET,
    )
    # The converter declares `label` as shape [1]; it is one value per row.
    model.graph.output[0].type.tensor_type.shape.dim[0].dim_param = "N"
    out.write_bytes(model.SerializeToString())


def random_split(splits: dict[str, Split]) -> dict[str, Split]:
    """The same rows split at random 60/20/20, stratified by class (the leakage comparison)."""
    x = np.concatenate([s.x for s in splits.values()])
    y = np.concatenate([s.y for s in splits.values()])
    day = np.concatenate([s.day for s in splits.values()])
    rare = np.isin(y, sorted(labels.RARE_CLASSES))
    common = np.flatnonzero(~rare)
    train, rest = train_test_split(
        common, train_size=0.6, random_state=config.SEED, stratify=y[common]
    )
    val, test = train_test_split(rest, train_size=0.5, random_state=config.SEED, stratify=y[rest])
    chosen = {"train": train, "val": val, "test": np.concatenate([test, np.flatnonzero(rare)])}
    return {name: Split(x[i], y[i], day[i]) for name, i in chosen.items()}


def parity_rows(x: Array, rows: int = PARITY_ROWS) -> Array:
    """A test sample that includes NaN inputs, injected if the data has none."""
    rng = np.random.default_rng(config.SEED)
    sample = x[rng.choice(len(x), size=min(rows, len(x)), replace=False)].copy()
    with_nan = sample[: len(sample) // 10]
    with_nan[rng.random(with_nan.shape) < 0.1] = np.nan
    return sample


def run(data: Path, out: Path, dry: bool) -> Stages:
    stats = read_json(data / "flows_stats.json")
    if stats["dry_run"] and not dry:
        raise SystemExit(f"{data} holds dry-run data; run `make ml-prepare` without DRY_RUN")
    features: list[str] = stats["features"]
    work = out / "_work" / "flows"
    stages = Stages(work, {"dry_run": dry, "data": bundle.sha256(data / "flows_stats.json")})
    splits = {name: load_split(data, name, features, dry) for name in prepare.SPLITS}
    train, val, test = (splits[name] for name in prepare.SPLITS)
    classes = [c for c in labels.CLASSES if c in set(train.y)]
    holdout_classes = [c for c in classes if c not in labels.HELD_OUT]

    def lgbm(method: str, stem: str) -> None:
        booster, score = fit_classifier(train, val, classes, method, dry)
        save_booster(booster, work / f"{stem}.txt")
        write_json(
            work / f"{stem}.json",
            {
                "val_macro_f1": score,
                "rounds": booster.best_iteration or booster.current_iteration(),
            },
        )

    def select() -> None:
        scores = {
            "class_weight": read_json(work / "lgbm_cw.json"),
            "smote": read_json(work / "lgbm_smote.json"),
        }
        winner = max(scores, key=lambda name: scores[name]["val_macro_f1"])
        stem = "lgbm_cw" if winner == "class_weight" else "lgbm_smote"
        shutil.copyfile(work / f"{stem}.txt", work / "model.txt")
        write_json(work / "select.json", {"winner": winner, "candidates": scores})

    def calibrate_one(model: str, names: Sequence[str], prefix: str) -> None:
        keep = np.isin(val.y, names)
        score = scoring.p_attack(probabilities(lgb.Booster(model_file=work / model), val.x[keep]))
        attack = val.y[keep] != labels.BENIGN
        knots = scoring.fit_calibration(score, attack)
        write_json(work / f"{prefix}calibration.json", knots)
        tau1 = scoring.choose_tau1(scoring.calibrate(score[~attack], knots))
        write_json(work / f"{prefix}tau1.json", {"tau1": tau1})

    def holdout() -> None:
        winner = read_json(work / "select.json")["winner"]
        booster, score = fit_classifier(train, val, holdout_classes, winner, dry)
        save_booster(booster, work / "holdout.txt")
        write_json(work / "holdout.json", {"val_macro_f1": score})
        calibrate_one("holdout.txt", holdout_classes, "holdout_")

    def random_comparison() -> None:
        winner = read_json(work / "select.json")["winner"]
        parts = random_split(splits)
        booster, _ = fit_classifier(parts["train"], parts["val"], classes, winner, dry)
        scored = scoring.classifier_metrics(
            parts["test"].y, probabilities(booster, parts["test"].x), classes
        )
        write_json(work / "random_split.json", {"macro_f1": scored["macro"]["f1"]})

    def benign(split: Split) -> Array:
        return np.asarray(split.x[split.y == labels.BENIGN])

    def fit_autoencoder() -> None:
        model, info = autoencoder.train(
            benign(train),
            benign(val),
            work,
            seed=config.SEED,
            max_epochs=2 if dry else 30,
        )
        torch.save(model.state_dict(), work / "ae.pt")
        write_json(work / "ae.json", info)

    def load_autoencoder() -> autoencoder.Autoencoder:
        model = autoencoder.Autoencoder(len(features))
        model.load_state_dict(torch.load(work / "ae.pt", weights_only=True))
        model.eval()
        return model

    def thresholds() -> None:
        tau2 = scoring.choose_tau2(autoencoder.errors(load_autoencoder(), benign(val)))
        for prefix in ("", "holdout_"):
            write_json(
                work / f"{prefix}thresholds.json",
                {
                    "tau1": read_json(work / f"{prefix}tau1.json")["tau1"],
                    "tau2": tau2,
                    "alert": "calibrated p_attack > tau1 OR recon_error > tau2",
                },
            )

    onnx_dir = work / "onnx"
    onnx_files = {
        "flow-clf": onnx_dir / "flow-clf.onnx",
        "flow-clf-holdout": onnx_dir / "flow-clf-holdout.onnx",
        "flow-ae": onnx_dir / "flow-ae.onnx",
    }

    def export() -> None:
        onnx_dir.mkdir(exist_ok=True)
        export_booster(work / "model.txt", len(features), onnx_files["flow-clf"])
        export_booster(work / "holdout.txt", len(features), onnx_files["flow-clf-holdout"])
        autoencoder.export_onnx(load_autoencoder(), len(features), onnx_files["flow-ae"])

    def check() -> None:
        sample = parity_rows(test.x)
        ae = load_autoencoder()
        checks: list[tuple[str, str, Any, float, float, float | None]] = []
        for model, text in (("flow-clf", "model.txt"), ("flow-clf-holdout", "holdout.txt")):
            booster = lgb.Booster(model_file=work / text)
            checks.append(
                (model, "probabilities", lambda b=booster: probabilities(b, sample), 1e-5, 0, 1e-4)
            )
        checks.append(
            ("flow-ae", "recon_error", lambda: autoencoder.errors(ae, sample), 1e-5, 1e-4, None)
        )
        failed = []
        for model, output, native, atol, rtol, fallback in checks:
            result, expected = parity.check_parity(
                native, onnx_files[model], {"features": sample}, output, atol, rtol, fallback
            )
            write_json(work / f"parity_{model}.json", result.to_dict())
            arrays: dict[str, Any] = {"features": sample, output: expected}
            np.savez_compressed(work / f"parity_{model}.npz", **arrays)
            log.info("parity %s: %s", model, result)
            if not result.passed:
                failed.append(f"{model}: {result}")
        if failed:
            raise SystemExit("ONNX parity failed:\n" + "\n".join(failed))

    def make_bundles() -> None:
        main_booster = lgb.Booster(model_file=work / "model.txt")
        hold_booster = lgb.Booster(model_file=work / "holdout.txt")
        test_probs = probabilities(main_booster, test.x)
        hold_probs = probabilities(hold_booster, test.x)
        errors = autoencoder.errors(load_autoencoder(), test.x)
        knots = read_json(work / "calibration.json")
        hold_knots = read_json(work / "holdout_calibration.json")
        limits = read_json(work / "thresholds.json")
        hold_limits = read_json(work / "holdout_thresholds.json")
        calibrated = scoring.calibrate(scoring.p_attack(test_probs), knots)
        hold_calibrated = scoring.calibrate(scoring.p_attack(hold_probs), hold_knots)
        selected = read_json(work / "select.json")
        held_out = scoring.held_out_recall(
            test.y, hold_calibrated, errors, hold_limits["tau1"], hold_limits["tau2"]
        )
        point = scoring.operating_point(test.y, calibrated, errors, limits["tau1"], limits["tau2"])
        model_metrics: dict[str, dict[str, Any]] = {
            "flow-clf": {
                "imbalance": selected,
                "test": scoring.classifier_metrics(test.y, test_probs, classes),
                "calibration": scoring.calibration_metrics(test.y, test_probs, knots),
                "operating_point": point,
                "random_split_macro_f1": read_json(work / "random_split.json")["macro_f1"],
            },
            "flow-clf-holdout": {
                "val_macro_f1": read_json(work / "holdout.json")["val_macro_f1"],
                "test": scoring.classifier_metrics(test.y, hold_probs, holdout_classes),
                "held_out_recall": held_out,
            },
            "flow-ae": {
                "training": read_json(work / "ae.json"),
                "operating_point": {"autoencoder": point["autoencoder"]},
                "held_out_recall": {"autoencoder": held_out["autoencoder"]},
            },
        }
        extra: dict[str, list[tuple[str, str]]] = {
            "flow-clf": [
                ("model.txt", "model.txt"),
                ("calibration.json", "calibration.json"),
                ("thresholds.json", "thresholds.json"),
            ],
            "flow-clf-holdout": [
                ("holdout.txt", "model.txt"),
                ("holdout_calibration.json", "calibration.json"),
                ("holdout_thresholds.json", "thresholds.json"),
            ],
            "flow-ae": [("thresholds.json", "thresholds.json")],
        }
        names = {"flow-clf": classes, "flow-clf-holdout": holdout_classes}
        for model, files in extra.items():
            folder = out / model
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir(parents=True)
            shutil.copyfile(onnx_files[model], folder / "model.onnx")
            for source, target in files:
                shutil.copyfile(work / source, folder / target)
            shutil.copyfile(work / f"parity_{model}.json", folder / "parity.json")
            shutil.copyfile(work / f"parity_{model}.npz", folder / "parity_sample.npz")
            write_json(folder / "feature_list.json", features)
            if model in names:
                write_json(folder / "classes.json", names[model])
            write_json(folder / "metrics.json", model_metrics[model])
            write_json(folder / "data_stats.json", stats)
            write_json(folder / "env.json", bundle.env_versions())
            bundle.write_manifest(folder, model, dry)

    stages.run("lgbm_cw", lambda: lgbm("class_weight", "lgbm_cw"))
    stages.run("lgbm_smote", lambda: lgbm("smote", "lgbm_smote"))
    stages.run("select", select)
    stages.run("calibrate", lambda: calibrate_one("model.txt", classes, ""))
    stages.run("holdout", holdout)
    stages.run("random_split", random_comparison)
    stages.run("ae", fit_autoencoder)
    stages.run("thresholds", thresholds)
    stages.run("export", export)
    stages.run("parity", check)
    stages.run("bundle", make_bundles)
    return stages


def main() -> int:
    config.setup_logging()
    config.set_seeds()
    stages = run(config.data_dir() / "flows", config.out_dir(), config.dry_run())
    log.info(stages.summary())
    return 0


if __name__ == "__main__":
    sys.exit(main())
