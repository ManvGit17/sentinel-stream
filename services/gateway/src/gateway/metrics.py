"""Prometheus metrics of the gateway."""

from __future__ import annotations

from prometheus_client import Counter, Gauge

SSE_CLIENTS = Gauge("gw_sse_clients", "Connected live-stream clients")
EVENTS_SENT = Counter("gw_events_sent", "Events put on client queues", ["type"])
EVENTS_DROPPED = Counter("gw_events_dropped", "Events dropped because a client was slow")
LOGINS = Counter("gw_logins", "Login attempts", ["outcome"])
REFUSED = Counter("gw_refused_requests", "Requests refused, by status code", ["status"])
