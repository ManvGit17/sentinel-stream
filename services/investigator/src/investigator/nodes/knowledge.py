"""Knowledge (no model): ATT&CK, Sigma and KEV passages for the incident's techniques and labels."""

from __future__ import annotations

from typing import Any

from investigator.deps import Deps
from investigator.state import InvestigationState

PER_TECHNIQUE = 3
FOR_LABELS = 5
MAX_TEXT_CHARS = 1500


def knowledge(state: InvestigationState, deps: Deps) -> dict[str, Any]:
    incident = state["incident"]
    labels = " ".join(sorted(incident["counts_by_label"]))
    searches = [
        (f"{technique} {labels}", technique, PER_TECHNIQUE)
        for technique in sorted(incident.get("techniques", []))
    ]
    searches.append((f"{labels} {' '.join(sorted(incident['tactics']))}".strip(), None, FOR_LABELS))

    found: dict[str, dict[str, Any]] = {}
    for query, technique, k in searches:
        for hit in deps.knowledge.search(query, k=k, technique_id=technique):
            found.setdefault(
                hit.doc_id,
                {
                    "doc_id": hit.doc_id,
                    "title": hit.title,
                    "url": hit.url,
                    "technique_ids": sorted(hit.technique_ids),
                    "text": hit.text[:MAX_TEXT_CHARS],
                },
            )
    evidence = {
        f"kb:{doc_id}": (
            f"{hit['title']} ({hit['url']})\n"
            f"technique_ids: {', '.join(hit['technique_ids']) or 'none'}\n{hit['text']}"
        )
        for doc_id, hit in found.items()
    }
    return {"knowledge_hits": list(found.values()), "evidence": evidence}
