"""`import --promote` is allowed for dry-run stand-ins only."""

from __future__ import annotations

from typing import Any

import pytest
from sentinel_ml import registry


def manifest(model: str, dry_run: bool) -> dict[str, Any]:
    return {"model": model, "dry_run": dry_run}


@pytest.mark.ml
def test_a_dry_run_bundle_may_be_promoted() -> None:
    registry.check_promotable(manifest("flow-clf", True))


@pytest.mark.ml
def test_a_real_bundle_is_refused_and_pointed_at_ml_promote() -> None:
    with pytest.raises(SystemExit, match="make ml-promote"):
        registry.check_promotable(manifest("flow-clf", False))


@pytest.mark.ml
@pytest.mark.parametrize("dry_run", [True, False])
def test_the_holdout_model_is_never_promoted(dry_run: bool) -> None:
    with pytest.raises(SystemExit, match="never promoted"):
        registry.check_promotable(manifest("flow-clf-holdout", dry_run))
