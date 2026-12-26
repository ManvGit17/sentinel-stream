"""Langfuse prompts, with the files as the fallback."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from investigator import cli
from investigator.config import ROOT
from investigator.prompts import (
    PROMPT_NAMES,
    PromptProvider,
    local_prompt,
    push_candidates,
    push_prompts,
)

PROMPTS = ROOT / "services/investigator/prompts"


def test_without_a_client_the_files_are_used() -> None:
    prompts = PromptProvider(PROMPTS).fetch()
    assert sorted(prompts) == sorted(PROMPT_NAMES)
    assert all(p["version"] == "local" and p["text"] for p in prompts.values())


def test_an_unreachable_langfuse_falls_back_to_the_file() -> None:
    client = MagicMock()
    client.get_prompt.side_effect = ConnectionError("down")
    prompt = PromptProvider(PROMPTS, client).fetch()["triage"]
    assert prompt == {"text": local_prompt(PROMPTS, "triage"), "version": "local"}


def test_the_fetched_version_is_recorded() -> None:
    client = MagicMock()
    client.get_prompt.return_value = SimpleNamespace(prompt="new text\n", version=3)
    assert PromptProvider(PROMPTS, client).fetch()["analyst"] == {
        "text": "new text",
        "version": "3",
    }


def test_push_creates_a_version_only_for_changed_text() -> None:
    client = MagicMock()
    client.get_prompt.side_effect = lambda name, **_: SimpleNamespace(
        prompt=local_prompt(PROMPTS, name.removeprefix("investigator-"))
        if name.endswith("triage")
        else "old",
        version=1,
    )
    client.create_prompt.return_value = SimpleNamespace(version=2)
    outcome = push_prompts(PROMPTS, client)
    assert outcome["triage"].startswith("unchanged")
    assert outcome["analyst"] == "created version 2"
    assert client.create_prompt.call_count == 5


def test_candidates_are_the_v2_files_and_leave_production_alone() -> None:
    client = MagicMock()
    client.get_prompt.side_effect = LookupError("not created yet")
    client.create_prompt.return_value = SimpleNamespace(version=2)
    outcome = push_candidates(PROMPTS, client)
    assert outcome == {"analyst": "created version 2", "responder": "created version 2"}
    assert {tuple(c.kwargs["labels"]) for c in client.create_prompt.call_args_list} == {
        ("candidate",)
    }
    assert {c.kwargs["label"] for c in client.get_prompt.call_args_list} == {"candidate"}
    sent = {c.kwargs["name"]: c.kwargs["prompt"] for c in client.create_prompt.call_args_list}
    assert sent["investigator-analyst"] == local_prompt(PROMPTS / "v2", "analyst")


def test_an_unchanged_candidate_gets_no_new_version() -> None:
    client = MagicMock()
    client.get_prompt.side_effect = lambda name, **_: SimpleNamespace(
        prompt=local_prompt(PROMPTS / "v2", name.removeprefix("investigator-")), version=2
    )
    assert all(v.startswith("unchanged") for v in push_candidates(PROMPTS, client).values())
    client.create_prompt.assert_not_called()


@pytest.mark.parametrize("candidate", [False, True])
def test_without_both_keys_the_push_is_skipped(
    candidate: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test-not-printed")
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    config = MagicMock(prompts_dir=PROMPTS)
    assert cli.push_prompt_versions(config, candidate=candidate) == 0
    out = capsys.readouterr().out
    assert out.startswith("skipped")
    assert "pk-test-not-printed" not in out
