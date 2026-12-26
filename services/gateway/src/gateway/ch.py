"""Read-only ClickHouse queries: fixed, parameterised, each with its own LIMIT (docs/adr/0032)."""

from __future__ import annotations

import json
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

import clickhouse_connect
from clickhouse_connect.driver.client import Client

from gateway.config import Config

USER = "gateway_ro"
MAX_ALERTS = 500
QUERY_TIMEOUT_S = 10

ALERTS = """
SELECT event_id, ts, kind, label, score, anomaly_score, src_ip, dst_ip, host, top_features
FROM alerts_scored FINAL
WHERE event_id IN {ids:Array(UUID)}
ORDER BY ts, event_id
LIMIT 500
"""


class Alerts(Protocol):
    def by_ids(self, ids: Sequence[str]) -> list[dict[str, Any]]: ...


def parse_features(text: Any) -> list[dict[str, Any]]:
    """top_features is stored as JSON text; anything unreadable shows as no explanation."""
    try:
        value = json.loads(text) if isinstance(text, str) else text
    except json.JSONDecodeError:
        return []
    if not isinstance(value, list):
        return []
    return [f for f in value if isinstance(f, dict) and {"name", "contribution"} <= f.keys()]


def as_utc(value: datetime) -> datetime:
    """The client returns the UTC column without a zone; a browser would read that as local."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class ClickHouseAlerts:
    """Connects on first use, so the gateway starts while ClickHouse is still coming up."""

    def __init__(self, config: Config) -> None:
        self._config = config
        self._client: Client | None = None
        self._lock = threading.Lock()

    def _connect(self) -> Client:
        with self._lock:
            if self._client is None:
                self._client = clickhouse_connect.get_client(
                    host=self._config.clickhouse_host,
                    port=self._config.clickhouse_port,
                    username=USER,
                    password=self._config.clickhouse_password,
                    database=self._config.clickhouse_db,
                    send_receive_timeout=QUERY_TIMEOUT_S,
                    autogenerate_session_id=False,
                )
            return self._client

    def by_ids(self, ids: Sequence[str]) -> list[dict[str, Any]]:
        if not ids:
            return []
        result = self._connect().query(ALERTS, parameters={"ids": list(ids)[:MAX_ALERTS]})
        rows = []
        for values in result.result_rows:
            row = dict(zip(result.column_names, values, strict=True))
            row["event_id"] = str(row["event_id"])
            row["ts"] = as_utc(row["ts"])
            row["top_features"] = parse_features(row["top_features"])
            for name in ("src_ip", "dst_ip", "host"):
                row[name] = None if row[name] in (None, "") else str(row[name])
            rows.append(row)
        return rows
