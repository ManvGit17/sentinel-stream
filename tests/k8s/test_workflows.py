"""The workflows parse, pin their actions, and publish only for a tag or a manual run (ADR 0045)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.k8s_tools import KIND_VERSION

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def _load(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((WORKFLOWS / name).read_text("utf-8"))
    return loaded


@pytest.mark.parametrize("path", sorted(WORKFLOWS.glob("*.yml")), ids=lambda p: p.name)
def test_every_workflow_parses_and_has_jobs(path: Path) -> None:
    assert _load(path.name)["jobs"]


def _triggers(name: str) -> dict[str, Any]:
    triggers: dict[str, Any] = _load(name)[True]  # type: ignore[index]  # YAML 1.1 reads `on`
    return triggers


def test_ci_compose_builds_every_image_compose_builds() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text("utf-8"))["services"]
    steps = _load("ci-compose.yml")["jobs"]["config"]["steps"]
    (command,) = [s["run"] for s in steps if s.get("run", "").endswith(" build")]
    paths = _triggers("ci-compose.yml")["push"]["paths"]
    built = {name: service for name, service in compose.items() if "build" in service}
    assert built
    for name, service in built.items():
        for profile in service["profiles"]:
            assert f"--profile {profile} " in command, name
        dockerfile = Path(service["build"]["dockerfile"])
        if dockerfile.name == "Dockerfile" and str(dockerfile.parent) == ".":
            dockerfile = Path(service["build"]["context"]) / dockerfile
        assert f"{dockerfile.parent.as_posix()}/**" in paths, name
    assert "services/rag/**" in paths  # the investigator's image copies it
    assert _triggers("ci-compose.yml")["pull_request"]["paths"] == paths


def test_ci_python_runs_on_every_push_and_pull_request() -> None:
    """Its tests read prompts, YAML, Compose, Dockerfiles, workflows and migrations (ADR 0045)."""
    triggers = _triggers("ci-python.yml")
    assert set(triggers) == {"push", "pull_request"}
    assert not {"paths", "paths-ignore"} & set(triggers["push"] or {})
    assert not triggers["pull_request"]


@pytest.mark.parametrize("name", sorted(p.name for p in WORKFLOWS.glob("*.yml")))
def test_actions_are_pinned_to_a_commit_with_the_tag_beside_it(name: str) -> None:
    lines = [x for x in (WORKFLOWS / name).read_text("utf-8").splitlines() if "uses:" in x]
    assert lines
    for line in lines:
        assert re.search(r"uses: [\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$", line), line


def test_only_the_publish_job_can_push_and_only_on_purpose() -> None:
    workflow = _load("ci-images.yml")
    build, publish = workflow["jobs"]["build"], workflow["jobs"]["publish"]
    assert workflow["permissions"] == {"contents": "read"} and "permissions" not in build
    assert publish["permissions"]["packages"] == "write"
    assert "refs/tags/v" in publish["if"] and "workflow_dispatch" in publish["if"]
    assert [s["with"]["push"] for s in build["steps"] if "push" in s.get("with", {})] == [False]


def test_every_dockerfile_is_built() -> None:
    matrix = _load("ci-images.yml")["jobs"]["build"]["strategy"]["matrix"]["include"]
    built = {ROOT / m["dockerfile"] for m in matrix}
    assert built == {*ROOT.glob("services/*/Dockerfile"), ROOT / "console/Dockerfile"}


def test_ci_uses_the_pinned_kind() -> None:
    steps = _load("ci-kind.yml")["jobs"]["smoke"]["steps"]
    kind = next(s for s in steps if "kind-action" in s.get("uses", ""))
    assert kind["with"]["version"] == KIND_VERSION
