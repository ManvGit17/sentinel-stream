"""The agent service wakes only runs listed in investigator.incidents, never evaluation runs."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from investigator.service import Runner
from investigator.state import thread_id

from eval.agents.run_quality import thread
from tests.investigator import fakes


def test_without_incident_rows_no_graph_thread_is_touched() -> None:
    graph, store, exchange = MagicMock(), MagicMock(), MagicMock()
    store.with_status.return_value = []
    nothing: Any = MagicMock()
    Runner(graph, store, nothing, exchange, nothing, nothing).resume_answered()
    store.with_status.assert_called_once_with("waiting_llm")
    assert not graph.mock_calls and not exchange.mock_calls


def test_evaluation_thread_ids_cannot_be_an_incidents() -> None:
    assert thread("A-v1", "c01") == "eval:A-v1:c01"
    assert not thread_id(fakes.INCIDENT_ID, 1).startswith("eval:")
