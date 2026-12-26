"""Create .env from .env.example, replacing placeholder passwords with random local values.

An existing .env keeps every value it has; only secrets it does not name yet are appended.
Prints only variable names, never values.
"""

from __future__ import annotations

import secrets
import sys
from pathlib import Path

from sentinel_common.settings import PLACEHOLDER as PLACEHOLDER

ROOT = Path(__file__).resolve().parent.parent


def render(example: str) -> tuple[str, list[str]]:
    """Return the .env text and the names of variables that received generated secrets."""
    lines: list[str] = []
    generated: list[str] = []
    for line in example.splitlines():
        name, sep, value = line.partition("=")
        if sep and not line.lstrip().startswith("#") and value.strip() == PLACEHOLDER:
            lines.append(f"{name}={secrets.token_urlsafe(24)}")
            generated.append(name)
        else:
            lines.append(line)
    return "\n".join(lines) + "\n", generated


def missing_secrets(example: str, current: str) -> tuple[str, list[str]]:
    """Lines to append to an existing .env for the secrets it does not have, and their names."""
    present = {
        line.partition("=")[0].strip()
        for line in current.splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    }
    wanted = []
    for line in example.splitlines():
        name, sep, value = line.partition("=")
        comment = line.lstrip().startswith("#")
        if sep and not comment and value.strip() == PLACEHOLDER and name not in present:
            wanted.append(line)
    if not wanted:
        return "", []
    text, generated = render("\n".join(wanted))
    newline = "" if not current or current.endswith("\n") else "\n"
    return newline + text, generated


def main() -> int:
    env_path = ROOT / ".env"
    if env_path.exists():
        example = (ROOT / ".env.example").read_text(encoding="utf-8")
        text, generated = missing_secrets(example, env_path.read_text(encoding="utf-8"))
        if not generated:
            print(".env already exists; leaving it unchanged.")
            return 0
        with env_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        print(f"Added generated values to .env for: {', '.join(generated)}")
        return 0
    text, generated = render((ROOT / ".env.example").read_text(encoding="utf-8"))
    env_path.write_text(text, encoding="utf-8", newline="\n")
    print(f"Wrote .env with generated values for: {', '.join(generated)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
