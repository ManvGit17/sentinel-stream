"""Every number in the evaluation index must be in the report it links."""

from __future__ import annotations

from pathlib import Path

from eval import readme_check

HEAD = "| Metric | Value | Conditions | Report | Command | Date |\n|---|---|---|---|---|---|\n"


def index(value: str, report: str = "r.md", date: str = "2026-01-02") -> str:
    return f"{HEAD}| m | {value} | 60 cases | [report]({report}) | `make x` | {date} |\n"


def test_a_backed_row_passes(tmp_path: Path) -> None:
    (tmp_path / "r.md").write_text("Run 2026-01-02: 0.5 over 60 cases, p95 12 ms", encoding="utf-8")
    assert readme_check.check(index("0.5"), tmp_path) == []


def test_unbacked_numbers_dates_and_links_are_reported(tmp_path: Path) -> None:
    (tmp_path / "r.md").write_text("Run 2026-01-02: 0.55 over 60 cases", encoding="utf-8")
    assert readme_check.check(index("0.5"), tmp_path) == ["m: 0.5 is not in r.md"]
    assert "m: 2026-03-04 is not in r.md" in readme_check.check(
        index("0.55", date="2026-03-04"), tmp_path
    )
    assert "report link" in readme_check.check(index("0.55", "gone.md"), tmp_path)[0]
    assert readme_check.check("no table", tmp_path) == ["no rows found"]


def test_the_committed_index_passes() -> None:
    text = readme_check.INDEX.read_text(encoding="utf-8")
    assert readme_check.check(text, readme_check.HERE) == []
