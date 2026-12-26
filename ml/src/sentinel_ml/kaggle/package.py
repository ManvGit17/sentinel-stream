"""Build the folder that becomes the private Kaggle dataset `sentinelstream-ml`.

python -m sentinel_ml.kaggle.package
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from sentinel_ml import bundle, config
from sentinel_ml.stages import read_json

log = logging.getLogger("kaggle.package")

OUT = Path("dist/kaggle/sentinelstream-ml")
SOURCES = (Path("ml/src"), Path("services/common/src"), Path("services/replayer/src"))
NOTEBOOKS = Path("ml/notebooks")
# Kaggle has its own CUDA torch; installing another one would break it. setuptools stays Kaggle's
# too: its torch needs an older one than ours.
_DROPPED = re.compile(r"^(torch|setuptools|nvidia-[\w-]+|triton)(?![\w.-])|^--(extra-)?index-url")
_EXPORT = (
    # Only what training imports: not the dev group (every other service), not the registry client.
    *("uv", "export", "--package", "sentinel-ml", "--extra", "train", "--no-dev"),
    *("--prune", "mlflow-skinny", "--no-hashes", "--no-emit-workspace", "--locked"),
)


def filter_requirements(text: str) -> str:
    return "".join(line + "\n" for line in text.splitlines() if not _DROPPED.match(line.strip()))


def export_requirements() -> str:
    text = subprocess.run(_EXPORT, capture_output=True, text=True, check=True).stdout
    return filter_requirements(text)


def zip_code(target: Path) -> None:
    commit, dirty = bundle.git_revision()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for source in SOURCES:
            for path in sorted(source.rglob("*")):
                if path.is_file() and "__pycache__" not in path.parts:
                    archive.write(path, path.relative_to(source).as_posix())
        archive.writestr("GIT_SHA", f"{commit} {'dirty' if dirty else 'clean'}\n")


def zip_upload(folder: Path) -> Path:
    """One file to upload: Kaggle unpacks it and keeps the folders, which loose files would lose."""
    target = folder.with_suffix(".zip")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(folder).as_posix())
    return target


def build(processed: Path, out: Path = OUT) -> int:
    """Returns the total size in bytes."""
    for name in ("flows/flows_stats.json", "logs/logs_stats.json"):
        stats = processed / name
        if not stats.is_file():
            raise SystemExit(f"missing {stats}: run `make ml-prepare` first")
        if read_json(stats)["dry_run"]:
            raise SystemExit(f"{stats} is from a dry run: run `make ml-prepare` without DRY_RUN")
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    zip_code(out / "code.zip")
    (out / "requirements-kaggle.txt").write_text(
        export_requirements(), encoding="utf-8", newline="\n"
    )
    for part in ("flows", "logs"):
        shutil.copytree(processed / part, out / "data" / "processed" / part)
    for notebook in sorted(NOTEBOOKS.glob("*.ipynb")):
        shutil.copyfile(notebook, out / notebook.name)
    return sum(p.stat().st_size for p in out.rglob("*") if p.is_file())


def main() -> int:
    config.setup_logging()
    total = build(Path("data/processed"))
    target = zip_upload(OUT)
    print(f"{OUT}: {total / 1024**2:.1f} MiB")
    print(f"upload {target}: {target.stat().st_size / 1024**2:.1f} MiB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
