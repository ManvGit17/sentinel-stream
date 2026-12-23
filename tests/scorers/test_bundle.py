from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from scorers import bundle

from tests.scorers.stubs import (
    load_flow,
    load_log,
    make_ae,
    make_clf,
    make_log,
    write_manifest,
)


def test_a_good_bundle_loads(flow_dirs: tuple[Path, Path], log_dir: Path) -> None:
    assert load_flow(*flow_dirs).features[-2:] == ["dst_port", "protocol"]
    assert load_log(log_dir).version == "log-clf@1"


def test_a_changed_file_is_refused(tmp_path: Path) -> None:
    folder = make_clf(tmp_path / "clf")
    (folder / "thresholds.json").write_text('{"tau1": 0.0, "tau2": 0.0}')
    with pytest.raises(bundle.BundleError, match=r"hash mismatch thresholds\.json"):
        bundle.verify_files(folder)


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    folder = make_clf(tmp_path / "clf")
    (folder / "model.txt").unlink()
    with pytest.raises(bundle.BundleError, match=r"missing file model\.txt"):
        bundle.verify_files(folder)


def test_no_manifest_is_refused(tmp_path: Path) -> None:
    with pytest.raises(bundle.BundleError, match=r"no manifest\.json"):
        bundle.verify_files(tmp_path)


def test_a_wrong_signature_is_refused(tmp_path: Path) -> None:
    clf = make_clf(tmp_path / "clf")
    ae = make_ae(tmp_path / "ae")
    (clf / "model.onnx").write_bytes((ae / "model.onnx").read_bytes())  # no probabilities output
    write_manifest(clf, "flow-clf", "v1")
    with pytest.raises(bundle.BundleError, match="probabilities"):
        load_flow(clf, ae)


def test_a_feature_list_of_another_width_is_refused(tmp_path: Path) -> None:
    clf = make_clf(tmp_path / "clf")
    ae = make_ae(tmp_path / "ae")
    for folder in (clf, ae):
        (folder / "feature_list.json").write_text('["a", "dst_port", "protocol"]')
        write_manifest(folder, folder.name, "v1")
    with pytest.raises(bundle.BundleError, match="input width"):
        load_flow(clf, ae)


def test_a_parity_failure_is_refused(tmp_path: Path) -> None:
    clf = make_clf(tmp_path / "clf")
    ae = make_ae(tmp_path / "ae")
    with np.load(clf / "parity_sample.npz") as stored:
        sample = {name: stored[name] for name in stored.files}
    sample["probabilities"] = np.flip(sample["probabilities"], axis=1).copy()
    np.savez(clf / "parity_sample.npz", **sample)
    write_manifest(clf, "flow-clf", "v1")
    with pytest.raises(bundle.BundleError, match="parity"):
        load_flow(clf, ae)


def test_int8_must_agree_with_the_stored_logits(tmp_path: Path) -> None:
    folder = make_log(tmp_path / "log")
    with np.load(folder / "parity_sample.npz") as stored:
        sample = {name: stored[name] for name in stored.files}
    sample["logits"] = np.flip(sample["logits"], axis=1).copy()
    np.savez(folder / "parity_sample.npz", **sample)
    write_manifest(folder, "log-clf", "v1")
    with pytest.raises(bundle.BundleError, match="int8 agrees"):
        load_log(folder)
