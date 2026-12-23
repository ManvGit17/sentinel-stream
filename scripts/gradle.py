"""Run the correlator's Gradle wrapper, the same way from PowerShell and Git Bash.

python -m scripts.gradle spotlessCheck test
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECT = ROOT / "services" / "correlator"


def wrapper_command(platform: str = sys.platform) -> list[str]:
    """The wrapper script for an OS: gradlew.bat on Windows, ./gradlew elsewhere."""
    if platform.startswith("win"):
        return [str(PROJECT / "gradlew.bat")]
    return [str(PROJECT / "gradlew")]


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    return subprocess.run([*wrapper_command(), *args], cwd=PROJECT, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
