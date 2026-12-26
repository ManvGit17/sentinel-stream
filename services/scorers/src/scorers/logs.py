"""Score log lines with the DistilBERT classifier and a template cache (ADR 0013, 0015).

A line is normalised exactly as in training (`sentinel_common.logmask.normalize`), hashed, and
looked up in an in-process LRU. Only unique misses reach the model.
"""

from __future__ import annotations

import hashlib
import time
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from sentinel_common import logmask
from sentinel_common.log_model import BATCH_ROWS
from tokenizers import Tokenizer

from scorers import bundle, metrics
from scorers.reloader import Member

Array = np.ndarray[Any, Any]
NORMALIZER = "sentinel_common.logmask.normalize"
THRESHOLD = 0.5  # argmax over two classes; fixed on purpose (ADR 0013)


def message_key(message: str) -> bytes:
    return hashlib.blake2b(message.encode(), digest_size=16).digest()


def anomaly_probability(logits: Array) -> Array:
    """softmax(logits)[:, 1] in float64, like sentinel_ml.logs.scoring.anomaly_probability."""
    shifted = logits - logits.max(axis=1, keepdims=True)
    exp = np.exp(shifted.astype(np.float64))
    return np.asarray(exp[:, 1] / exp.sum(axis=1))


class TemplateCache:
    """Least-recently-used map from a message hash to p_anomaly."""

    def __init__(self, size: int) -> None:
        self._size = size
        self._items: OrderedDict[bytes, float] = OrderedDict()

    def __len__(self) -> int:
        return len(self._items)

    def get(self, key: bytes) -> float | None:
        value = self._items.get(key)
        if value is not None:
            self._items.move_to_end(key)
        return value

    def put(self, key: bytes, value: float) -> None:
        self._items[key] = value
        self._items.move_to_end(key)
        while len(self._items) > self._size:
            self._items.popitem(last=False)

    def clear(self) -> None:
        self._items.clear()


@dataclass
class LogModel:
    session: Any  # onnxruntime.InferenceSession
    tokenizer: Tokenizer
    version: str  # "<name>@<version>"
    cache: TemplateCache | None

    def score(self, dataset_lines: Sequence[tuple[str, str]]) -> tuple[Array, float]:
        """p_anomaly per (dataset, line), and the seconds spent in ONNX."""
        keys, messages = [], []
        for dataset, line in dataset_lines:
            message = logmask.normalize(dataset, line)
            messages.append(message)
            keys.append(message_key(message))
        found: dict[bytes, float] = {}
        missing: dict[bytes, str] = {}  # unique misses, in first-seen order
        for key, message in zip(keys, messages, strict=True):
            if key in found or key in missing:
                continue
            cached = self.cache.get(key) if self.cache is not None else None
            if cached is None:
                missing[key] = message
            else:
                found[key] = cached
        hits = len(keys) - sum(1 for key in keys if key in missing)  # lines not needing the model
        caching = self.cache is not None
        metrics.LOG_CACHE_HITS.inc(hits if caching else 0)
        metrics.LOG_CACHE_MISSES.inc(len(keys) - hits if caching else 0)
        seconds = 0.0
        if missing:
            scores, seconds = self._run(list(missing.values()))
            metrics.LOG_MODEL_MESSAGES.inc(len(missing))
            for key, score in zip(missing, scores, strict=True):
                found[key] = float(score)
                if self.cache is not None:
                    self.cache.put(key, float(score))
        if self.cache is not None:
            metrics.LOG_CACHE_ENTRIES.set(len(self.cache))
        return np.array([found[key] for key in keys], dtype=np.float64), seconds

    def _run(self, messages: list[str]) -> tuple[Array, float]:
        """BATCH_ROWS messages per ONNX call, padded per call as in training and evaluation."""
        parts, seconds = [], 0.0
        for start in range(0, len(messages), BATCH_ROWS):
            encodings = self.tokenizer.encode_batch(messages[start : start + BATCH_ROWS])
            ids = np.array([e.ids for e in encodings], dtype=np.int64)
            mask = np.array([e.attention_mask for e in encodings], dtype=np.int64)
            started = time.perf_counter()
            logits = self.session.run(["logits"], {"input_ids": ids, "attention_mask": mask})[0]
            seconds += time.perf_counter() - started
            parts.append(anomaly_probability(np.asarray(logits)))
        return np.concatenate(parts), seconds


def load_model(
    members: Mapping[str, Member], key: str, file: str, threads: int, cache: TemplateCache | None
) -> LogModel:
    member = members[key]
    folder = member.folder
    preprocess = bundle.read_json(folder / "preprocess.json")
    if preprocess["normalizer"] != NORMALIZER:
        raise bundle.BundleError(f"normalizer {preprocess['normalizer']!r}, expected {NORMALIZER}")
    if preprocess["labels"] != ["normal", "anomaly"]:
        raise bundle.BundleError(f"unexpected labels {preprocess['labels']}")
    session = bundle.open_session(folder / file, threads)
    bundle.check_signature(
        session,
        {"input_ids": bundle.INT64, "attention_mask": bundle.INT64},
        {"logits": bundle.FLOAT},
    )
    bundle.check_logits(folder, session, file)
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=int(preprocess["max_length"]))
    tokenizer.enable_padding(pad_id=int(preprocess["pad_token_id"]))
    return LogModel(session, tokenizer, member.label, cache)
