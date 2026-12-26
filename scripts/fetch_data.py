"""Download, verify and unpack the datasets into data/raw/ (git-ignored).

  make data        # runs: python -I scripts/fetch_data.py                (--only datasets)
  make rag-data    # runs: python -I scripts/fetch_data.py --only rag     (knowledge-base sources)

Standard library only, and run with -I: it reads downloaded files, so nothing from the current
directory may end up on sys.path. Nothing from the archives is ever executed.

Citations:
- CIC-IDS2017, corrected: Engelen, Rimmer, Joosen, "Troubleshooting an Intrusion Detection
  Dataset: the CICIDS2017 Case Study", IEEE SPW 2021. Original dataset: UNB CIC.
- Loghub (CC-BY-4.0): Zhu et al., "Loghub: A Large Collection of System Log Datasets for
  AI-driven Log Analytics", ISSRE 2023. Zenodo record 8196385.
- MITRE ATT&CK (Enterprise, STIX 2.1): (c) The MITRE Corporation, used under the ATT&CK terms
  of use.
- SigmaHQ rules (Detection Rule License). CISA Known Exploited Vulnerabilities catalogue (CC0).
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import tarfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
CHUNK = 1024 * 1024


@dataclass(frozen=True)
class Dataset:
    name: str
    url: str
    filename: str
    folder: str  # under data/raw/
    approx_mb: int
    md5: str | None = None
    sha256: str | None = None
    unpack: bool = True  # False for plain files that are used as downloaded


DATASETS = (
    Dataset(
        name="CIC-IDS2017 (corrected)",
        url=(
            "https://intrusion-detection.distrinet-research.be/CNS2022/Datasets/"
            "CICIDS2017_improved.zip"
        ),
        filename="CICIDS2017_improved.zip",
        folder="cicids2017",
        approx_mb=328,
        sha256="97fdb91d339e2d8cf5627f981b831e5e7e400b981c58181c451a38fd03c48883",
    ),
    Dataset(
        name="Loghub BGL",
        url="https://zenodo.org/records/8196385/files/BGL.zip?download=1",
        filename="BGL.zip",
        folder="loghub/bgl",
        approx_mb=57,
        md5="4452953c470f2d95fcb32d5f6e733f7a",
    ),
    Dataset(
        name="Loghub OpenSSH",
        url="https://zenodo.org/records/8196385/files/SSH.tar.gz?download=1",
        filename="SSH.tar.gz",
        folder="loghub/ssh",
        approx_mb=4,
        md5="a44e40b4348697dabf2bba56885e0a38",
    ),
)

KEV_COMMIT = "cbb262cd85b256a90e9f7a5069b80e313d6bdeb5"  # cisagov/kev-data, 2026-12-22

RAG_SOURCES = (
    Dataset(
        name="MITRE ATT&CK Enterprise STIX v20.2",
        url=(
            "https://raw.githubusercontent.com/mitre-attack/attack-stix-data/v20.2/"
            "enterprise-attack/enterprise-attack-20.2.json"
        ),
        filename="enterprise-attack-20.2.json",
        folder="rag/attack",
        approx_mb=56,
        sha256="3c1241303e9bac247574e1754c37cb0c21358b322fa95e6475c454c279b0a577",
        unpack=False,
    ),
    Dataset(
        name="SigmaHQ rules r2026-07-01 (sigma_core)",
        url="https://github.com/SigmaHQ/sigma/releases/download/r2026-07-01/sigma_core.zip",
        filename="sigma_core.zip",
        folder="rag/sigma",
        approx_mb=2,
        sha256="45ccbd62cbf0d7ccca6f44eaa010f86bb24f082b5411c5e22c71907e7770ee46",
    ),
    Dataset(
        name="CISA Known Exploited Vulnerabilities",
        url=(
            f"https://raw.githubusercontent.com/cisagov/kev-data/{KEV_COMMIT}/"
            "known_exploited_vulnerabilities.json"
        ),
        filename="known_exploited_vulnerabilities.json",
        folder="rag/kev",
        approx_mb=2,
        sha256="2c17d8620652379dd0c5bbf42700ec7ab6176e190d50008ec1ad0a8393dc9e5c",
        unpack=False,
    ),
)

GROUPS = {"datasets": DATASETS, "rag": RAG_SOURCES}


def is_unsafe_member(name: str) -> bool:
    """True for archive member paths that could escape the extraction folder."""
    posix, windows = PurePosixPath(name), PureWindowsPath(name)
    return (
        posix.is_absolute()
        or bool(windows.drive)
        or bool(windows.root)
        or ".." in posix.parts
        or ".." in windows.parts
    )


def file_hash(path: Path, algorithm: str) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, algorithm).hexdigest()


def download(url: str, target: Path) -> None:
    if not url.startswith("https://"):
        raise ValueError(f"refusing non-https URL: {url}")
    part = target.with_name(target.name + ".part")
    with urllib.request.urlopen(url, timeout=120) as response, part.open("wb") as out:  # noqa: S310
        expected = int(response.headers.get("Content-Length") or 0)
        shutil.copyfileobj(response, out, CHUNK)
    if expected and part.stat().st_size != expected:
        raise SystemExit(f"{target.name}: got {part.stat().st_size} bytes, expected {expected}")
    part.replace(target)


def verify(dataset: Dataset, path: Path) -> None:
    for algorithm, expected in (("md5", dataset.md5), ("sha256", dataset.sha256)):
        if expected and (actual := file_hash(path, algorithm)) != expected:
            raise SystemExit(f"{path.name}: {algorithm} is {actual}, expected {expected}")
    print(f"  bytes={path.stat().st_size} sha256={file_hash(path, 'sha256')}")


def extract(archive: Path, destination: Path) -> list[str]:
    """Unpack a .zip or .tar.gz after checking every member path. Returns the member names."""
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as zf:
            names = zf.namelist()
            _reject_unsafe(names)
            zf.extractall(destination)  # noqa: S202 - members checked above
        return names
    with tarfile.open(archive) as tf:
        names = tf.getnames()
        _reject_unsafe(names)
        tf.extractall(destination, filter="data")
    return names


def _reject_unsafe(names: list[str]) -> None:
    for name in names:
        if is_unsafe_member(name):
            raise SystemExit(f"unsafe path in archive: {name!r}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download and verify data into data/raw/.")
    parser.add_argument("--only", choices=sorted(GROUPS), default="datasets")
    args = parser.parse_args(argv)
    for dataset in GROUPS[args.only]:
        folder = RAW / dataset.folder
        folder.mkdir(parents=True, exist_ok=True)
        archive = folder / dataset.filename
        print(f"{dataset.name} (about {dataset.approx_mb} MB)", flush=True)
        if not archive.exists():
            print(f"  downloading {dataset.url}", flush=True)
            download(dataset.url, archive)
        verify(dataset, archive)
        if dataset.unpack:
            names = extract(archive, folder)
            if len(names) > 20:
                print(f"  extracted {len(names)} entries", flush=True)
            else:
                for name in names:
                    print(f"  extracted {name}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
