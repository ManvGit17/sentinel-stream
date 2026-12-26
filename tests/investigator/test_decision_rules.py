"""`make decide` and the gateway refuse the same decisions, for the same reason."""

from __future__ import annotations

import itertools

from gateway.db import DecisionContext
from gateway.db import decision_refusal as gateway_refusal
from investigator.store import decision_refusal


def test_both_paths_agree_on_every_combination() -> None:
    cases = itertools.product(
        (1, 2), ("awaiting_approval", "running", "done"), (True, False), (True, False)
    )
    for revision, status, allowed, decided in cases:
        mine = decision_refusal(
            proposal_revision=revision,
            latest_revision=2,
            run_status=status,
            gate_allowed=allowed,
            decided=decided,
        )
        theirs = gateway_refusal(DecisionContext(revision, 2, status, allowed, decided))
        assert mine == theirs
        assert (mine is None) == (
            revision == 2 and status == "awaiting_approval" and allowed and not decided
        )
