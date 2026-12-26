"""Prometheus metrics of the agent layer. Token and cost figures are estimates (docs/adr/0027)."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

QUEUE_DEPTH = Gauge("inv_queue_depth", "Incidents waiting to be investigated")
QUEUE_WAIT = Histogram(
    "inv_queue_wait_seconds",
    "Time from arrival to the start of an investigation",
    buckets=(1, 5, 15, 60, 300, 900, 1800, 3600, 7200),
)
ACTIVE = Gauge("inv_active", "Investigations counted toward the concurrency cap")
BUDGET_SPENT = Gauge("inv_budget_spent_usd", "Estimated model cost in the current UTC hour")
CACHE_HITS = Counter("inv_cache_hits", "Incidents answered from the verdict cache")
CACHE_MISSES = Counter("inv_cache_misses", "Incidents not found in the verdict cache")
RUNS = Counter("inv_runs", "Investigations by outcome", ["outcome"])
LLM_REQUESTS = Counter("inv_llm_requests", "Model requests", ["role", "status"])
LLM_PENDING = Gauge("inv_llm_pending", "Model requests waiting for an answer")
TOKENS = Counter("inv_estimated_tokens", "Estimated tokens", ["role", "direction"])
GATE_BLOCKS = Counter("inv_gate_blocks", "Proposals refused by the action gate", ["action_type"])
LLM_BACKEND = Gauge("inv_llm_backend", "1 for the backend in use", ["backend"])
REVISION_IGNORED = Counter(
    "inv_revision_ignored", "Later revisions of a reported incident that changed nothing"
)
