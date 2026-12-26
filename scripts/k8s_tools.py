"""Download pinned kind, Helm and kubectl into .tools/bin (`make k8s-tools`). Nothing system-wide.

Each file comes from the project's official release host and must match the SHA-256 checksum
published next to it; a mismatch stops the install and nothing is written. A binary that already
matches its recorded checksum is left alone. Run it with `python -I`: it reads downloaded files.
"""

from __future__ import annotations

import hashlib
import io
import platform
import sys
import tarfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / ".tools" / "bin"

KIND_VERSION = "v0.33.0"
HELM_VERSION = "v4.3.3"
KUBECTL_VERSION = "v1.36.4"  # the cluster's version (deploy/kind/cluster.yaml)
TIMEOUT_S = 300


@dataclass(frozen=True)
class Tool:
    name: str
    version: str
    url: str
    checksum_url: str
    member: str | None = None  # path inside an archive; None when the file is the binary


def target(system: str | None = None, machine: str | None = None) -> tuple[str, str]:
    """(os, arch) as the release files spell them."""
    os_name = (system or platform.system()).lower()
    arch = {"amd64": "amd64", "x86_64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(
        (machine or platform.machine()).lower()
    )
    if os_name not in ("windows", "linux", "darwin") or arch is None:
        raise SystemExit(f"no pinned tools for {os_name}/{machine or platform.machine()}")
    return os_name, arch


def tools(os_name: str, arch: str) -> list[Tool]:
    exe = ".exe" if os_name == "windows" else ""
    kind = f"https://github.com/kubernetes-sigs/kind/releases/download/{KIND_VERSION}"
    kind_file = f"kind-{os_name}-{arch}"
    archive = "zip" if os_name == "windows" else "tar.gz"
    helm = f"https://get.helm.sh/helm-{HELM_VERSION}-{os_name}-{arch}.{archive}"
    kubectl = f"https://dl.k8s.io/release/{KUBECTL_VERSION}/bin/{os_name}/{arch}/kubectl{exe}"
    return [
        Tool("kind", KIND_VERSION, f"{kind}/{kind_file}", f"{kind}/{kind_file}.sha256sum"),
        Tool("helm", HELM_VERSION, helm, f"{helm}.sha256sum", f"{os_name}-{arch}/helm{exe}"),
        Tool("kubectl", KUBECTL_VERSION, kubectl, f"{kubectl}.sha256"),
    ]


def published_sha256(text: str) -> str:
    """The digest from a checksum file: `<hex>` or `<hex>  <file name>`."""
    digest = text.split()[0].lower() if text.split() else ""
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise SystemExit("the checksum file does not hold a SHA-256 digest")
    return digest


def verify(data: bytes, expected: str, name: str) -> None:
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise SystemExit(f"{name}: SHA-256 mismatch (got {actual}, published {expected}); refused")


def extract(data: bytes, member: str) -> bytes:
    """One named file out of an archive held in memory; nothing else is unpacked."""
    if member.endswith(".exe"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return archive.read(member)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        handle = archive.extractfile(member)
        if handle is None:
            raise SystemExit(f"{member} is not a file in the archive")
        return handle.read()


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "python-urllib"})  # noqa: S310
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310
        body: bytes = response.read()
    return body


def path_of(name: str) -> Path:
    """Where the pinned binary is, for the other scripts."""
    exe = ".exe" if platform.system() == "Windows" else ""
    return BIN / f"{name}{exe}"


def install(tool: Tool) -> str:
    destination = path_of(tool.name)
    stamp = BIN / f"{tool.name}.installed"
    if destination.exists() and stamp.exists():
        version, _, digest = stamp.read_text(encoding="utf-8").strip().partition(" ")
        if (
            version == tool.version
            and hashlib.sha256(destination.read_bytes()).hexdigest() == digest
        ):
            return "already installed"
    expected = published_sha256(fetch(tool.checksum_url).decode("ascii"))
    data = fetch(tool.url)
    verify(data, expected, tool.name)
    binary = extract(data, tool.member) if tool.member else data
    BIN.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(binary)
    destination.chmod(0o755)
    stamp.write_text(f"{tool.version} {hashlib.sha256(binary).hexdigest()}\n", encoding="utf-8")
    return f"installed, checksum verified ({expected[:12]}…)"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    for tool in tools(*target()):
        print(f"{tool.name} {tool.version}: {install(tool)}")
    print(f"in {BIN.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
