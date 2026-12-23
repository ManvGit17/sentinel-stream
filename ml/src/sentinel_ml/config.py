"""Paths, seed and the DRY_RUN switch, all overridable through the environment."""

from __future__ import annotations

import logging
import os
import random
from pathlib import Path

SEED = 7


def dry_run() -> bool:
    """DRY_RUN=1 runs every stage on a small sample, to prove the pipeline on a CPU."""
    return os.environ.get("DRY_RUN", "0").strip() == "1"


def raw_dir() -> Path:
    return Path(os.environ.get("RAW_DIR", "data/raw"))


def data_dir() -> Path:
    """Processed parquet. A dry run has its own folder so it never overwrites the full data."""
    default = "data/processed/_dryrun" if dry_run() else "data/processed"
    return Path(os.environ.get("DATA_DIR") or default)


def out_dir() -> Path:
    """Model bundles. The default is the dry-run folder: a real run sets OUT_DIR itself."""
    return Path(os.environ.get("OUT_DIR") or "ml/artifacts/_dryrun")


def setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s", force=True)


def set_seeds(seed: int = SEED) -> None:
    os.environ["PYTHONHASHSEED"] = str(seed)
    random.seed(seed)
    import numpy as np

    np.random.seed(seed)
    try:
        import torch
    except ImportError:  # data prep and eval do not need torch
        return
    torch.manual_seed(seed)
