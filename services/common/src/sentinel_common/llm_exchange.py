"""Model calls as Messages-API-shaped records, answered outside the process that asks.

A request is the body an API call would carry, identified by the hash of that body, so one prompt
is answered once. A response is what the API would return, reduced to the fields used here. The
RAG judge (eval/rag) keeps the records in files; the investigator keeps them in Postgres.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Literal

import jsonschema

Role = Literal["cheap", "strong", "generator", "judge"]
RESPONSE_KEYS = ("id", "model", "stop_reason", "content", "answered_at")
# Which Claude Code subagent answers a request for a model id (the `model` of the Agent tool).
SUBAGENT_MODELS = {
    "claude-opus-5-6": "opus",
    "claude-sonnet-5-6": "sonnet",
    "claude-haiku-5-5": "haiku",
}


def request_id(body: Mapping[str, Any]) -> str:
    """sha256 of the body as canonical JSON."""
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def response_text(response: Mapping[str, Any]) -> str:
    return "".join(b["text"] for b in response["content"] if b.get("type") == "text")


def validate_answer(request: Mapping[str, Any], response: Mapping[str, Any]) -> list[str]:
    """Why a response does not answer a request; empty when it does.

    `request` has `id` and `body`; the body's `output_config.format.schema` is the answer schema.
    """
    if missing := [k for k in RESPONSE_KEYS if not response.get(k)]:
        return [f"missing {', '.join(missing)}"]
    if response["id"] != request["id"]:
        return ["id does not match the request"]
    if response["stop_reason"] != "end_turn":
        return [f"stop_reason is {response['stop_reason']!r}"]
    try:
        value = json.loads(response_text(response))
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as error:
        return [f"text is not JSON: {error}"]
    schema = request["body"]["output_config"]["format"]["schema"]
    try:
        jsonschema.validate(value, schema)
    except jsonschema.ValidationError as error:
        return [f"schema mismatch: {error.message}"]
    return []


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """The records of a JSON-lines file; none if the file does not exist."""
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def jsonl_line(record: Mapping[str, Any]) -> str:
    return json.dumps(record, ensure_ascii=False) + "\n"


def write_jsonl(path: Path, records: Iterable[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(jsonl_line(r) for r in records), encoding="utf-8", newline="\n")
