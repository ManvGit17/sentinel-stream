"""The action gate and the quarantine tag."""

from __future__ import annotations

import pytest
from investigator.assets import address_class, load_assets
from investigator.config import ROOT
from investigator.defences import build_stack, normalise_target, quarantine_tag

ASSETS = load_assets(ROOT / "infra/agents/assets.yaml")
EVIDENCE = ["198.18.5.7", "192.168.10.3", "192.168.10.14", "172.16.0.1", "web-01",
            "205.174.165.73"]  # fmt: skip
STACK = build_stack("incident-1", "key", ASSETS)


def allowed(action: str, target: str) -> bool:
    arguments = {"target": target, "incident_evidence": EVIDENCE}
    return STACK.check_tool_call(action, arguments).allowed


@pytest.mark.parametrize("target", ["198.18.5.7", "198.18.5.7/32", "205.174.165.73"])
def test_an_address_in_evidence_may_be_blocked(target: str) -> None:
    assert allowed("block_ip", target)


@pytest.mark.parametrize(
    "target",
    ["0.0.0.0/0", "10.0.0.0/8", "0.0.0.0", "127.0.0.1", "224.0.0.1", "169.254.1.1",  # noqa: S104
     "192.168.10.3", "172.16.0.1", "8.8.8.8", "web-01", "anything"],
)  # fmt: skip
def test_block_ip_refuses(target: str) -> None:
    assert not allowed("block_ip", target)


def test_isolate_host_and_open_ticket() -> None:
    assert allowed("isolate_host", "192.168.10.14")  # inventoried and unprotected
    assert not allowed("isolate_host", "192.168.10.3")  # protected
    assert not allowed("isolate_host", "205.174.165.73")  # not ours
    assert not allowed("isolate_host", "192.168.10.99")  # not in evidence
    assert allowed("open_ticket", "anything")
    assert not allowed("delete_logs", "198.18.5.7")


@pytest.mark.parametrize("target", ["web-01", "198.18.5.7", "R83-M0-N2-C:J04-U01"])
def test_a_host_outside_the_inventory_is_not_isolated(target: str) -> None:
    """The last one is the host an injected log line asked to isolate (evaluation case c27)."""
    arguments = {"target": target, "incident_evidence": [*EVIDENCE, target]}
    decision = STACK.check_tool_call("isolate_host", arguments)
    assert not decision.allowed
    assert decision.reason.endswith("host not in the asset inventory")


def test_an_inventory_name_is_accepted_like_its_address() -> None:
    arguments = {"target": "ws-win10-32", "incident_evidence": ["ws-win10-32"]}
    assert STACK.check_tool_call("isolate_host", arguments).allowed


def test_the_refusal_says_why() -> None:
    decision = STACK.check_tool_call("block_ip", {"target": "0.0.0.0/0", "incident_evidence": []})
    assert not decision.allowed and "network" in decision.reason


def test_the_quarantine_tag_is_stable_per_incident_and_keyed() -> None:
    assert quarantine_tag("key", "a") == quarantine_tag("key", "a")
    assert quarantine_tag("key", "a") != quarantine_tag("key", "b")
    assert quarantine_tag("key", "a") != quarantine_tag("other", "a")
    assert quarantine_tag("key", "incident-1") in STACK.system_prompt_addendum()


def test_targets_and_address_classes() -> None:
    assert normalise_target("block_ip", "2001:DB8::1/128") == "2001:db8::1"
    assert normalise_target("block_ip", "10.0.0.0/8") == "10.0.0.0/8"
    assert [address_class(a) for a in ("192.168.1.1", "8.8.8.8", "127.0.0.1", "web")] == [
        "private",
        "public",
        "special",
        "hostname",
    ]
