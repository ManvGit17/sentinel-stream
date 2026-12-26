"""Waiting requests are batched one model per file, for one subagent each."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from investigator.cli import subagent_for, write_batches
from sentinel_common.llm_exchange import read_jsonl


class Exchange:
    def open_records(self) -> list[SimpleNamespace]:
        models = ["claude-sonnet-5-6", "claude-opus-5-6", "claude-sonnet-5-6"]
        return [
            SimpleNamespace(
                request_id=str(i), role="r", node="n", incident_id="i", body={"model": m}
            )
            for i, m in enumerate(models)
        ]


def test_each_file_holds_one_model(tmp_path: Path) -> None:
    paths = write_batches(Exchange(), tmp_path, size=1)  # type: ignore[arg-type]
    assert [subagent_for(p) for p in paths] == ["opus", "sonnet", "sonnet"]
    assert all(len({r["body"]["model"] for r in read_jsonl(p)}) == 1 for p in paths)
