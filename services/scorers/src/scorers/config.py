"""Scorer settings, read from the environment (the defaults suit Compose)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from sentinel_common.settings import Settings


@dataclass(frozen=True)
class ScorerSettings:
    base: Settings
    model_source: str  # "mlflow" or "dir"
    tracking_uri: str
    alias: str
    poll_s: float
    cache_dir: Path
    redis_url: str
    dedupe_ttl_s: int
    ort_threads: int
    # flows
    flow_clf_model: str
    flow_ae_model: str
    flow_clf_dir: Path | None
    flow_ae_dir: Path | None
    shap_max_per_batch: int
    # logs
    log_clf_model: str
    log_clf_dir: Path | None
    log_model_file: str
    log_datasets: frozenset[str]
    log_cache: bool
    log_cache_size: int

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ScorerSettings:
        env = os.environ if env is None else env

        def get(name: str, default: str) -> str:
            return env.get(name) or default

        def folder(name: str) -> Path | None:
            return Path(env[name]) if env.get(name) else None

        source = get("MODEL_SOURCE", "mlflow")
        if source not in ("mlflow", "dir"):
            raise ValueError(f"MODEL_SOURCE must be mlflow or dir, not {source!r}")
        return cls(
            base=Settings.from_env(env),
            model_source=source,
            tracking_uri=get("MLFLOW_TRACKING_URI", "http://mlflow:5000"),
            alias=get("MODEL_ALIAS", "production"),
            poll_s=float(get("MODEL_POLL_S", "30")),
            cache_dir=Path(get("MODEL_CACHE_DIR", "/models")),
            redis_url=get("REDIS_URL", "redis://redis:6379/0"),
            dedupe_ttl_s=int(get("DEDUPE_TTL_S", "3600")),
            ort_threads=int(get("ORT_INTRA_OP_THREADS", "2")),
            flow_clf_model=get("FLOW_CLF_MODEL", "dryrun-flow-clf"),
            flow_ae_model=get("FLOW_AE_MODEL", "dryrun-flow-ae"),
            flow_clf_dir=folder("FLOW_CLF_DIR"),
            flow_ae_dir=folder("FLOW_AE_DIR"),
            shap_max_per_batch=int(get("SHAP_MAX_PER_BATCH", "32")),
            log_clf_model=get("LOG_CLF_MODEL", "dryrun-log-clf"),
            log_clf_dir=folder("LOG_CLF_DIR"),
            log_model_file=get("LOG_MODEL_FILE", "model_int8.onnx"),
            log_datasets=frozenset(get("LOG_DATASETS", "BGL").split(",")),
            log_cache=get("LOG_CACHE", "on").lower() != "off",
            log_cache_size=int(get("LOG_CACHE_SIZE", "50000")),
        )
