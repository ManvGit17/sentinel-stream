from __future__ import annotations

from scripts.make_env import PLACEHOLDER, missing_secrets, render

EXAMPLE = f"""# comment with {PLACEHOLDER}
POSTGRES_USER=sentinel
POSTGRES_PASSWORD={PLACEHOLDER}
GRAFANA_ADMIN_PASSWORD={PLACEHOLDER}
"""


def test_placeholders_are_replaced_and_other_lines_kept() -> None:
    text, generated = render(EXAMPLE)
    assert PLACEHOLDER not in text.splitlines()[2]
    assert "POSTGRES_USER=sentinel" in text
    assert text.startswith("# comment with")
    assert generated == ["POSTGRES_PASSWORD", "GRAFANA_ADMIN_PASSWORD"]


def test_each_secret_is_different() -> None:
    text, _ = render(EXAMPLE)
    values = [line.split("=", 1)[1] for line in text.splitlines()[2:4]]
    assert values[0] != values[1]
    assert all(len(v) >= 24 for v in values)


def test_an_existing_env_only_gains_the_missing_secrets() -> None:
    current = "POSTGRES_PASSWORD=kept"
    text, added = missing_secrets(EXAMPLE, current)
    assert added == ["GRAFANA_ADMIN_PASSWORD"]
    assert text.startswith("\nGRAFANA_ADMIN_PASSWORD=")
    assert PLACEHOLDER not in text
    assert missing_secrets(EXAMPLE, current + text) == ("", [])
