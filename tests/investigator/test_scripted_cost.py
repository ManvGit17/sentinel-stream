"""The load test's two parameters of the scripted backend, and its separate verdict cache."""

from __future__ import annotations

from typing import Any

import fakeredis
from investigator.admission import Queue
from investigator.config import Price
from investigator.graph import build_graph
from investigator.llm_scripted import ScriptedLLM
from langgraph.checkpoint.memory import InMemorySaver

from tests.investigator import fakes

PRICES = {"cheap": Price(1.0, 2.0), "strong": Price(10.0, 20.0)}


def test_delay_and_notional_cost(monkeypatch: Any) -> None:
    slept: list[float] = []
    monkeypatch.setattr("investigator.llm_scripted.time.sleep", slept.append)
    costs: list[float] = []
    llm = ScriptedLLM(
        on_usage=lambda result, *_: costs.append(result.cost_usd),
        delay_s=2.0,
        notional_prices=PRICES,
    )
    graph = build_graph(fakes.make_deps(llm, store=fakes.MemoryStore()), InMemorySaver())
    llm.state_of = lambda thread: graph.get_state({"configurable": {"thread_id": thread}}).values
    config: Any = {"configurable": {"thread_id": f"{fakes.INCIDENT_ID}:1"}}
    graph.invoke(fakes.initial_state(fakes.incident()), config)
    assert slept == [2.0] * 4
    assert len(costs) == 4 and all(c > 0 for c in costs)


def test_scripted_cache_entries_are_invisible_to_the_model_queue() -> None:
    redis = fakeredis.FakeRedis()
    scripted = Queue(redis, cache_prefix="scripted:")
    scripted.cache_set("fp", "report-1")
    assert scripted.cache_get("fp") == "report-1"
    assert Queue(redis).cache_get("fp") is None
    assert Queue(redis, verdict_cache=False, cache_prefix="scripted:").cache_get("fp") is None
