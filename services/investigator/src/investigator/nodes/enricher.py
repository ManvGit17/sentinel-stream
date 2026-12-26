"""Enricher (no model): history of the entity in ClickHouse, its address class and asset."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from investigator import render
from investigator.assets import address_class, normalise_address
from investigator.clickhouse import QueryError
from investigator.deps import Deps
from investigator.state import InvestigationState

WINDOW = timedelta(hours=24)

PRIOR_INCIDENTS = """
SELECT incident_id, severity, first_seen, last_seen, alert_count, techniques
FROM incidents_open FINAL
WHERE key_value = {value:String} AND incident_id != {incident:UUID}
  AND last_seen >= {since:DateTime64(3, 'UTC')}
ORDER BY first_seen DESC, incident_id LIMIT 20
"""
ALERT_COUNTS = """
SELECT label, uniqExact(event_id) AS alerts, min(ts) AS first_seen, max(ts) AS last_seen
FROM alerts_scored
WHERE (src_ip = {value:String} OR dst_ip = {value:String} OR host = {value:String})
  AND ts >= {since:DateTime64(3, 'UTC')}
GROUP BY label ORDER BY label LIMIT 50
"""
INCIDENT_ENDPOINTS = """
SELECT DISTINCT src_ip, dst_ip, host
FROM alerts_scored
WHERE event_id IN {ids:Array(UUID)}
ORDER BY src_ip, dst_ip, host LIMIT 500
"""


def _parse_ts(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def enricher(state: InvestigationState, deps: Deps) -> dict[str, Any]:
    incident = state["incident"]
    stack = render.stack_for(state, deps)
    value = incident["correlation_key"]["value"]
    since = _parse_ts(incident["first_seen"]) - WINDOW
    errors: list[str] = []

    def rows(name: str, sql: str, parameters: dict[str, Any]) -> list[dict[str, Any]] | None:
        try:
            columns, data = deps.analytics.query(sql, parameters)
        except QueryError as error:
            errors.append(f"enricher {name}: {error}")
            return None
        return [dict(zip(columns, row, strict=True)) for row in data]

    prior = rows(
        "prior incidents",
        PRIOR_INCIDENTS,
        {"value": value, "incident": incident["incident_id"], "since": since},
    )
    counts = rows("alert counts", ALERT_COUNTS, {"value": value, "since": since})
    endpoints = rows("endpoints", INCIDENT_ENDPOINTS, {"ids": sorted(incident["alert_ids"])})

    addresses = {normalise_address(value)}
    for row in endpoints or []:
        addresses.update(normalise_address(str(v)) for v in row.values() if v)

    entities = []
    for address in sorted(addresses):
        asset = deps.assets.get(address)
        entities.append(
            {
                "value": address,
                "class": address_class(address),
                "asset": f"{asset.name} ({asset.role})" if asset else None,
                "protected": asset.protected if asset else False,
            }
        )

    items = [
        ("prior incidents for the correlation key, 24 h", prior),
        ("alerts by label for the entity, 24 h", counts),
        ("addresses and hosts in the incident's alerts", entities),
    ]
    enrichment, evidence = [], {}
    for number, (title, data) in enumerate(items, 1):
        key = f"enr:{number}"
        content = "unavailable" if data is None else data
        evidence[key] = f"{title}\n{render.untrusted(stack, 'enrichment', content)}"
        enrichment.append({"id": key, "title": title, "data": data})
    return {
        "enrichment": enrichment,
        "evidence": evidence,
        "incident_addresses": sorted(addresses),
        "errors": errors,
    }
