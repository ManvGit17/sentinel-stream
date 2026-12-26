"""Check that an exported ONNX file gives the same numbers as the model it came from."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime as ort

Arrays = Mapping[str, np.ndarray[Any, Any]]


@dataclass(frozen=True)
class ParityResult:
    rows: int
    max_abs_diff: float
    max_rel_diff: float
    argmax_agreement: float | None
    atol: float
    rtol: float
    fallback_used: bool
    passed: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def run_onnx(onnx_path: Path, inputs: Arrays, output: str, batch: int = 4096) -> np.ndarray:
    """One named output, computed in batches."""
    rows = len(next(iter(inputs.values())))
    batches = ({k: v[i : i + batch] for k, v in inputs.items()} for i in range(0, rows, batch))
    return run_onnx_batches(onnx_path, batches, output)


def run_onnx_batches(onnx_path: Path, batches: Iterable[Arrays], output: str) -> np.ndarray:
    """One named output for ready-made batches, which may be padded to different lengths."""
    session = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    return np.concatenate([session.run([output], dict(batch))[0] for batch in batches])


def compare(
    expected: np.ndarray,
    actual: np.ndarray,
    atol: float,
    rtol: float = 0.0,
    fallback_atol: float | None = None,
) -> ParityResult:
    """`fallback_atol` is a looser bound, accepted only with 100% argmax agreement."""
    if expected.shape != actual.shape:
        raise ValueError(f"shape mismatch: native {expected.shape}, ONNX {actual.shape}")
    a = np.asarray(expected, dtype=np.float64)
    b = np.asarray(actual, dtype=np.float64)
    diff = np.abs(a - b)
    agreement = float((a.argmax(1) == b.argmax(1)).mean()) if a.ndim == 2 else None
    same_classes = agreement is None or agreement == 1.0
    strict = bool(np.all(diff <= atol + rtol * np.abs(a))) and same_classes
    loose = (
        fallback_atol is not None
        and same_classes
        and bool(np.all(diff <= fallback_atol + rtol * np.abs(a)))
    )
    nonzero = np.abs(a) > 0
    return ParityResult(
        rows=len(a),
        max_abs_diff=float(diff.max()),
        max_rel_diff=float((diff[nonzero] / np.abs(a[nonzero])).max()) if nonzero.any() else 0.0,
        argmax_agreement=agreement,
        atol=atol,
        rtol=rtol,
        fallback_used=loose and not strict,
        passed=strict or loose,
    )


def check_parity(
    native: Callable[[], np.ndarray],
    onnx_path: Path,
    inputs: Arrays,
    output: str,
    atol: float,
    rtol: float = 0.0,
    fallback_atol: float | None = None,
) -> tuple[ParityResult, np.ndarray]:
    """Returns the result and the native outputs, to be stored as the parity sample."""
    expected = native()
    actual = run_onnx(onnx_path, inputs, output)
    return compare(expected, actual, atol, rtol, fallback_atol), expected
