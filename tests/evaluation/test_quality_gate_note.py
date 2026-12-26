"""The report says which recorded proposals today's action gate would treat differently."""

from __future__ import annotations

from investigator.assets import Asset, Assets

from eval.agents import quality_report

ASSETS = Assets(
    [
        Asset("192.168.10.50", "web-server", "web server", protected=False, isolatable=True),
        Asset("192.168.10.3", "dns", "DNS", protected=True, isolatable=False),
    ]
)


def proposal(action: str, target: str) -> dict[str, object]:
    return {"action_type": action, "target": target, "allowed": True, "reason": ""}


def test_the_refused_isolations_are_counted_from_the_recorded_proposals() -> None:
    outputs = {
        "A-v1": {"c01": {"proposals": [proposal("isolate_host", "10.60.4.41")]}},
        "B-v1": {
            "c01": {
                "proposals": [
                    proposal("isolate_host", "192.168.10.50"),
                    proposal("isolate_host", "192.168.10.3"),
                    proposal("block_ip", "10.60.4.41"),
                ]
            }
        },
    }
    note = "\n".join(quality_report.gate_note(outputs, ASSETS))
    assert "refuses 2 of the 3 recorded `isolate_host` proposals" in note
    assert "was not recorded" in note
    assert "do not use the gate" in note
