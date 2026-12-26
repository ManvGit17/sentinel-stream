"""One subagent never gets two requests for the same case and step."""

from __future__ import annotations

from eval.agents.split_batches import split


def request(number: int, incident: str, purpose: str, model: str = "m") -> dict[str, object]:
    return {
        "id": str(number),
        "incident_id": incident,
        "purpose": purpose,
        "body": {"model": model},
    }


def test_repeats_of_a_case_go_to_different_groups() -> None:
    requests = [
        request(1, "a", "analyst"),
        request(2, "b", "analyst"),
        request(3, "a", "analyst"),
        request(4, "a", "responder"),
        request(5, "a", "analyst", "other"),
    ]
    groups = split(requests)
    assert {key: [r["id"] for r in value] for key, value in groups.items()} == {
        ("m", 0): ["1", "2", "4"],
        ("m", 1): ["3"],
        ("other", 0): ["5"],
    }
