from __future__ import annotations

from rag.sources.kev import catalogue_info, parse_kev

from tests.rag.fakes import FIXTURES


def test_fields_and_text() -> None:
    [doc] = parse_kev(FIXTURES / "kev_mini.json")
    assert doc.doc_id == "kev:CVE-2024-0001"
    assert doc.title == "CVE-2024-0001 Acme Router"
    assert doc.url == "https://nvd.nist.gov/vuln/detail/CVE-2024-0001"
    assert doc.technique_ids == ()
    assert doc.extra == {
        "vendor": "Acme",
        "product": "Router",
        "date_added": "2024-02-01",
        "ransomware": "Unknown",
    }
    [section] = doc.sections
    assert section.text == (
        "Acme Router Command Injection Vulnerability. "
        "Acme Router allows command injection in the web interface. "
        "Required action: Apply vendor mitigations. Known ransomware campaign use: Unknown. "
        "CWEs: CWE-78. Added to KEV: 2024-02-01."
    )


def test_catalogue_info() -> None:
    info = catalogue_info(FIXTURES / "kev_mini.json")
    assert info == {"catalogVersion": "2026.01.01", "count": 1}
