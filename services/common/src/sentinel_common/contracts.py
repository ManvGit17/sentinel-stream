"""Load the JSON Schema contracts in contracts/ and build validators for them.

The directory is $SENTINEL_CONTRACTS_DIR, defaulting to the repo's contracts/ found from this file.
"""

from __future__ import annotations

import json
import os
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

CONTRACTS_DIR = Path(
    os.environ.get("SENTINEL_CONTRACTS_DIR") or Path(__file__).resolve().parents[4] / "contracts"
)
TOPICS = ("raw.flows", "raw.logs", "alerts.scored", "incidents.open", "actions.requested")


def schema_path(name: str) -> Path:
    return CONTRACTS_DIR / f"{name}.schema.json"


def load_schema(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(schema_path(name).read_text(encoding="utf-8"))
    return data


@cache
def registry() -> Registry[Any]:
    """All schemas in contracts/, addressable by their urn:sentinelstream:contracts:* ids."""
    resources = []
    for path in sorted(CONTRACTS_DIR.glob("*.schema.json")):
        schema = json.loads(path.read_text(encoding="utf-8"))
        resources.append((schema["$id"], Resource.from_contents(schema, DRAFT202012)))
    return Registry().with_resources(resources)


@cache
def validator(topic: str) -> Draft202012Validator:
    """Validator for a topic, with format checking on (uuid, date-time, ipv4, ipv6)."""
    if topic not in TOPICS:
        raise KeyError(f"no contract for topic {topic!r}")
    return Draft202012Validator(
        load_schema(topic),
        registry=registry(),
        format_checker=Draft202012Validator.FORMAT_CHECKER,
    )
