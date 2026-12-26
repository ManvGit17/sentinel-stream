"""Langfuse: one trace per investigation, kept across pauses. A no-op without keys.

The trace id is derived from the thread id, so the first start and every resume attach to the
same trace. Token and cost figures sent with the generations are estimates, and say so.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from langfuse import Langfuse, propagate_attributes
from langfuse.langchain import CallbackHandler

from investigator.llm import LLMResult, StateRef

log = logging.getLogger(__name__)


class Tracer:
    def __init__(self, client: Langfuse | None = None, public_key: str | None = None) -> None:
        self.client = client
        self._public_key = public_key

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Tracer:
        env = os.environ if env is None else env
        public, secret = env.get("LANGFUSE_PUBLIC_KEY"), env.get("LANGFUSE_SECRET_KEY")
        if not public or not secret:
            log.warning("no Langfuse keys: tracing is off")
            return cls()
        host = env.get("LANGFUSE_HOST") or "https://cloud.langfuse.com"
        return cls(Langfuse(public_key=public, secret_key=secret, host=host), public)

    def trace_id(self, thread_id: str) -> str | None:
        return Langfuse.create_trace_id(seed=thread_id) if self.client else None

    @contextmanager
    def run(
        self,
        thread_id: str,
        *,
        incident_id: str,
        revision: int,
        severity: str,
        degraded: bool,
        cached: bool = False,
    ) -> Iterator[list[Any]]:
        """Attributes and callbacks for one graph invocation."""
        trace_id = self.trace_id(thread_id)
        if trace_id is None:
            yield []
            return
        metadata = {
            "incident_id": incident_id,
            "revision": str(revision),
            "severity": severity,
            "degraded": str(degraded).lower(),
            "cached": str(cached).lower(),
        }
        tags = [f"incident_id:{incident_id}", f"severity:{severity}", f"revision:{revision}"]
        tags += ["degraded"] if degraded else []
        with propagate_attributes(
            session_id=incident_id, tags=tags, metadata=metadata, trace_name="investigation"
        ):
            yield [
                CallbackHandler(public_key=self._public_key, trace_context={"trace_id": trace_id})
            ]

    def generation(
        self, result: LLMResult[Any], ref: StateRef, body: dict[str, Any], text: str
    ) -> None:
        """One answered model call, as a generation under the node that is running."""
        if self.client is None:
            return
        try:
            self.client.start_observation(
                name=f"{result.node}:llm",
                as_type="generation",
                model=result.model,
                input=body,
                output=text,
                usage_details={"input": result.input_tokens, "output": result.output_tokens},
                cost_details={"total": result.cost_usd},
                metadata={"usage_estimated": True, "incident_id": ref.incident_id},
            ).end()
        except Exception as error:  # tracing must never fail a run
            log.warning("could not record a generation: %s", type(error).__name__)

    def flush(self) -> None:
        if self.client:
            self.client.flush()
