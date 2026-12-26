"""Shared by the agent-layer checks: Postgres rows, rounds and Markdown tables."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from investigator.config import Config, load_environment
from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from sentinel_common.llm_exchange import read_jsonl

HERE = Path(__file__).resolve().parent


def config() -> Config:
    load_environment()
    return Config.from_env()


def connect(cfg: Config) -> Connection[DictRow]:
    return Connection.connect(cfg.postgres_dsn, autocommit=True, row_factory=dict_row)


def rounds_for(cfg: Config, request_ids: Iterable[str]) -> int:
    """How many rounds handed out at least one of these requests.

    Running `make llm-round` again before anything was answered lists the same requests; that
    is not counted as another round.
    """
    wanted = set(request_ids)
    count, previous = 0, None
    for entry in read_jsonl(cfg.exchange_dir / "rounds.jsonl"):
        ids = set(entry["ids"])
        if ids != previous and wanted & ids:
            count += 1
        previous = ids
    return count


def table(header: Sequence[str], rows: Iterable[Sequence[Any]]) -> list[str]:
    def cells(row: Sequence[Any]) -> str:
        return "| " + " | ".join(str(c).replace("|", "\\|").replace("\n", " ") for c in row) + " |"

    return [cells(header), cells(["---"] * len(header)), *(cells(r) for r in rows)]


def verdict_word(ok: bool) -> str:
    return "pass" if ok else "FAIL"


def write_json(path: Path, value: Any) -> None:
    text = json.dumps(value, indent=2, default=str) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
