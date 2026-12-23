from __future__ import annotations

import shutil
from collections.abc import Mapping
from pathlib import Path

import pytest
from prometheus_client import REGISTRY
from scorers import flows
from scorers.registry import Resolved
from scorers.reloader import Member, ModelHolder, NoModelError

from tests.scorers.stubs import make_ae, make_clf


class FakeSource:
    """Registry stand-in: each model name maps to a (version, folder) that tests can change."""

    def __init__(self) -> None:
        self.versions: dict[str, tuple[str, Path]] = {}
        self.down = False

    def resolve(self, name: str, alias: str) -> Resolved:
        if self.down:
            raise ConnectionError("registry down")
        version, folder = self.versions[name]
        return Resolved(name, version, str(folder))

    def fetch(self, resolved: Resolved, cache_dir: Path) -> Path:
        from scorers import bundle

        bundle.verify_files(Path(resolved.source))
        target = cache_dir / resolved.name / resolved.version
        if not target.exists():
            shutil.copytree(resolved.source, target)
        return target


def build(members: Mapping[str, Member]) -> flows.FlowModels:
    return flows.load_models(members, "flow-clf", "flow-ae", 1)


def failures() -> float:
    labels = {"model": "flow-clf+flow-ae"}
    return REGISTRY.get_sample_value("model_reload_failures_total", labels) or 0.0


def setup(tmp_path: Path) -> tuple[FakeSource, ModelHolder[flows.FlowModels]]:
    source = FakeSource()
    source.versions = {
        "flow-clf": ("1", make_clf(tmp_path / "clf1")),
        "flow-ae": ("1", make_ae(tmp_path / "ae1")),
    }
    holder = ModelHolder(
        ["flow-clf", "flow-ae"], source, "production", build, tmp_path / "cache", 30.0
    )
    holder.start()
    return source, holder


def test_a_new_version_swaps(tmp_path: Path) -> None:
    source, holder = setup(tmp_path)
    old = holder.current
    source.versions = {
        "flow-clf": ("2", make_clf(tmp_path / "clf2", version="v2", scale=2.0)),
        "flow-ae": ("2", make_ae(tmp_path / "ae2", version="v2")),
    }
    assert holder.reload_once() is True
    assert holder.current is not old and holder.current.clf_version == "flow-clf@2"
    assert holder.reload_once() is False  # same version: nothing to do


def test_a_bad_new_version_keeps_the_old_one(tmp_path: Path) -> None:
    source, holder = setup(tmp_path)
    before = failures()
    bad = make_clf(tmp_path / "clf2", version="v2")
    (bad / "model.txt").write_text("corrupted")  # hash no longer matches the manifest
    source.versions["flow-clf"] = ("2", bad)
    assert holder.reload_once() is False
    assert holder.current.clf_version == "flow-clf@1"
    assert failures() == before + 1


def test_a_pair_with_different_thresholds_is_refused(tmp_path: Path) -> None:
    source, holder = setup(tmp_path)
    before = failures()
    source.versions["flow-clf"] = ("2", make_clf(tmp_path / "clf2", version="v2", tau1=0.9))
    assert holder.reload_once() is False
    assert holder.current.clf_version == "flow-clf@1" and failures() == before + 1


def test_a_registry_outage_keeps_serving(tmp_path: Path) -> None:
    source, holder = setup(tmp_path)
    source.down = True
    assert holder.reload_once() is False
    assert holder.current.clf_version == "flow-clf@1"


def test_startup_falls_back_to_the_cached_models(tmp_path: Path) -> None:
    source, _ = setup(tmp_path)
    source.down = True
    restarted = ModelHolder(
        ["flow-clf", "flow-ae"], source, "production", build, tmp_path / "cache", 30.0
    )
    restarted.start()
    assert restarted.current.clf_version == "flow-clf@1"


def test_startup_with_nothing_cached_fails(tmp_path: Path) -> None:
    source = FakeSource()
    source.down = True
    holder = ModelHolder(
        ["flow-clf", "flow-ae"], source, "production", build, tmp_path / "empty", 30.0
    )
    with pytest.raises(NoModelError):
        holder.start()
