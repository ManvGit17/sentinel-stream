"""Check that every number in eval/README.md is in the report it links (`make eval-readme-check`).

Each table row is: metric, value, conditions, report, command, date. The numbers in the value,
conditions and date cells must appear, written the same way, in the linked report.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence
from pathlib import Path

HERE = Path(__file__).resolve().parent
INDEX = HERE / "README.md"
COLUMNS = ("Metric", "Value", "Conditions", "Report", "Command", "Date")
NUMBER = re.compile(r"(?<![\w.])\d+(?:,\d{3})*(?:\.\d+)?(?![\d])")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
LINK = re.compile(r"\[[^\]]*\]\(([^)#]+)\)")


def numbers(text: str) -> set[str]:
    """Numbers as written; a date counts as one."""
    return set(DATE.findall(text)) | set(NUMBER.findall(DATE.sub(" ", text)))


def rows(text: str) -> list[list[str]]:
    """The data rows of every table that has the index's columns."""
    found: list[list[str]] = []
    inside = False
    for line in text.splitlines():
        if not line.startswith("|"):
            inside = False
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if tuple(cells) == COLUMNS:
            inside = True
        elif inside and not set(line) <= set("|-: "):
            found.append(cells)
    return found


def check(text: str, base: Path) -> list[str]:
    """What is wrong with the index; empty when every number is backed."""
    errors: list[str] = []
    table = rows(text)
    if not table:
        errors.append("no rows found")
    for cells in table:
        if len(cells) != len(COLUMNS):
            errors.append(f"{cells[0]}: needs {len(COLUMNS)} cells")
            continue
        metric, value, conditions, report, command, date = cells
        link = LINK.search(report)
        if not link or not (base / link[1]).is_file():
            errors.append(f"{metric}: the report link does not lead to a file")
            continue
        if not command.startswith("`"):
            errors.append(f"{metric}: no command")
        if not DATE.fullmatch(date):
            errors.append(f"{metric}: no date")
        backed = numbers((base / link[1]).read_text(encoding="utf-8"))
        for number in sorted(numbers(f"{value} {conditions} {date}") - backed):
            errors.append(f"{metric}: {number} is not in {link[1]}")
    return errors


def main(argv: Sequence[str] | None = None) -> int:
    text = INDEX.read_text(encoding="utf-8")
    errors = check(text, HERE)
    for error in errors:
        print(error)
    print(f"{len(rows(text))} rows checked, {len(errors)} problems")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
