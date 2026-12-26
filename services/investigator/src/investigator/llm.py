"""How a graph node calls a model: through the exchange, pausing until the answer is there.

`ExchangeLLM.structured` builds an API-shaped request body and looks for an answer under the
body's hash. Without one it records the request as pending and interrupts the graph; LangGraph
runs the node again from its start when the thread is resumed, the same body is built, and the
answer is found. The body therefore has no timestamps, random values or unordered collections.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, TypeVar

from langgraph.types import interrupt
from pydantic import BaseModel, ValidationError
from sentinel_common.llm_exchange import request_id, response_text, validate_answer

from investigator.config import Price

T = TypeVar("T", bound=BaseModel)
AgentRole = Literal["cheap", "strong"]
MAX_TOKENS = 4096
MAX_REJECTIONS = 2  # a rejected answer is asked again once; the second rejection fails the node


class LLMFailed(RuntimeError):
    """No acceptable answer could be had for a request."""


@dataclass(frozen=True)
class StateRef:
    incident_id: str
    thread_id: str


@dataclass(frozen=True)
class LLMResult[T]:
    value: T
    request_id: str
    role: AgentRole
    node: str
    model: str  # what answered
    input_tokens: int  # estimates
    output_tokens: int
    cost_usd: float

    def call_record(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "role": self.role,
            "node": self.node,
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": self.cost_usd,
        }


class LLMClient(Protocol):
    def structured(
        self,
        *,
        role: AgentRole,
        node: str,
        system: str,
        user: str,
        schema: type[T],
        state_ref: StateRef,
    ) -> LLMResult[T]: ...


@dataclass(frozen=True)
class ExchangeRecord:
    request_id: str
    role: str
    incident_id: str
    thread_id: str
    node: str
    body: dict[str, Any]
    status: str = "pending"  # pending | answered | rejected
    response: dict[str, Any] | None = None
    reject_count: int = 0
    reject_reasons: tuple[str, ...] = ()

    @property
    def open(self) -> bool:
        """Still waiting for an answer."""
        return self.status == "pending" or (
            self.status == "rejected" and self.reject_count < MAX_REJECTIONS
        )


class ExchangeStore(Protocol):
    def get(self, key: str) -> ExchangeRecord | None: ...
    def insert_pending(self, record: ExchangeRecord) -> None: ...
    def open_records(self) -> list[ExchangeRecord]: ...
    def thread_records(self, thread_id: str) -> list[ExchangeRecord]: ...
    def answer(self, key: str, response: dict[str, Any]) -> None: ...
    def reject(self, key: str, reasons: list[str]) -> None: ...
    def claim_usage(self, key: str) -> bool:
        """True the first time only, so a call is charged and traced once."""
        ...


class MemoryExchange:
    def __init__(self) -> None:
        self.records: dict[str, ExchangeRecord] = {}
        self.claimed: set[str] = set()

    def get(self, key: str) -> ExchangeRecord | None:
        return self.records.get(key)

    def insert_pending(self, record: ExchangeRecord) -> None:
        self.records.setdefault(record.request_id, record)

    def open_records(self) -> list[ExchangeRecord]:
        return [r for r in self.records.values() if r.open]

    def thread_records(self, thread_id: str) -> list[ExchangeRecord]:
        return [r for r in self.records.values() if r.thread_id == thread_id]

    def answer(self, key: str, response: dict[str, Any]) -> None:
        self.records[key] = replace(self.records[key], status="answered", response=response)

    def reject(self, key: str, reasons: list[str]) -> None:
        record = self.records[key]
        self.records[key] = replace(
            record,
            status="rejected",
            reject_count=record.reject_count + 1,
            reject_reasons=(*record.reject_reasons, *reasons),
        )

    def claim_usage(self, key: str) -> bool:
        if key in self.claimed:
            return False
        self.claimed.add(key)
        return True


def submit_answer(store: ExchangeStore, answer: Mapping[str, Any]) -> tuple[bool, list[str]]:
    """Check an answer against its request and store it as answered or rejected."""
    record = store.get(str(answer.get("id")))
    if record is None or not record.open:
        return False, ["no pending request with this id"]
    errors = validate_answer({"id": record.request_id, "body": record.body}, answer)
    if errors:
        store.reject(record.request_id, errors)
        return False, errors
    response = {k: answer[k] for k in ("id", "model", "stop_reason", "content", "answered_at")}
    store.answer(record.request_id, response)
    return True, []


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / 4)


def estimate_cost(price: Price, input_tokens: int, output_tokens: int) -> float:
    return (input_tokens * price.input + output_tokens * price.output) / 1_000_000


def request_body(model: str, system: str, user: str, schema: type[BaseModel]) -> dict[str, Any]:
    return {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "system": system,
        "messages": [{"role": "user", "content": user}],
        "output_config": {"format": {"type": "json_schema", "schema": schema.model_json_schema()}},
    }


class ExchangeLLM:
    def __init__(
        self,
        store: ExchangeStore,
        models: Mapping[str, str],
        prices: Mapping[str, Price],
        on_usage: Callable[[LLMResult[Any], StateRef, dict[str, Any], str], None] | None = None,
    ) -> None:
        self._store = store
        self._models = models
        self._prices = prices
        self._on_usage = on_usage

    def structured(
        self,
        *,
        role: AgentRole,
        node: str,
        system: str,
        user: str,
        schema: type[T],
        state_ref: StateRef,
    ) -> LLMResult[T]:
        body = request_body(self._models[role], system, user, schema)
        key = request_id(body)
        while True:
            record = self._store.get(key)
            if record is not None and not record.open:
                break
            if record is None:
                self._store.insert_pending(
                    ExchangeRecord(
                        request_id=key,
                        role=role,
                        incident_id=state_ref.incident_id,
                        thread_id=state_ref.thread_id,
                        node=node,
                        body=body,
                    )
                )
            # On a resumed run, interrupt() first returns the resume values of earlier pauses of
            # this node; the loop goes on until an unused one raises or the answer is stored.
            interrupt({"kind": "llm_pending", "request_id": key})

        if record.status != "answered" or record.response is None:
            raise LLMFailed(f"{node}: answer rejected: {'; '.join(record.reject_reasons)}")
        text = response_text(record.response)
        try:
            value = schema.model_validate_json(text)
        except ValidationError as error:
            raise LLMFailed(f"{node}: answer does not fit {schema.__name__}: {error}") from error
        tokens_in = estimate_tokens(system + user)
        tokens_out = estimate_tokens(text)
        result = LLMResult(
            value=value,
            request_id=key,
            role=role,
            node=node,
            model=str(record.response["model"]),
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            cost_usd=estimate_cost(self._prices[role], tokens_in, tokens_out),
        )
        if self._on_usage and self._store.claim_usage(key):
            self._on_usage(result, state_ref, body, text)
        return result


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
