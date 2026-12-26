"""Settings for the knowledge base, read from the environment (see .env.example)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


def physical_cores() -> int:
    """Physical core count; falls back to half the logical count if psutil is not installed."""
    try:
        import psutil

        count = psutil.cpu_count(logical=False)
    except ImportError:
        count = None
    return count or max(1, (os.cpu_count() or 2) // 2)


@dataclass(frozen=True)
class RagConfig:
    qdrant_url: str = "http://127.0.0.1:6333"
    model_cache: Path = Path("data/models/fastembed")
    threads: int = 0  # 0 = physical core count

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> RagConfig:
        env = os.environ if env is None else env
        return cls(
            qdrant_url=env.get("QDRANT_URL") or cls.qdrant_url,
            model_cache=Path(env.get("RAG_MODEL_CACHE") or cls.model_cache),
            threads=int(env.get("RAG_THREADS") or cls.threads),
        )

    @property
    def effective_threads(self) -> int:
        return self.threads or physical_cores()
