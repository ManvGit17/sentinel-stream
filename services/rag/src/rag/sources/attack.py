"""MITRE ATT&CK STIX 2.1 bundle -> one document per live technique.

Since ATT&CK v18 detection guidance is not a field of the technique. It lives in
x-mitre-detection-strategy objects (`detects` -> technique), which point to x-mitre-analytic
objects, whose log sources point to x-mitre-data-component objects.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from pathlib import Path
from typing import Any

from rag.documents import Document, Section, clean_text

log = logging.getLogger(__name__)

Obj = dict[str, Any]


def _live(obj: Obj) -> bool:
    return not obj.get("revoked") and not obj.get("x_mitre_deprecated")


def _tactics(technique: Obj) -> tuple[str, ...]:
    """Tactic short names from the technique's ATT&CK kill-chain entries.

    The STIX list sits under the one key that starts with `kill_chain`; in each entry the tactic
    is the value beside `kill_chain_name`. Both are found by that shape rather than by name.
    """
    tactics: list[str] = []
    for key, entries in technique.items():
        if not key.startswith("kill_chain") or not isinstance(entries, list):
            continue
        for entry in entries:
            if entry.get("kill_chain_name") != "mitre-attack":
                continue
            tactics.extend(str(v) for k, v in entry.items() if k != "kill_chain_name")
    return tuple(tactics)


def _reference(obj: Obj) -> Obj:
    for ref in obj.get("external_references", []):
        if ref.get("source_name") == "mitre-attack":
            return dict(ref)
    raise ValueError(f"no mitre-attack reference on {obj['id']}")


def _external_id(obj: Obj) -> str:
    return str(_reference(obj)["external_id"])


def _one_line(text: str) -> str:
    return " ".join(clean_text(text).split())


def load_bundle(path: Path) -> list[Obj]:
    with path.open(encoding="utf-8") as handle:
        objects: list[Obj] = json.load(handle)["objects"]
    return objects


def counts(objects: list[Obj]) -> dict[str, int]:
    """What the bundle holds (live objects and relationships), for the sanity check in the log."""
    live = [o for o in objects if _live(o)]

    def of_type(kind: str) -> int:
        return sum(o["type"] == kind for o in live)

    def relationships(kind: str) -> int:
        return sum(o["type"] == "relationship" and o["relationship_type"] == kind for o in live)

    techniques = [o for o in live if o["type"] == "attack-pattern"]
    return {
        "techniques": len(techniques),
        "subtechniques": sum(bool(o.get("x_mitre_is_subtechnique")) for o in techniques),
        "mitigations": of_type("course-of-action"),
        "detection_strategies": of_type("x-mitre-detection-strategy"),
        "analytics": of_type("x-mitre-analytic"),
        "data_components": of_type("x-mitre-data-component"),
        "tactics": of_type("x-mitre-tactic"),
        "mitigates": relationships("mitigates"),
        "detects": relationships("detects"),
        "subtechnique_of": relationships("subtechnique-of"),
    }


def _detection_paragraphs(strategy: Obj, by_id: dict[str, Obj]) -> list[str]:
    paragraphs = [f"Detection strategy {_external_id(strategy)}: {strategy['name']}."]
    components: dict[str, None] = {}
    for ref in strategy.get("x_mitre_analytic_refs", []):
        analytic = by_id.get(ref)
        if analytic is None or not _live(analytic):
            continue
        platforms = ", ".join(analytic.get("x_mitre_platforms", []))
        text = f"Analytic {_external_id(analytic)} ({platforms}): "
        text += _one_line(analytic.get("description", ""))
        sources = []
        for source in analytic.get("x_mitre_log_source_references", []):
            sources.append(f"{source['name']} ({source.get('channel', '')})")
            component = by_id.get(source.get("x_mitre_data_component_ref", ""))
            if component is not None and _live(component):
                components[component["name"]] = None
        if sources:
            text += f" Log sources: {'; '.join(sources)}."
        paragraphs.append(" ".join(text.split()))
    if components:
        paragraphs.append(f"Data components: {', '.join(components)}.")
    return paragraphs


def parse_attack(path: Path) -> list[Document]:
    objects = load_bundle(path)
    log.info("attack bundle parsed", extra={"counts": counts(objects)})
    by_id = {o["id"]: o for o in objects}
    detects: dict[str, list[Obj]] = defaultdict(list)
    mitigates: dict[str, list[tuple[Obj, str]]] = defaultdict(list)
    parents: dict[str, Obj] = {}
    for rel in objects:
        if rel["type"] != "relationship" or not _live(rel):
            continue
        source, target = by_id.get(rel["source_ref"]), by_id.get(rel["target_ref"])
        if source is None or target is None or not _live(source) or not _live(target):
            continue
        if rel["relationship_type"] == "detects" and source["type"] == "x-mitre-detection-strategy":
            detects[target["id"]].append(source)
        elif rel["relationship_type"] == "mitigates" and source["type"] == "course-of-action":
            mitigates[target["id"]].append((source, rel.get("description", "")))
        elif rel["relationship_type"] == "subtechnique-of":
            parents[source["id"]] = target

    documents = []
    for technique in objects:
        if technique["type"] != "attack-pattern" or not _live(technique):
            continue
        reference = _reference(technique)
        tid = str(reference["external_id"])
        title = f"{tid} {technique['name']}"
        technique_ids: tuple[str, ...] = (tid,)
        is_sub = bool(technique.get("x_mitre_is_subtechnique"))
        if is_sub:
            parent = parents[technique["id"]]
            parent_id = _external_id(parent)
            title += f" (sub-technique of {parent_id} {parent['name']})"
            technique_ids = (tid, parent_id)

        sections = [Section("overview", clean_text(technique.get("description", "")))]
        detection: list[str] = []
        for strategy in sorted(detects[technique["id"]], key=_external_id):
            detection += _detection_paragraphs(strategy, by_id)
        if detection:
            sections.append(Section("detection", "\n\n".join(detection)))
        mitigations = []
        for mitigation, description in sorted(
            mitigates[technique["id"]], key=lambda m: _external_id(m[0])
        ):
            text = _one_line(description or mitigation.get("description", ""))
            mitigations.append(f"{_external_id(mitigation)} {mitigation['name']}: {text}")
        if mitigations:
            sections.append(Section("mitigations", "\n\n".join(mitigations)))

        documents.append(
            Document(
                doc_id=f"attack:{tid}",
                source="attack",
                title=title,
                url=str(reference.get("url", "")),
                sections=tuple(s for s in sections if s.text),
                technique_ids=technique_ids,
                tactics=_tactics(technique),
                extra={
                    "platforms": ", ".join(technique.get("x_mitre_platforms", [])),
                    "is_subtechnique": "true" if is_sub else "false",
                },
            )
        )
    return sorted(documents, key=lambda d: d.doc_id)
