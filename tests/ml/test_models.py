from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
import onnx
import pytest
import torch
from onnx import TensorProto, helper
from sentinel_ml import bundle, metrics, registry
from sentinel_ml.export import parity
from sentinel_ml.flows import autoencoder, scoring
from sentinel_ml.kaggle import package
from sentinel_ml.logs import scoring as log_scoring
from sentinel_ml.stages import Stages, write_json

pytestmark = pytest.mark.ml

Array = np.ndarray[Any, Any]


def test_tau1_keeps_benign_fpr_at_the_target() -> None:
    scores = np.linspace(0, 1, 10_000, endpoint=False)
    tau = scoring.choose_tau1(scores)
    assert (scores > tau).mean() <= 0.001
    assert (scores >= tau).mean() > 0.001  # no smaller observed score would do


def test_tau1_with_ties_never_exceeds_the_target() -> None:
    scores = np.array([0.0] * 990 + [0.5] * 10)
    assert (scores > scoring.choose_tau1(scores)).mean() <= 0.001


def test_tau2_is_the_percentile() -> None:
    errors = np.arange(1000, dtype=np.float64)
    assert scoring.choose_tau2(errors) == pytest.approx(994.005)


def test_calibration_knots_reproduce_with_interp() -> None:
    rng = np.random.default_rng(0)
    score = rng.random(2000)
    truth = rng.random(2000) < score**2
    knots = scoring.fit_calibration(score, truth)
    fitted = scoring.calibrate(score, knots)
    assert np.all(np.diff(knots["y"]) >= 0)
    assert fitted.mean() == pytest.approx(truth.mean(), abs=1e-6)
    assert scoring.calibrate(np.array([-1.0, 2.0]), knots).tolist() == [
        knots["y"][0],
        knots["y"][-1],
    ]


def test_brier_and_ece() -> None:
    assert metrics.brier([1, 0], [1.0, 0.0]) == 0.0
    assert metrics.ece([1, 0, 1, 0], [0.5, 0.5, 0.5, 0.5]) == 0.0
    assert metrics.ece([0, 0], [1.0, 1.0]) == 1.0


def test_binary_scores_are_count_weighted() -> None:
    scores = metrics.binary_scores([1, 1, 0], [1, 0, 1], [0.9, 0.1, 0.8], weight=[3, 1, 2])
    assert scores["precision"] == pytest.approx(0.6)
    assert scores["recall"] == pytest.approx(0.75)
    assert scores["support"] == 4


def test_autoencoder_preprocessing_is_inside_the_model(tmp_path: Path) -> None:
    rng = np.random.default_rng(0)
    x = (rng.standard_normal((256, 4)) * 1000).astype(np.float32)
    x[0, 0] = np.nan
    model = autoencoder.Autoencoder(4)
    model.fit_scaler(torch.from_numpy(x))
    squashed = np.sign(np.nan_to_num(x)) * np.log1p(np.abs(np.nan_to_num(x)))
    standardised = (squashed - squashed.mean(0)) / squashed.std(0)
    np.testing.assert_allclose(
        model.standardise(torch.from_numpy(x)).numpy(), standardised, atol=1e-4
    )
    path = tmp_path / "ae.onnx"
    autoencoder.export_onnx(model, 4, path)
    exported = parity.run_onnx(path, {"features": x}, "recon_error")
    native = autoencoder.errors(model, x)
    assert parity.compare(native, exported, atol=1e-5, rtol=1e-4).passed


def test_autoencoder_resumes_from_its_checkpoint(tmp_path: Path) -> None:
    x = np.random.default_rng(0).random((64, 4)).astype(np.float32)
    autoencoder.train(x, x, tmp_path, seed=7, max_epochs=2)
    _, info = autoencoder.train(x, x, tmp_path, seed=7, max_epochs=3)
    assert info["epochs"] == 3
    assert (tmp_path / "ae_epoch_3.pt").is_file()


def test_shap_contributions_sum_to_the_margin() -> None:
    rng = np.random.default_rng(0)
    x = rng.random((600, 5))
    y = (x[:, 0] * 3).astype(int)
    booster = lgb.train(
        {"objective": "multiclass", "num_class": 3, "verbosity": -1},
        lgb.Dataset(x, label=y),
        num_boost_round=10,
    )
    sample = x[:100]
    contributions = np.asarray(booster.predict(sample, pred_contrib=True))
    per_class = contributions.reshape(100, 3, 5 + 1)  # features plus the bias
    margin = np.asarray(booster.predict(sample, raw_score=True))
    np.testing.assert_allclose(per_class.sum(axis=2), margin, atol=1e-6)


def tiny_onnx(path: Path) -> None:
    value = helper.make_tensor_value_info("x", TensorProto.FLOAT, [None])
    out = helper.make_tensor_value_info("y", TensorProto.FLOAT, [None])
    graph = helper.make_graph([helper.make_node("Identity", ["x"], ["y"])], "g", [value], [out])
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    model.ir_version = 10
    onnx.save(model, str(path))


