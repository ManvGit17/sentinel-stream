"""Create .env from .env.example, replacing placeholder passwords with random local values.

Never overwrites an existing .env. Prints only variable names, never values.
"""

from __future__ import annotations

import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER = "change-me-local-only"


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


def main() -> int:
    env_path = ROOT / ".env"
    if env_path.exists():
        print(".env already exists; leaving it unchanged.")
        return 0
    text, generated = render((ROOT / ".env.example").read_text(encoding="utf-8"))
    env_path.write_text(text, encoding="utf-8", newline="\n")
    print(f"Wrote .env with generated values for: {', '.join(generated)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
