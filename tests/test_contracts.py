"""Every contract is a valid schema, every valid example passes, every invalid example fails."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from sentinel_common.contracts import CONTRACTS_DIR, TOPICS, load_schema, schema_path, validator

EXAMPLES = CONTRACTS_DIR / "examples"


def _examples(prefix: str) -> list[tuple[str, Path]]:
    return [
        (topic, path)
        for topic in TOPICS
        for path in sorted((EXAMPLES / topic).glob(f"{prefix}-*.json"))
    ]


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", [*TOPICS, "envelope", "common"])
def test_schema_is_valid_draft_2020_12(name: str) -> None:
    Draft202012Validator.check_schema(load_schema(name))


@pytest.mark.parametrize("topic", TOPICS)
def test_every_topic_has_a_schema_and_both_kinds_of_example(topic: str) -> None:
    assert schema_path(topic).exists()
    assert list((EXAMPLES / topic).glob("valid-*.json")), f"no valid example for {topic}"
    assert list((EXAMPLES / topic).glob("invalid-*.json")), f"no invalid example for {topic}"


@pytest.mark.parametrize(("topic", "path"), _examples("valid"), ids=lambda v: getattr(v, "name", v))
def test_valid_examples_pass(topic: str, path: Path) -> None:
    errors = [e.message for e in validator(topic).iter_errors(_load(path))]
    assert errors == []


@pytest.mark.parametrize(
    ("topic", "path"), _examples("invalid"), ids=lambda v: getattr(v, "name", v)
)
def test_invalid_examples_fail(topic: str, path: Path) -> None:
    assert not validator(topic).is_valid(_load(path))


def _valid_example(topic: str) -> dict[str, Any]:
    first = sorted((EXAMPLES / topic).glob("valid-*.json"))[0]
    data: dict[str, Any] = _load(first)
    return data


@pytest.mark.parametrize("topic", TOPICS)
@pytest.mark.parametrize("field", ["event_id", "ts", "source", "schema_version"])
def test_envelope_fields_are_required_on_every_topic(topic: str, field: str) -> None:
    message = _valid_example(topic)
    del message[field]
    assert not validator(topic).is_valid(message)


@pytest.mark.parametrize("topic", TOPICS)
def test_bad_uuid_is_rejected(topic: str) -> None:
    message = _valid_example(topic)
    message["event_id"] = "not-a-uuid"
    assert not validator(topic).is_valid(message)


def test_actions_must_be_simulated() -> None:
    message = _valid_example("actions.requested")
    del message["simulated"]
    assert not validator("actions.requested").is_valid(message)


def test_unknown_topic_raises() -> None:
    with pytest.raises(KeyError):
        validator("raw.unknown")


def test_incident_revision_is_optional_and_must_be_positive() -> None:
    message = _valid_example("incidents.open")
    assert validator("incidents.open").is_valid(message)
    del message["revision"]
    assert validator("incidents.open").is_valid(message)
    message["revision"] = 0
    assert not validator("incidents.open").is_valid(message)
