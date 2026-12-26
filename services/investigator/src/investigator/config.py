"""Settings, read from the environment. On the host, the repo's .env fills what is not set."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from sentinel_common.settings import refuse_placeholders

# services/investigator/src/investigator/config.py -> the repo root. In the image the parents do
# not exist like this; the paths are then given by AGENT_ASSETS_PATH and AGENT_PROMPTS_DIR.
_PARENTS = Path(__file__).resolve().parents
ROOT = _PARENTS[4] if len(_PARENTS) > 4 else Path.cwd()


def read_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and not line.lstrip().startswith("#"):
            values[name.strip()] = value.strip()
    return values


def load_environment(path: Path | None = None) -> None:
    """Put the .env values into the environment without overriding what is already there."""
    for name, value in read_env_file(path or ROOT / ".env").items():
        os.environ.setdefault(name, value)


@dataclass(frozen=True)
class Price:
    """Notional list price in USD per million tokens (configuration, not measured usage)."""

    input: float
    output: float


@dataclass(frozen=True)
class Config:
    postgres_dsn: str
    redis_url: str
    clickhouse_host: str
    clickhouse_port: int
    clickhouse_db: str
    clickhouse_user: str
    clickhouse_password: str
    agent_password: str
    quarantine_key: str
    kafka_bootstrap: str
    metrics_port: int
    max_active: int
    budget_usd_per_hour: float
    model_cheap: str
    model_strong: str
    price_cheap: Price
    price_strong: Price
    assets_path: Path
    prompts_dir: Path
    exchange_dir: Path
    qdrant_url: str
    llm_backend: str = "exchange"  # or "scripted": fixed rules for the demo (docs/adr/0035)
    # For the agent-tier load test only (docs/adr/0038). The delay is a simulation parameter.
    scripted_delay_s: float = 0.0
    scripted_cost: str = "zero"  # or "notional": estimated tokens x the role's price
    scripted_cache: bool = False  # keys are prefixed "scripted:", never shared with exchange mode

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        env = os.environ if env is None else env

        def get(name: str, default: str = "") -> str:
            return env.get(name) or default

        dsn = get("POSTGRES_DSN") or (
            f"host={get('POSTGRES_HOST', '127.0.0.1')} port={get('POSTGRES_PORT', '5432')} "
            f"dbname={get('POSTGRES_DB', 'sentinel')} user={get('POSTGRES_USER', 'sentinel')} "
            f"password={get('POSTGRES_PASSWORD')}"
        )
        backend = get("AGENT_LLM_BACKEND", "exchange")
        if backend not in ("exchange", "scripted"):
            raise ValueError(f"AGENT_LLM_BACKEND must be exchange or scripted, not {backend!r}")
        refuse_placeholders(env, "AGENT_QUARANTINE_KEY")
        cost = get("AGENT_SCRIPTED_COST", "zero")
        if cost not in ("zero", "notional"):
            raise ValueError(f"AGENT_SCRIPTED_COST must be zero or notional, not {cost!r}")
        cache = get("AGENT_SCRIPTED_CACHE", "off")
        if cache not in ("off", "on"):
            raise ValueError(f"AGENT_SCRIPTED_CACHE must be off or on, not {cache!r}")
        delay = float(get("AGENT_SCRIPTED_DELAY_S", "0"))
        if delay < 0:
            raise ValueError("AGENT_SCRIPTED_DELAY_S cannot be negative")
        return cls(
            postgres_dsn=dsn,
            redis_url=get("REDIS_URL", "redis://127.0.0.1:6379/0"),
            clickhouse_host=get("CLICKHOUSE_HOST", "127.0.0.1"),
            clickhouse_port=int(get("CLICKHOUSE_PORT", "8123")),
            clickhouse_db=get("CLICKHOUSE_DB", "sentinel"),
            clickhouse_user=get("CLICKHOUSE_USER", "sentinel"),
            clickhouse_password=get("CLICKHOUSE_PASSWORD"),
            agent_password=get("CLICKHOUSE_AGENT_PASSWORD"),
            quarantine_key=get("AGENT_QUARANTINE_KEY"),
            kafka_bootstrap=get("KAFKA_BOOTSTRAP", "localhost:9094"),
            metrics_port=int(get("METRICS_PORT", "9105")),
            max_active=int(get("AGENT_MAX_ACTIVE", "2")),
            budget_usd_per_hour=float(get("AGENT_BUDGET_USD_PER_HOUR", "0.50")),
            model_cheap=get("AGENT_MODEL_CHEAP", "claude-sonnet-5-6"),
            model_strong=get("AGENT_MODEL_STRONG", "claude-opus-5-6"),
            price_cheap=Price(
                float(get("AGENT_PRICE_CHEAP_IN", "2.0")),
                float(get("AGENT_PRICE_CHEAP_OUT", "10.0")),
            ),
            price_strong=Price(
                float(get("AGENT_PRICE_STRONG_IN", "4.0")),
                float(get("AGENT_PRICE_STRONG_OUT", "20.0")),
            ),
            assets_path=Path(get("AGENT_ASSETS_PATH") or ROOT / "infra" / "agents" / "assets.yaml"),
            prompts_dir=Path(
                get("AGENT_PROMPTS_DIR") or ROOT / "services" / "investigator" / "prompts"
            ),
            exchange_dir=Path(get("AGENT_EXCHANGE_DIR") or ROOT / "data" / "agents" / "exchange"),
            qdrant_url=get("QDRANT_URL", "http://127.0.0.1:6333"),
            llm_backend=backend,
            scripted_delay_s=delay,
            scripted_cost=cost,
            scripted_cache=cache == "on",
        )
