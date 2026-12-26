"""Read and verify a model bundle folder (the layout training writes).

A bundle is refused when any file is missing or changed, when an ONNX file does not have the
expected inputs and outputs, or when this machine's onnxruntime does not reproduce the outputs
stored in the bundle (ADR 0014). The scorers do not import sentinel-ml (it pulls in torch), so the
small checks are repeated here, and tests/ml/test_scorer_parity.py pins them to training.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime as ort
from sentinel_common.log_model import BATCH_ROWS

MANIFEST = "manifest.json"
BATCH = 4096  # rows per run of the flow check; the log check uses BATCH_ROWS
INT8_MIN_AGREEMENT = 0.99
FLOAT = "tensor(float)"
INT64 = "tensor(int64)"

Array = np.ndarray[Any, Any]


class BundleError(RuntimeError):
    """The bundle must not serve."""


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(folder: Path) -> dict[str, Any]:
    path = folder / MANIFEST
    if not path.is_file():
        raise BundleError(f"no {MANIFEST} in {folder}")
    manifest: dict[str, Any] = read_json(path)
    return manifest


def verify_files(folder: Path) -> dict[str, Any]:
    """Every file in the manifest exists and has the recorded sha256. Returns the manifest."""
    manifest = load_manifest(folder)
    problems = []
    for name, expected in manifest["files"].items():
        path = folder / name
        if not path.is_file():
            problems.append(f"missing file {name}")
        elif sha256(path) != expected:
            problems.append(f"hash mismatch {name}")
    if problems:
        raise BundleError(f"{folder}: {'; '.join(problems)}")
    return manifest


def open_session(path: Path, threads: int) -> ort.InferenceSession:
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def check_signature(
    session: ort.InferenceSession,
    inputs: Mapping[str, str],
    outputs: Mapping[str, str],
    features: int | None = None,
) -> None:
    """Names and element types of the inputs and outputs; `features` is the width of `features`."""
    found_in = {i.name: i.type for i in session.get_inputs()}
    found_out = {o.name: o.type for o in session.get_outputs()}
    problems = []
    if found_in != dict(inputs):
        problems.append(f"inputs {found_in}, expected {dict(inputs)}")
    for name, kind in outputs.items():
        if found_out.get(name) != kind:
            problems.append(f"output {name}: {found_out.get(name)}, expected {kind}")
    if features is not None:
        shape = session.get_inputs()[0].shape
        if len(shape) != 2 or shape[1] != features:
            problems.append(f"input width {shape}, expected {features} features")
    if problems:
        raise BundleError("; ".join(problems))


def load_sample(folder: Path) -> dict[str, Array]:
    with np.load(folder / "parity_sample.npz") as stored:
        return {name: stored[name] for name in stored.files}


def run_batched(session: ort.InferenceSession, inputs: Mapping[str, Array], output: str) -> Array:
    rows = len(next(iter(inputs.values())))
    parts = [
        session.run([output], {k: v[i : i + BATCH] for k, v in inputs.items()})[0]
        for i in range(0, rows, BATCH)
    ]
    return np.concatenate(parts)


def check_outputs(folder: Path, session: ort.InferenceSession, output: str) -> None:
    """Flow models: the stored outputs for the stored inputs, within the bundle's tolerances."""
    recorded = read_json(folder / "parity.json")
    sample = load_sample(folder)
    expected = np.asarray(sample.pop(output), dtype=np.float64)
    actual = np.asarray(run_batched(session, sample, output), dtype=np.float64)
    if expected.shape != actual.shape:
        raise BundleError(f"parity: stored {expected.shape}, this machine {actual.shape}")
    atol, rtol = recorded["atol"], recorded["rtol"]
    fallback = 1e-4 if recorded.get("fallback_used") else None
    same = expected.ndim != 2 or bool((expected.argmax(1) == actual.argmax(1)).all())
    diff = np.abs(expected - actual)
    strict = bool(np.all(diff <= atol + rtol * np.abs(expected)))
    loose = fallback is not None and bool(np.all(diff <= fallback + rtol * np.abs(expected)))
    if not (same and (strict or loose)):
        raise BundleError(f"parity: max difference {diff.max():.3g} (atol {atol}, rtol {rtol})")


def check_logits(folder: Path, session: ort.InferenceSession, file: str) -> None:
    """Log model: fp32 must match the stored logits, int8 must agree with them on the class.

    BATCH_ROWS rows at a time: the whole 512-row sample at once needs far more memory than the
    scorer has.
    """
    recorded = read_json(folder / "parity.json")
    sample = load_sample(folder)
    expected = np.asarray(sample.pop("logits"), dtype=np.float64)
    int8 = "int8" in file
    agreeing, worst = 0, 0.0
    for start in range(0, len(expected), BATCH_ROWS):
        rows = slice(start, start + BATCH_ROWS)
        inputs = {name: value[rows] for name, value in sample.items()}
        actual = np.asarray(session.run(["logits"], inputs)[0], dtype=np.float64)
        stored = expected[rows]
        if int8:
            agreeing += int((stored.argmax(1) == actual.argmax(1)).sum())
        else:
            worst = max(worst, float(np.abs(stored - actual).max()))
    if int8:
        agreement = agreeing / len(expected)
        if agreement < INT8_MIN_AGREEMENT:
            raise BundleError(f"parity: int8 agrees with fp32 on only {agreement:.4f}")
    elif not worst <= recorded["fp32"]["atol"]:  # "not <=" also refuses NaN
        raise BundleError(f"parity: max difference {worst:.3g}")
