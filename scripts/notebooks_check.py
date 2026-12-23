"""Run both Kaggle notebooks here, top to bottom, with DRY_RUN=1 against dist/kaggle.

uv run --group ml python -m scripts.notebooks_check

Package installation is skipped (SKIP_INSTALL=1): the locked environment already has them.
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

import nbformat
from nbclient import NotebookClient

DATASET = Path("dist/kaggle/sentinelstream-ml")
WORK = Path("dist/notebooks-check")


def main() -> int:
    notebooks = sorted(DATASET.glob("*.ipynb"))
    if not notebooks:
        raise SystemExit(f"no notebooks in {DATASET}: run `make kaggle-bundle` first")
    for path in notebooks:
        working = (WORK / path.stem).resolve()
        shutil.rmtree(working, ignore_errors=True)
        working.mkdir(parents=True)
        os.environ.update(
            DRY_RUN="1",
            RESUME_FROM="",
            SKIP_INSTALL="1",
            KAGGLE_INPUT=str(DATASET.resolve()),
            KAGGLE_WORKING=str(working),
        )
        notebook = nbformat.read(path, as_version=4)  # type: ignore[no-untyped-call]
        start = time.perf_counter()
        client = NotebookClient(notebook, timeout=1800, kernel_name="python3")
        try:
            client.execute()
        finally:  # keep the outputs, also of a failed run
            nbformat.write(notebook, working / path.name)  # type: ignore[no-untyped-call]
        produced = [p.name for p in working.glob("*.zip")]
        print(f"{path.name}: passed in {time.perf_counter() - start:.0f} s, wrote {produced}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
