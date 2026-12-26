from __future__ import annotations

from rag.documents import Document, clean_text
from rag.sources.attack import counts, load_bundle, parse_attack

from tests.rag.fakes import FIXTURES

BUNDLE = FIXTURES / "attack_mini.json"
# The fixture spells the STIX kill-chain keys with JSON \u escapes; json.load restores the real
# key names, so the parser sees exactly what an ATT&CK bundle contains.
STIX_KILL_CHAIN_KEY = "kill_chain_ph\u0061ses"


def test_fixture_uses_the_real_stix_key() -> None:
    techniques = [o for o in load_bundle(BUNDLE) if o["type"] == "attack-pattern"]
    assert techniques and all(STIX_KILL_CHAIN_KEY in o for o in techniques)


def documents() -> dict[str, Document]:
    return {d.doc_id: d for d in parse_attack(BUNDLE)}


def section(doc: Document, name: str) -> str:
    return next(s.text for s in doc.sections if s.name == name)


def test_revoked_techniques_are_skipped() -> None:
    assert sorted(documents()) == ["attack:T1110", "attack:T1110.001"]


def test_ids_titles_tactics_and_parent() -> None:
    parent, sub = documents()["attack:T1110"], documents()["attack:T1110.001"]
    assert parent.title == "T1110 Brute Force"
    assert parent.technique_ids == ("T1110",)
    assert parent.tactics == ("credential-access",)
    assert parent.url == "https://attack.mitre.org/T1110"
    assert parent.extra["platforms"] == "Linux, Windows"
    assert sub.title == "T1110.001 Password Guessing (sub-technique of T1110 Brute Force)"
    assert sub.technique_ids == ("T1110.001", "T1110")
    assert [s.name for s in sub.sections] == ["overview"]


def test_overview_is_cleaned() -> None:
    overview = section(documents()["attack:T1110"], "overview")
    assert overview == (
        "Adversaries may guess passwords.\n\nSee Valid Accounts on sshd for <username>."
    )


def test_detection_paragraphs() -> None:
    paragraphs = section(documents()["attack:T1110"], "detection").split("\n\n")
    assert paragraphs == [
        "Detection strategy DET0001: Detect repeated logon failures.",
        "Analytic AN0001 (Linux): Watch for many failed logons. "
        "Log sources: auditd:SYSCALL (execve); linux:syslog (sshd).",
        "Analytic AN0002 (Windows): Watch event 4625. "
        "Log sources: WinEventLog:Security (EventCode=4625).",
        "Data components: User Account Authentication.",
    ]


def test_mitigation_paragraphs() -> None:
    paragraphs = section(documents()["attack:T1110"], "mitigations").split("\n\n")
    assert paragraphs == [
        "M1032 Multi-factor Authentication: MFA blocks a guessed password.",
        "M1036 Account Use Policies: Lock accounts after failures.",
    ]


def test_counts_ignore_revoked_and_deprecated() -> None:
    found = counts(load_bundle(BUNDLE))
    assert found["techniques"] == 2
    assert found["subtechniques"] == 1
    assert found["mitigations"] == 2
    assert found["analytics"] == 2
    assert found["mitigates"] == 3  # relationships, including the one from a deprecated mitigation


def test_clean_text_keeps_paragraphs() -> None:
    assert clean_text("a  b\nc\n\n\n d (Citation: X) .") == "a b c\n\nd."
