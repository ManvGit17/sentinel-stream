"""Stub models and bundle folders, so these tests need neither MLflow nor the ml group.

Loaded as a pytest plugin (`-p tests.scorers.stubs` in pyproject.toml): a second `conftest.py`
would clash with tests/ml/conftest.py for mypy.

The stubs have the real signatures (docs/architecture.md, "ONNX signatures"), built with
onnx.helper. The flow stubs are linear, so SHAP and the decision rules are easy to reason about.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
import onnx
import onnxruntime as ort
import pytest
from onnx import TensorProto, helper
from tokenizers import Tokenizer, models, normalizers, pre_tokenizers

NAMES = ["f_a", "f_b", "f_c", "f_d", "dst_port", "protocol"]
CLASSES = ["BENIGN", "PortScan", "DoS"]
F, C = len(NAMES), len(CLASSES)
OPSET = helper.make_opsetid("", 17)

BGL_HEADER = (
    "1117838570 2005.06.03 R02-M1-N0-C:J12-U11 2005-06-03-15.42.50.675872 R02-M1-N0-C:J12-U11"
)
UNKNOWN = "[UNK]"
VOCAB = ["[PAD]", UNKNOWN, "ras", "kernel", "info", "fatal", "error", "ok", "<", ">", "num"]


def bgl_line(text: str) -> str:
    return f"{BGL_HEADER} RAS KERNEL {text}"


def _model(nodes: list[Any], inputs: list[Any], outputs: list[Any], init: list[Any]) -> bytes:
    graph = helper.make_graph(nodes, "stub", inputs, outputs, init)
    model = helper.make_model(graph, opset_imports=[OPSET], ir_version=10)
    onnx.checker.check_model(model)
    return bytes(model.SerializeToString())


def _vi(name: str, kind: int, shape: list[Any]) -> Any:
    return helper.make_tensor_value_info(name, kind, shape)


def _no_nan() -> tuple[list[Any], list[Any]]:
    zero = helper.make_tensor("zero", TensorProto.FLOAT, [], [0.0])
    nodes = [
        helper.make_node("IsNaN", ["features"], ["nan"]),
        helper.make_node("Where", ["nan", "zero", "features"], ["clean"]),
    ]
    return nodes, [zero]


def clf_onnx(weights: np.ndarray[Any, Any]) -> bytes:
    nodes, init = _no_nan()
    nodes += [
        helper.make_node("MatMul", ["clean", "W"], ["product"]),
        helper.make_node("Add", ["product", "bias"], ["logits"]),
        helper.make_node("Softmax", ["logits"], ["probabilities"], axis=1),
        helper.make_node("ArgMax", ["probabilities"], ["label"], axis=1, keepdims=0),
    ]
    init.append(helper.make_tensor("W", TensorProto.FLOAT, list(weights.shape), weights.ravel()))
    # Benign is the default: with nothing to push the other way, p_attack is about 0.09.
    init.append(helper.make_tensor("bias", TensorProto.FLOAT, [C], [3.0, 0.0, 0.0]))
    return _model(
        nodes,
        [_vi("features", TensorProto.FLOAT, [None, F])],
        [
            _vi("label", TensorProto.INT64, [None]),
            _vi("probabilities", TensorProto.FLOAT, [None, C]),
        ],
        init,
    )


def ae_onnx() -> bytes:
    nodes, init = _no_nan()
    nodes += [
        helper.make_node("Mul", ["clean", "clean"], ["square"]),
        helper.make_node("Mul", ["square", "keep"], ["kept"]),
        helper.make_node("ReduceMean", ["kept"], ["recon_error"], axes=[1], keepdims=0),
    ]
    # dst_port and protocol are large integers; leave them out of the reconstruction error.
    init.append(helper.make_tensor("keep", TensorProto.FLOAT, [F], [1, 1, 1, 1, 0, 0]))
    return _model(
        nodes,
        [_vi("features", TensorProto.FLOAT, [None, F])],
        [_vi("recon_error", TensorProto.FLOAT, [None])],
        init,
    )


def log_onnx(embedding: np.ndarray[Any, Any]) -> bytes:
    nodes = [
        helper.make_node("Gather", ["E", "input_ids"], ["rows"], axis=0),
        helper.make_node("Cast", ["attention_mask"], ["mask"], to=TensorProto.FLOAT),
        helper.make_node("Unsqueeze", ["mask", "two"], ["mask3"]),
        helper.make_node("Mul", ["rows", "mask3"], ["masked"]),
        helper.make_node("ReduceSum", ["masked", "one"], ["logits"], keepdims=0),
    ]
    init = [
        helper.make_tensor("E", TensorProto.FLOAT, list(embedding.shape), embedding.ravel()),
        helper.make_tensor("two", TensorProto.INT64, [1], [2]),
        helper.make_tensor("one", TensorProto.INT64, [1], [1]),
    ]
    return _model(
        nodes,
        [
            _vi("input_ids", TensorProto.INT64, [None, None]),
            _vi("attention_mask", TensorProto.INT64, [None, None]),
        ],
        [_vi("logits", TensorProto.FLOAT, [None, 2])],
        init,
    )


def weights(scale: float = 1.0) -> np.ndarray[Any, Any]:
    """f_a pushes PortScan, f_b pushes DoS; the other columns do nothing."""
    w = np.zeros((F, C), dtype=np.float32)
    w[0, 1] = 3.0 * scale
    w[1, 2] = 3.0 * scale
    return w


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_manifest(folder: Path, model: str, version: str, dry_run: bool = True) -> None:
    files = {p.name: sha(p) for p in sorted(folder.iterdir()) if p.name != "manifest.json"}
    manifest = {"model": model, "version_tag": version, "dry_run": dry_run, "files": files}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def _session(path: Path) -> ort.InferenceSession:
    return ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])


def make_booster(path: Path) -> lgb.Booster:
    rng = np.random.default_rng(7)
    x = rng.normal(size=(300, F))
    y = np.where(x[:, 0] > 0.5, 1, np.where(x[:, 1] > 0.5, 2, 0))
    params = {
        "objective": "multiclass",
        "num_class": C,
        "num_leaves": 4,
        "min_data_in_leaf": 5,
        "verbose": -1,
        "seed": 7,
        "deterministic": True,
        "num_threads": 1,
    }
    booster = lgb.train(params, lgb.Dataset(x, y), num_boost_round=6)
    booster.save_model(str(path))
    return booster


def flow_sample() -> np.ndarray[Any, Any]:
    rng = np.random.default_rng(3)
    x = rng.normal(size=(40, F)).astype(np.float32)
    x[3, 0] = np.nan
    return x


def make_clf(
    folder: Path, version: str = "v1", scale: float = 1.0, tau1: float = 0.5, tau2: float = 1.5
) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "model.onnx").write_bytes(clf_onnx(weights(scale)))
    (folder / "feature_list.json").write_text(json.dumps(NAMES))
    (folder / "classes.json").write_text(json.dumps(CLASSES))
    (folder / "calibration.json").write_text(json.dumps({"x": [0.0, 1.0], "y": [0.0, 1.0]}))
    (folder / "thresholds.json").write_text(json.dumps({"tau1": tau1, "tau2": tau2}))
    make_booster(folder / "model.txt")
    sample = flow_sample()
    probabilities = _session(folder / "model.onnx").run(["probabilities"], {"features": sample})[0]
    np.savez(
        folder / "parity_sample.npz",
        features=sample,
        probabilities=probabilities.astype(np.float64),
    )
    (folder / "parity.json").write_text(
        json.dumps({"atol": 1e-5, "rtol": 0, "fallback_used": False, "passed": True})
    )
    write_manifest(folder, "flow-clf", version)
    return folder


def make_ae(folder: Path, version: str = "v1", tau1: float = 0.5, tau2: float = 1.5) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "model.onnx").write_bytes(ae_onnx())
    (folder / "feature_list.json").write_text(json.dumps(NAMES))
    (folder / "thresholds.json").write_text(json.dumps({"tau1": tau1, "tau2": tau2}))
    sample = flow_sample()
    recon = _session(folder / "model.onnx").run(["recon_error"], {"features": sample})[0]
    np.savez(folder / "parity_sample.npz", features=sample, recon_error=recon)
    (folder / "parity.json").write_text(
        json.dumps({"atol": 1e-5, "rtol": 1e-4, "fallback_used": False, "passed": True})
    )
    write_manifest(folder, "flow-ae", version)
    return folder


def make_tokenizer(path: Path) -> None:
    tokenizer = Tokenizer(models.WordLevel({w: i for i, w in enumerate(VOCAB)}, unk_token=UNKNOWN))
    tokenizer.normalizer = normalizers.Lowercase()
    tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
    tokenizer.save(str(path))


def make_log(
    folder: Path,
    version: str = "v1",
    normalizer: str = "sentinel_common.logmask.normalize",
    fatal_bias: float = 3.0,
) -> Path:
    """Both ONNX files are the same stub, so int8 trivially agrees with fp32."""
    folder.mkdir(parents=True, exist_ok=True)
    embedding = np.zeros((len(VOCAB), 2), dtype=np.float32)
    embedding[VOCAB.index("fatal"), 1] = fatal_bias
    embedding[VOCAB.index("ok"), 0] = 1.0
    onnx_bytes = log_onnx(embedding)
    for name in ("model_fp32.onnx", "model_int8.onnx"):
        (folder / name).write_bytes(onnx_bytes)
    make_tokenizer(folder / "tokenizer.json")
    (folder / "preprocess.json").write_text(
        json.dumps(
            {
                "normalizer": normalizer,
                "max_length": 16,
                "pad_token_id": 0,
                "labels": ["normal", "anomaly"],
            }
        )
    )
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    tokenizer.enable_padding(pad_id=0, length=16)
    encoded = tokenizer.encode_batch(["ras kernel fatal error", "ras kernel info ok", "ok ok"])
    ids = np.array([e.ids for e in encoded], dtype=np.int64)
    mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
    logits = _session(folder / "model_fp32.onnx").run(
        ["logits"], {"input_ids": ids, "attention_mask": mask}
    )[0]
    np.savez(folder / "parity_sample.npz", input_ids=ids, attention_mask=mask, logits=logits)
    (folder / "parity.json").write_text(json.dumps({"fp32": {"atol": 1e-4}, "passed": True}))
    write_manifest(folder, "log-clf", version)
    return folder


def raw_flow(**changes: Any) -> dict[str, Any]:
    """A raw.flows message with f_a high (PortScan) unless `features` says otherwise."""
    features = {"f_a": 0.0, "f_b": 0.0, "f_c": 0.1, "f_d": 0.1}
    message = {
        "event_id": str(uuid.uuid4()),
        "ts": "2026-12-19T10:15:03.004Z",
        "source": "replayer.flows",
        "schema_version": "1.0",
        "flow_id": "0" * 16,
        "orig_ts": "2017-07-04T12:00:00Z",
        "src_ip": "10.0.0.5",
        "src_port": 40000,
        "dst_ip": "10.0.0.9",
        "dst_port": 80,
        "protocol": 6,
        "features": features,
        "gt_label": "BENIGN",
    }
    message.update(changes)
    return message


def raw_log(text: str = "info ok", dataset: str = "BGL", **changes: Any) -> dict[str, Any]:
    line = bgl_line(text) if dataset == "BGL" else f"Dec 10 06:55:46 LabSZ sshd[1]: {text}"
    message = {
        "event_id": str(uuid.uuid4()),
        "ts": "2026-12-19T10:15:03.004Z",
        "source": "replayer.logs",
        "schema_version": "1.0",
        "log_key": "0" * 16,
        "dataset": dataset,
        "host": "R02-M1-N0-C:J12-U11",
        "line": line,
        "orig_ts": None,
        "gt_label": "normal",
    }
    message.update(changes)
    return message


@pytest.fixture
def flow_dirs(tmp_path: Path) -> tuple[Path, Path]:
    return make_clf(tmp_path / "clf"), make_ae(tmp_path / "ae")


@pytest.fixture
def log_dir(tmp_path: Path) -> Path:
    return make_log(tmp_path / "log")


def record(value: dict[str, Any], offset: int = 0) -> Any:
    from sentinel_common.kafka.consumer import Record

    return Record("raw.flows", 0, offset, b"k", value, json.dumps(value).encode(), ())


def load_flow(clf: Path, ae: Path) -> Any:
    from scorers import flows
    from scorers.reloader import Member

    members = {"clf": Member("flow-clf", "1", clf), "ae": Member("flow-ae", "1", ae)}
    return flows.load_models(members, "clf", "ae", 1)


def load_log(folder: Path, cache_size: int | None = 100, file: str = "model_int8.onnx") -> Any:
    from scorers import logs
    from scorers.reloader import Member

    cache = logs.TemplateCache(cache_size) if cache_size else None
    return logs.load_model({"log": Member("log-clf", "1", folder)}, "log", file, 1, cache)


class FakeProducer:
    """Stands in for JsonProducer and records the order of calls."""

    def __init__(self, events: list[str] | None = None, undelivered: int = 0) -> None:
        self.events = events if events is not None else []
        self.sent: list[tuple[str, str, dict[str, Any], list[tuple[str, bytes]]]] = []
        self.undelivered = undelivered

    def send(self, topic: str, key: str, value: dict[str, Any], headers: Any = None) -> None:
        self.events.append("send")
        self.sent.append((topic, key, value, list(headers or [])))

    def flush(self, timeout: float = 30.0) -> int:
        self.events.append("flush")
        return self.undelivered

    def take_errors(self) -> list[str]:
        return []
