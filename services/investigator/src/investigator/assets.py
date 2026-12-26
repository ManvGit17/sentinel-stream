"""The lab asset inventory (infra/agents/assets.yaml)."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Asset:
    address: str
    name: str
    role: str
    protected: bool
    isolatable: bool


def normalise_address(text: str) -> str:
    """The canonical form of an IP address; other text (a host name) is returned as it is."""
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return text


class Assets:
    def __init__(self, assets: list[Asset]) -> None:
        self._by_key: dict[str, Asset] = {}
        for asset in assets:
            self._by_key[normalise_address(asset.address)] = asset
            self._by_key[asset.name] = asset

    def get(self, target: str) -> Asset | None:
        return self._by_key.get(normalise_address(target))


def load_assets(path: Path) -> Assets:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return Assets([Asset(**entry) for entry in data["assets"]])


def address_class(text: str) -> str:
    """private | public | special | hostname."""
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return "hostname"
    if (
        address.is_unspecified
        or address.is_loopback
        or address.is_multicast
        or address.is_link_local
        or address.is_reserved
    ):
        return "special"
    return "private" if address.is_private else "public"
