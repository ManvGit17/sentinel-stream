"""Settings, read from the environment. On the host, the repo's .env fills what is not set."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from sentinel_common.settings import refuse_placeholders

# services/gateway/src/gateway/config.py -> the repo root (the image has no such parents).
_PARENTS = Path(__file__).resolve().parents
ROOT = _PARENTS[4] if len(_PARENTS) > 4 else Path.cwd()
MIN_SECRET_CHARS = 32


def load_environment(path: Path | None = None) -> None:
    """Put the .env values into the environment without overriding what is already there."""
    path = path or ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and not line.lstrip().startswith("#"):
            os.environ.setdefault(name.strip(), value.strip())


@dataclass(frozen=True)
class Config:
    postgres_dsn: str
    redis_url: str
    clickhouse_host: str
    clickhouse_port: int
    clickhouse_db: str
    clickhouse_password: str
    kafka_bootstrap: str
    jwt_secret: str
    cookie_secure: bool
    langfuse_host: str
    langfuse_project_id: str
    host: str
    port: int
    docs: bool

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
        refuse_placeholders(
            env, "GATEWAY_JWT_SECRET", "GATEWAY_ANALYST_PASSWORD", "GATEWAY_ADMIN_PASSWORD"
        )
        secret = get("GATEWAY_JWT_SECRET")
        if len(secret) < MIN_SECRET_CHARS:
            raise ValueError("GATEWAY_JWT_SECRET is missing or too short; run `make env`")
        return cls(
            postgres_dsn=dsn,
            redis_url=get("REDIS_URL", "redis://127.0.0.1:6379/0"),
            clickhouse_host=get("CLICKHOUSE_HOST", "127.0.0.1"),
            clickhouse_port=int(get("CLICKHOUSE_PORT", "8123")),
            clickhouse_db=get("CLICKHOUSE_DB", "sentinel"),
            clickhouse_password=get("CLICKHOUSE_GATEWAY_PASSWORD"),
            kafka_bootstrap=get("KAFKA_BOOTSTRAP", "localhost:9094"),
            jwt_secret=secret,
            cookie_secure=get("GATEWAY_COOKIE_SECURE", "false").lower() == "true",
            langfuse_host=get("LANGFUSE_HOST", "https://cloud.langfuse.com"),
            langfuse_project_id=get("LANGFUSE_PROJECT_ID"),
            host=get("GATEWAY_HOST", "127.0.0.1"),
            port=int(get("GATEWAY_PORT", "8000")),
            docs=get("GATEWAY_DOCS", "false").lower() == "true",
        )
