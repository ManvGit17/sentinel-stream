"""Runs queued follow-ups, one at a time, apart from the investigations' cap (docs/adr/0036)."""

from __future__ import annotations

import logging
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from langgraph.types import Command

from investigator import metrics
from investigator.followup import thread_of
from investigator.graph import pending_interrupts
from investigator.llm import ExchangeStore
from investigator.prompts import PromptProvider
from investigator.store import PgStore

log = logging.getLogger("investigator")

BUDGET_REASON = "this hour's model budget is spent"


class Followups:
    def __init__(
        self, graph: Any, store: PgStore, exchange: ExchangeStore, prompts: PromptProvider
    ) -> None:
        self.graph = graph
        self.store = store
        self.exchange = exchange
        self.prompts = prompts
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="followup")
        self._running: Future[None] | None = None

    def _config(self, followup_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": thread_of(followup_id)}, "run_name": "followup"}

    def tick(self, budget_spent: bool) -> None:
        if self._running and not self._running.done():
            return
        if waiting := self.store.followups("waiting_llm"):
            self._resume(waiting[0])
            return  # one at a time: nothing else starts while one waits
        for row in self.store.followups("queued"):
            if budget_spent:
                self.store.set_followup(str(row["id"]), "refused", BUDGET_REASON)
                continue
            self._running = self._pool.submit(self.run, row, None)
            return

    def _resume(self, row: dict[str, Any]) -> None:
        followup_id = str(row["id"])
        if any(r.open for r in self.exchange.thread_records(thread_of(followup_id))):
            return
        interrupts = pending_interrupts(self.graph, self._config(followup_id))
        command: Command[Any] = Command(resume={i.id: True for i in interrupts})
        self._running = self._pool.submit(self.run, row, command if interrupts else None)

    def _input(self, row: dict[str, Any]) -> dict[str, Any] | None:
        """A new thread gets its input; a thread cut short by a restart continues (None)."""
        config = self._config(str(row["id"]))
        if self.graph.get_state(config).values:
            return None
        payload = self.store.incident_payload(str(row["incident_id"]), row["revision"])
        if payload is None:
            raise LookupError("the incident of this question is gone")
        return {
            "followup_id": str(row["id"]),
            "question": row["question"],
            "incident": payload,
            "revision": row["revision"],
            "prompts": self.prompts.fetch(),
        }

    def run(self, row: dict[str, Any], command: Any) -> None:
        followup_id = str(row["id"])
        extra = {"incident_id": str(row["incident_id"])}
        try:
            config = self._config(followup_id)
            self.graph.invoke(command or self._input(row), config, durability="sync")
            if pending_interrupts(self.graph, config):
                self.store.set_followup(followup_id, "waiting_llm")
                return
            metrics.RUNS.labels("followup").inc()
            log.info("follow-up answered", extra=extra)
        except Exception as error:
            log.exception("follow-up failed", extra=extra)
            self.store.set_followup(followup_id, "failed", f"{type(error).__name__}: {error}")

    def shutdown(self) -> None:
        self._pool.shutdown(wait=True)
