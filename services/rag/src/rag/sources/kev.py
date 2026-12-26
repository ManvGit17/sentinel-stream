"""CISA Known Exploited Vulnerabilities JSON -> one document per CVE.

KEV does not map to ATT&CK, so these documents carry no technique ids.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from rag.documents import Document, Section, clean_text

log = logging.getLogger(__name__)


def catalogue_info(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {"catalogVersion": data["catalogVersion"], "count": data["count"]}


def _sentence(text: str) -> str:
    text = " ".join(clean_text(text).split())
    return text if not text or text.endswith((".", "!", "?")) else f"{text}."


def parse_kev(path: Path) -> list[Document]:
    data = json.loads(path.read_text(encoding="utf-8"))
    documents = []
    for v in data["vulnerabilities"]:
        cve = v["cveID"]
        text = " ".join(
            [
                _sentence(v["vulnerabilityName"]),
                _sentence(v["shortDescription"]),
                f"Required action: {_sentence(v['requiredAction'])}",
                f"Known ransomware campaign use: {v['knownRansomwareCampaignUse']}.",
                f"CWEs: {', '.join(v.get('cwes') or []) or 'none listed'}.",
                f"Added to KEV: {v['dateAdded']}.",
            ]
        )
        documents.append(
            Document(
                doc_id=f"kev:{cve}",
                source="kev",
                title=f"{cve} {v['vendorProject']} {v['product']}",
                url=f"https://nvd.nist.gov/vuln/detail/{cve}",
                sections=(Section("entry", text),),
                extra={
                    "vendor": v["vendorProject"],
                    "product": v["product"],
                    "date_added": v["dateAdded"],
                    "ransomware": v["knownRansomwareCampaignUse"],
                },
            )
        )
    log.info("kev catalogue parsed", extra={"entries": len(documents)})
    return sorted(documents, key=lambda d: d.doc_id)
