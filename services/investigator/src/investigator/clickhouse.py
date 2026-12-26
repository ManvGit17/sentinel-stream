"""ClickHouse access: one read-only user for everything (docs/adr/0029).

It enriches incidents, runs generated queries and, at start, reads the column names of the four
allowed tables, which the guard needs as its allowlist. The service holds no admin password.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from typing import Any, Protocol

import clickhouse_connect
from clickhouse_connect.driver.client import Client
from clickhouse_connect.driver.exceptions import ClickHouseError
from clickhouse_connect.driver.httpclient import HttpClient

from investigator.config import Config
from investigator.sqlguard import ALLOWED_TABLES

AGENT_USER = "agent_ro"
QUERY_TIMEOUT_S = 6
MAX_ROWS_SHOWN = 50
MAX_CELL_CHARS = 200
SETTINGS_PAGE = 1000
# Their messages carry measured amounts, which differ from run to run.
_RESOURCE_CODES = frozenset({158, 159, 241, 307, 396})


class QueryError(RuntimeError):
    """A query ClickHouse refused. The text is stable across runs of the same query."""


def stable_error(message: str) -> str:
    code = re.search(r"Code:\s*(\d+)", message)
    name = re.search(r"\(([A-Z][A-Z0-9_]{3,})\)", message)
    if code and int(code.group(1)) in _RESOURCE_CODES:
        return f"Code: {code.group(1)} ({name.group(1) if name else 'resource limit'})"
    text = re.sub(r"\s*\(for url [^)]*\)", "", message)
    text = re.sub(r"\s*\(version [^()]*(\([^()]*\))?[^()]*\)", "", text)
    text = re.sub(r"^.*?(?=Code:)", "", text, flags=re.DOTALL)
    return " ".join(text.split())[:300]


def cell(value: Any) -> Any:
    """A JSON-friendly, bounded form of a result value."""
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        return round(value, 4)
    text = str(value) if not isinstance(value, bytes) else value.decode("utf-8", "replace")
    return text if len(text) <= MAX_CELL_CHARS else text[:MAX_CELL_CHARS] + "..."


class Analytics(Protocol):
    def query(
        self, sql: str, parameters: Mapping[str, Any] | None = None
    ) -> tuple[list[str], list[list[Any]]]: ...


def _connect(config: Config, user: str, password: str) -> Client:
    return clickhouse_connect.get_client(
        host=config.clickhouse_host,
        port=config.clickhouse_port,
        username=user,
        password=password,
        database=config.clickhouse_db,
        send_receive_timeout=QUERY_TIMEOUT_S,
        autogenerate_session_id=False,
    )


class _PagedInitClient(HttpClient):
    """clickhouse-connect reads all of system.settings (over 1,800 rows) when it connects, which
    the profile's max_result_rows = 1000 refuses. This reads it in pages, so the limit stays.
    Relies on a private method of clickhouse-connect 1.14.0 (the version is pinned).
    """

    def _execute_operation(self, operation: Any) -> object:
        text = getattr(operation, "text", "")
        if "FROM system.settings" not in text:
            return super()._execute_operation(operation)
        rows: list[Any] = []
        for offset in range(0, 10_000, SETTINGS_PAGE):
            page = self.query(
                "SELECT name, value, readonly FROM system.settings ORDER BY name "  # noqa: S608
                f"LIMIT {SETTINGS_PAGE} OFFSET {offset}"
            )
            rows.extend(page.named_results())
            if page.row_count < SETTINGS_PAGE:
                break
        return rows


class ReadOnlyClickHouse:
    def __init__(self, config: Config) -> None:
        self._client = _PagedInitClient(
            interface="http",
            host=config.clickhouse_host,
            port=config.clickhouse_port,
            username=AGENT_USER,
            password=config.agent_password,
            database=config.clickhouse_db,
            send_receive_timeout=QUERY_TIMEOUT_S,
            autogenerate_session_id=False,
        )

    def query(
        self, sql: str, parameters: Mapping[str, Any] | None = None
    ) -> tuple[list[str], list[list[Any]]]:
        try:
            result = self._client.query(sql, parameters=dict(parameters or {}))
        except ClickHouseError as error:
            raise QueryError(stable_error(str(error))) from error
        except (TimeoutError, OSError) as error:
            raise QueryError(f"query failed: {type(error).__name__}") from error
        rows = [
            [cell(str(v) if isinstance(v, uuid.UUID) else v) for v in row]
            for row in result.result_rows
        ]
        return list(result.column_names), rows


def load_columns(config: Config) -> dict[str, set[str]]:
    """The columns of the allowed tables, as the read-only user sees them (its grants filter
    `system.columns`, so a table it may not read has none)."""
    _, rows = ReadOnlyClickHouse(config).query(
        "SELECT table, name FROM system.columns "
        "WHERE database = {db:String} AND table IN {tables:Array(String)}",
        {"db": config.clickhouse_db, "tables": list(ALLOWED_TABLES)},
    )
    columns: dict[str, set[str]] = {t: set() for t in ALLOWED_TABLES}
    for table, name in rows:
        columns[str(table)].add(str(name))
    if missing := [t for t, c in columns.items() if not c]:
        raise RuntimeError(
            f"tables missing or not readable in ClickHouse: {missing}; "
            "run `make ch-migrate ch-agent-user`"
        )
    return columns
