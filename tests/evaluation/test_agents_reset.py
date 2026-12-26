"""`make agents-reset` closes what is unfinished and writes no load result."""

from __future__ import annotations

from typing import Any

import pytest

from eval.agents import common, run_agent_load


class Pool:
    closed = False

    def close(self) -> None:
        self.closed = True


class Harness:
    seen: list[tuple[bool, str]] = []  # noqa: RUF012

    def __init__(self, cfg: Any) -> None:
        self.pool = Pool()

    def prepare(self, reset_leftovers: bool, error: str) -> int:
        self.seen.append((reset_leftovers, error))
        return 3


def test_reset_only_closes_the_leftovers_and_saves_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a reset must not write results")

    monkeypatch.setattr(run_agent_load, "Harness", Harness)
    monkeypatch.setattr(run_agent_load, "status_counts", lambda pool: {"queued": 3})
    monkeypatch.setattr(run_agent_load, "save", refuse)
    monkeypatch.setattr(common, "write_json", refuse)
    monkeypatch.setattr(common, "config", lambda: None)

    assert run_agent_load.main(["--reset-only"]) == 0
    assert Harness.seen == [(True, "reset before a new run")]
    assert "closed 3 unfinished" in capsys.readouterr().out
