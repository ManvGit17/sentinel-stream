"""The correlator dashboard file is generated from eval/correlation/panels.py and must not drift."""

from __future__ import annotations

from eval.correlation import panels


def test_the_dashboard_json_matches_the_panel_list() -> None:
    assert panels.DASHBOARD.read_text(encoding="utf-8") == panels.render()


def test_every_panel_has_an_expression_and_a_unique_title() -> None:
    titles = [p.title for p in panels.PANELS]
    assert len(set(titles)) == len(titles) and all(p.expr for p in panels.PANELS)


def test_evaluation_looks_back_five_minutes() -> None:
    assert "[1m]" not in panels.for_evaluation(panels.PANELS[0].expr)
