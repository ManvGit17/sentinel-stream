"""Settings every service reads from the environment."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    kafka_bootstrap: str = "localhost:9094"
    service_name: str = "sentinelstream"
    metrics_port: int = 0  # 0 = no ops server
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env
        return cls(
            kafka_bootstrap=env.get("KAFKA_BOOTSTRAP") or cls.kafka_bootstrap,
            service_name=env.get("SERVICE_NAME") or cls.service_name,
            metrics_port=int(env.get("METRICS_PORT") or cls.metrics_port),
            log_level=env.get("LOG_LEVEL") or cls.log_level,
        )
