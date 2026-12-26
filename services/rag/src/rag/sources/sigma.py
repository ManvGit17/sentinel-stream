"""SigmaHQ rules (the extracted sigma_core release) -> one document per rule."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import yaml

from rag.documents import Document, Section, clean_text

log = logging.getLogger(__name__)

SIGMA_RELEASE = "r2026-07-01"
DETECTION_LIMIT = 1500  # characters of the re-serialised detection mapping
_BASE_URL = f"https://github.com/SigmaHQ/sigma/blob/{SIGMA_RELEASE}/"
_TECHNIQUE = re.compile(r"attack\.(t\d{4}(?:\.\d{3})?)")
_TACTIC = re.compile(r"attack\.([a-z]+(?:[_-][a-z]+)*)")
_CVE = re.compile(r"cve\.(\d{4})[.-](\d+)")


def _tags(tags: list[str]) -> tuple[tuple[str, ...], tuple[str, ...], list[str]]:
    techniques: dict[str, None] = {}
    tactics: dict[str, None] = {}
    cves: list[str] = []
    for tag in (str(t).lower() for t in tags):
        if match := _TECHNIQUE.fullmatch(tag):
            tid = match[1].upper()
            techniques[tid] = None
            if "." in tid:
                techniques[tid.split(".")[0]] = None
        elif match := _TACTIC.fullmatch(tag):
            tactics[match[1].replace("_", "-")] = None
        elif match := _CVE.fullmatch(tag):
            cves.append(f"CVE-{match[1]}-{match[2]}")
    return tuple(techniques), tuple(tactics), cves


def _rule_text(rule: dict[str, Any]) -> str:
    title = str(rule["title"]).rstrip(".")
    paragraphs = [clean_text(f"{title}. {rule.get('description', '')}").replace("\n\n", " ")]
    logsource = rule.get("logsource") or {}
    parts = [f"{k}={logsource[k]}" for k in ("product", "category", "service") if logsource.get(k)]
    if parts:
        paragraphs.append(f"Log source: {', '.join(parts)}")
    detection = yaml.safe_dump(rule["detection"], sort_keys=False, width=1000).strip()
    paragraphs.append(f"Detection: {detection[:DETECTION_LIMIT]}")
    if false_positives := rule.get("falsepositives"):
        paragraphs.append(f"False positives: {'; '.join(str(f) for f in false_positives)}")
    paragraphs.append(f"Level: {rule.get('level', 'unknown')} Status: {rule.get('status', '')}")
    return "\n\n".join(paragraphs)


def parse_sigma(root: Path) -> list[Document]:
    """`root` is the folder the release zip was extracted into; URLs use paths relative to it."""
    documents: dict[str, Document] = {}
    skipped = 0
    for path in sorted(root.rglob("*.yml")):
        with path.open(encoding="utf-8") as handle:
            # safe_load_all only: rule files are downloaded data and must never build objects.
            loaded = list(yaml.safe_load_all(handle))
        for rule in loaded:
            if not isinstance(rule, dict) or not all(
                rule.get(k) for k in ("title", "id", "detection")
            ):
                continue
            if rule.get("status") in ("deprecated", "unsupported"):
                skipped += 1
                continue
            doc_id = f"sigma:{rule['id']}"
            if doc_id in documents:
                raise ValueError(f"duplicate Sigma rule id {rule['id']} in {path.name}")
            technique_ids, tactics, cves = _tags(rule.get("tags") or [])
            extra = {"level": str(rule.get("level", "")), "status": str(rule.get("status", ""))}
            if cves:
                extra["cves"] = ", ".join(cves)
            documents[doc_id] = Document(
                doc_id=doc_id,
                source="sigma",
                title=str(rule["title"]),
                url=_BASE_URL + path.relative_to(root).as_posix(),
                sections=(Section("rule", _rule_text(rule)),),
                technique_ids=technique_ids,
                tactics=tactics,
                extra=extra,
            )
    log.info("sigma rules parsed", extra={"rules": len(documents), "skipped": skipped})
    return [documents[k] for k in sorted(documents)]
