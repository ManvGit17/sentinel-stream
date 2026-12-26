"""The agent prompts: versioned in Langfuse, with the files in git as the source of truth."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

PROMPT_NAMES = (
    "triage",
    "investigator",
    "analyst",
    "responder",
    "followup_sql",
    "followup_answer",
)
LABEL = "production"
CANDIDATE_LABEL = "candidate"  # v2 (docs/adr/0037): stored beside production, never served
CANDIDATE_DIR = "v2"  # under the prompts directory; holds only the prompts that changed
CACHE_TTL_S = 300
LOCAL = "local"


def langfuse_name(name: str) -> str:
    return f"investigator-{name}"


def local_prompt(directory: Path, name: str) -> str:
    return (directory / f"{name}.md").read_text(encoding="utf-8").strip()


class PromptProvider:
    def __init__(self, directory: Path, client: Any = None) -> None:
        self._directory = directory
        self._client = client

    def fetch(self) -> dict[str, dict[str, str]]:
        """The prompts for one run: name -> {text, version}. A run keeps them in its state."""
        return {name: self._fetch_one(name) for name in PROMPT_NAMES}

    def _fetch_one(self, name: str) -> dict[str, str]:
        text = local_prompt(self._directory, name)
        if self._client is None:
            return {"text": text, "version": LOCAL}
        try:
            prompt = self._client.get_prompt(
                langfuse_name(name),
                label=LABEL,
                type="text",
                cache_ttl_seconds=CACHE_TTL_S,
                max_retries=0,
                fetch_timeout_seconds=5,
            )
        except Exception as error:  # unreachable or not pushed yet: the file is enough
            log.warning("prompt %s: using the local file (%s)", name, type(error).__name__)
            return {"text": text, "version": LOCAL}
        return {"text": str(prompt.prompt).strip(), "version": str(prompt.version)}


def push_prompts(
    directory: Path,
    client: Any,
    *,
    label: str = LABEL,
    names: tuple[str, ...] = PROMPT_NAMES,
) -> dict[str, str]:
    """Create a new version under `label` for every named prompt whose text changed."""
    outcome: dict[str, str] = {}
    for name in names:
        text = local_prompt(directory, name)
        try:
            current = client.get_prompt(
                langfuse_name(name), label=label, type="text", cache_ttl_seconds=0
            )
        except Exception:  # not created yet
            current = None
        if current is not None and str(current.prompt).strip() == text:
            outcome[name] = f"unchanged (version {current.version})"
            continue
        created = client.create_prompt(
            name=langfuse_name(name), prompt=text, labels=[label], type="text"
        )
        outcome[name] = f"created version {created.version}"
    return outcome


def push_candidates(directory: Path, client: Any) -> dict[str, str]:
    """Push the v2 prompts as `candidate`. The `production` versions are not touched."""
    changed = directory / CANDIDATE_DIR
    names = tuple(n for n in PROMPT_NAMES if (changed / f"{n}.md").is_file())
    return push_prompts(changed, client, label=CANDIDATE_LABEL, names=names)