def test_verify_bundle_catches_a_changed_byte(tmp_path: Path) -> None:
    tiny_onnx(tmp_path / "model.onnx")
    write_json(tmp_path / "metrics.json", {"f1": 1.0})
    bundle.write_manifest(tmp_path, "tiny", dry_run=True)
    assert bundle.verify_bundle(tmp_path)["model"] == "tiny"
    data = bytearray((tmp_path / "metrics.json").read_bytes())
    data[-3] ^= 1
    (tmp_path / "metrics.json").write_bytes(bytes(data))
    with pytest.raises(bundle.BundleError, match=r"hash mismatch metrics\.json"):
        bundle.verify_bundle(tmp_path)


def test_verify_bundle_catches_extra_and_missing_files(tmp_path: Path) -> None:
    tiny_onnx(tmp_path / "model.onnx")
    bundle.write_manifest(tmp_path, "tiny", dry_run=True)
    (tmp_path / "model.onnx").rename(tmp_path / "other.onnx")
    with pytest.raises(bundle.BundleError, match=r"missing file model\.onnx.*unlisted"):
        bundle.verify_bundle(tmp_path)


def test_parity_fails_on_a_perturbed_output(tmp_path: Path) -> None:
    tiny_onnx(tmp_path / "model.onnx")
    x = np.linspace(0, 1, 8, dtype=np.float32)
    good, expected = parity.check_parity(
        lambda: x.copy(), tmp_path / "model.onnx", {"x": x}, "y", atol=1e-5
    )
    assert good.passed and expected.shape == x.shape
    bad, _ = parity.check_parity(
        lambda: x + 1e-3, tmp_path / "model.onnx", {"x": x}, "y", atol=1e-5
    )
    assert not bad.passed


def test_ready_made_batches_may_differ_in_length(tmp_path: Path) -> None:
    tiny_onnx(tmp_path / "model.onnx")
    parts = [np.ones(3, dtype=np.float32), np.zeros(1, dtype=np.float32)]
    joined = parity.run_onnx_batches(tmp_path / "model.onnx", ({"x": p} for p in parts), "y")
    assert joined.tolist() == [1, 1, 1, 0]


def test_import_rechecks_the_log_model_in_small_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """512 rows of 128 tokens at once need about 17 GB with the real model."""
    logits = np.eye(2, dtype=np.float32)[np.zeros(40, dtype=int)]
    ids = np.ones((40, 128), dtype=np.int64)
    np.savez(tmp_path / "parity_sample.npz", logits=logits, input_ids=ids, attention_mask=ids)
    write_json(tmp_path / "parity.json", {"fp32": {"atol": 1e-4}})
    used: list[int] = []

    def fake(path: Path, inputs: Any, output: str, batch: int = 4096) -> Array:
        used.append(batch)
        return logits

    monkeypatch.setattr(parity, "run_onnx", fake)
    assert registry.recheck_parity(tmp_path)[0].passed
    assert used == [log_scoring.BATCH_ROWS] * 2
    assert log_scoring.BATCH_ROWS <= 32


def test_parity_fallback_needs_full_argmax_agreement() -> None:
    native = np.array([[0.6, 0.4], [0.50002, 0.49998]])
    close = native + 5e-5
    assert parity.compare(native, close, atol=1e-5, fallback_atol=1e-4).fallback_used
    flipped = native.copy()
    flipped[1] = [0.49998, 0.50002]
    assert not parity.compare(native, flipped, atol=1e-5, fallback_atol=1e-4).passed


def test_stages_skip_done_work_and_rerun_what_follows(tmp_path: Path) -> None:
    def run(fingerprint: str) -> list[str]:
        stages = Stages(tmp_path, {"data": fingerprint})
        for name in ("a", "b", "c"):
            stages.run(name, lambda: None)
        return stages.ran

    assert run("1") == ["a", "b", "c"]
    assert run("1") == []
    (tmp_path / "b.done").unlink()
    assert run("1") == ["b", "c"]
    assert run("2") == ["a", "b", "c"]  # other data: start over


def test_kaggle_requirements_leave_kaggles_torch_alone() -> None:
    text = (
        "--index-url https://pypi.org/simple\n--extra-index-url https://x\n"
        "torch==2.16.0+cpu\nnvidia-cuda-toolkit==1\ntriton==3\nsetuptools==84.2.1\n"
        "torchmetrics==1\nnumpy==2.5.5\n"
    )
    assert package.filter_requirements(text) == "torchmetrics==1\nnumpy==2.5.5\n"


def test_kaggle_requirements_hold_only_what_training_needs() -> None:
    names = {line.partition("==")[0] for line in package.export_requirements().splitlines()}
    assert {"lightgbm", "transformers", "onnxruntime", "onnxscript", "polars"} <= names
    # The other services, the dev tools and the registry client stay on this machine.
    assert not {"langgraph", "fastapi", "pytest", "mlflow-skinny", "setuptools"} & names


def test_the_upload_is_one_zip_that_keeps_the_folders(tmp_path: Path) -> None:
    folder = tmp_path / "sentinelstream-ml"
    for part in ("flows", "logs"):  # the same file names in both, so loose files would collide
        (folder / "data" / part).mkdir(parents=True)
        (folder / "data" / part / "train.parquet").write_text(part)
    target = package.zip_upload(folder)
    assert target.name == "sentinelstream-ml.zip"
    with zipfile.ZipFile(target) as archive:
        assert archive.namelist() == ["data/flows/train.parquet", "data/logs/train.parquet"]
