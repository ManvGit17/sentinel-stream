"""What the graph nodes need from outside, as protocols, so tests can stand in for each."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from investigator.assets import Assets
from investigator.clickhouse import Analytics
from investigator.llm import LLMClient


class KnowledgeHit(Protocol):
    @property
    def doc_id(self) -> str: ...
    @property
    def title(self) -> str: ...
    @property
    def url(self) -> str: ...
    @property
    def text(self) -> str: ...
    @property
    def technique_ids(self) -> tuple[str, ...]: ...


class Knowledge(Protocol):
    """The part of rag.retrieve.Retriever the graph uses."""

    def search(
        self, query: str, *, k: int = 5, technique_id: str | None = None
    ) -> Sequence[KnowledgeHit]: ...


class RunStore(Protocol):
    """What a run writes. Every write is keyed, so a node that runs again changes nothing."""

    def save_proposals(
        self, incident_id: str, revision: int, proposals: list[dict[str, Any]]
    ) -> None: ...
    def set_proposal_status(self, proposal_id: str, status: str) -> None: ...
    def save_report(self, report: dict[str, Any]) -> None: ...
    def save_steps(self, incident_id: str, revision: int, steps: list[dict[str, Any]]) -> None: ...
    def add_audit(self, entry: dict[str, Any]) -> None: ...


class ActionPublisher(Protocol):
    def publish(self, incident_id: str, message: dict[str, Any]) -> None: ...


@dataclass
class Deps:
    llm: LLMClient
    analytics: Analytics
    columns: dict[str, set[str]]
    knowledge: Knowledge
    assets: Assets
    quarantine_key: str
    store: RunStore
    publisher: ActionPublisher
