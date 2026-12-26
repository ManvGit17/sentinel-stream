from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from rag.documents import Document
from rag.sources.sigma import DETECTION_LIMIT, parse_sigma

from tests.rag.fakes import FIXTURES


def documents() -> dict[str, Document]:
    return {d.title: d for d in parse_sigma(FIXTURES / "sigma_mini")}


def test_multi_document_yaml_and_deprecated_rules() -> None:
    assert sorted(documents()) == ["Long Rule", "SSH Failed Logon Burst"]


def test_tags_become_techniques_tactics_and_cves() -> None:
    rule = documents()["SSH Failed Logon Burst"]
    assert rule.doc_id == "sigma:11111111-1111-1111-1111-111111111111"
    assert rule.technique_ids == ("T1110.001", "T1110")
    assert rule.tactics == ("credential-access", "command-and-control")
    assert rule.extra["cves"] == "CVE-2024-0001"
    assert rule.url == "https://github.com/SigmaHQ/sigma/blob/r2026-07-01/brute.yml"


def test_rule_section() -> None:
    [section] = documents()["SSH Failed Logon Burst"].sections
    assert section.name == "rule"
    paragraphs = section.text.split("\n\n")
    assert paragraphs[0] == (
        "SSH Failed Logon Burst. Detects many failed SSH logons from one source."
    )
    assert paragraphs[1] == "Log source: product=linux, service=sshd"
    assert paragraphs[2].startswith("Detection: keywords:\n- Failed password")
    assert paragraphs[3] == "False positives: Mistyped passwords"
    assert paragraphs[4] == "Level: medium Status: test"


def test_long_detection_is_cut() -> None:
    [section] = documents()["Long Rule"].sections
    detection = next(p for p in section.text.split("\n\n") if p.startswith("Detection: "))
    assert len(detection) == len("Detection: ") + DETECTION_LIMIT


def test_python_tags_are_refused(tmp_path: Path) -> None:
    marker = tmp_path / "executed"
    (tmp_path / "evil.yml").write_text(
        f"title: x\nid: y\ndetection: !!python/object/apply:pathlib.Path.touch [{marker}]\n",
        encoding="utf-8",
    )
    with pytest.raises(yaml.constructor.ConstructorError):
        parse_sigma(tmp_path)
    assert not marker.exists()
