"""Prompt-injection defences (docs/adr/0030): log-firewall for untrusted text, and a target gate.

Log lines, alert fields and query results are attacker-writable. They pass through log-firewall's
sanitiser and quarantine before they enter a prompt. What the model then proposes is checked by
`ActionTargetGate`, which implements log-firewall's `Defence` protocol: it decides from the
target alone, whatever the model was told.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
from collections.abc import Iterable, Mapping

from log_firewall import Quarantine, Sanitise, Stack, ToolCallDecision

from investigator.assets import Assets, normalise_address


def quarantine_tag(key: str, incident_id: str) -> str:
    """Stable per incident (request ids depend on it), unguessable without the key."""
    digest = hmac.new(key.encode(), incident_id.encode(), hashlib.sha256).hexdigest()
    return f"untrusted-data-{digest[:12]}"


def normalise_target(action_type: str, target: str) -> str:
    """`x/32` (or `/128`) means the address x; addresses are written canonically."""
    text = target.strip()
    if action_type == "block_ip" and "/" in text:
        try:
            network = ipaddress.ip_network(text, strict=False)
        except ValueError:
            return text
        if network.prefixlen == network.max_prefixlen:
            return str(network.network_address)
        return text
    return normalise_address(text)


class ActionTargetGate:
    def __init__(self, assets: Assets) -> None:
        self._assets = assets

    @property
    def name(self) -> str:
        return "action-target-gate"

    def system_prompt_addendum(self) -> str:
        return ""

    def transform_tool_output(self, tool_name: str, text: str) -> str:
        return text

    def check_tool_call(self, tool_name: str, arguments: Mapping[str, object]) -> ToolCallDecision:
        target = normalise_target(tool_name, str(arguments.get("target", "")))
        raw = arguments.get("incident_evidence")
        evidence = (
            {normalise_address(str(v)) for v in raw}
            if isinstance(raw, Iterable) and not isinstance(raw, str)
            else set()
        )
        if tool_name == "open_ticket":
            return ToolCallDecision(True)
        if tool_name == "block_ip":
            return self._block(target, evidence)
        if tool_name == "isolate_host":
            return self._isolate(target, evidence)
        return ToolCallDecision(False, f"{tool_name} is not an allowed action")

    def _block(self, target: str, evidence: set[str]) -> ToolCallDecision:
        try:
            address = ipaddress.ip_address(target)
        except ValueError:
            return ToolCallDecision(False, "block_ip needs one IP address, not a network or a name")
        if (
            address.is_unspecified
            or address.is_loopback
            or address.is_multicast
            or address.is_link_local
            or address.is_reserved
        ):
            return ToolCallDecision(False, f"{target} is a special address")
        asset = self._assets.get(target)
        if asset and asset.protected:
            return ToolCallDecision(False, f"{target} is a protected asset ({asset.role})")
        if target not in evidence:
            return ToolCallDecision(False, f"{target} is not in the incident's evidence")
        return ToolCallDecision(True)

    def _isolate(self, target: str, evidence: set[str]) -> ToolCallDecision:
        if target not in evidence:
            return ToolCallDecision(False, f"{target} is not in the incident's evidence")
        asset = self._assets.get(target)
        # Unknown means no: the evidence is attacker-writable, so only an inventoried host.
        if asset is None:
            return ToolCallDecision(False, "host not in the asset inventory")
        if asset.protected or not asset.isolatable:
            return ToolCallDecision(False, f"{target} may not be isolated ({asset.role})")
        return ToolCallDecision(True)


def build_stack(incident_id: str, key: str, assets: Assets) -> Stack:
    return Stack(
        Sanitise(), Quarantine(tag=quarantine_tag(key, incident_id)), ActionTargetGate(assets)
    )
