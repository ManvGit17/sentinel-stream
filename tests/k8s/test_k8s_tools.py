"""The pinned downloads: which files, and that a wrong checksum is refused."""

from __future__ import annotations

import hashlib
import io
import tarfile

import pytest

from scripts import k8s_tools


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [("Windows", "AMD64", ("windows", "amd64")), ("Linux", "aarch64", ("linux", "arm64"))],
)
def test_target_names(system: str, machine: str, expected: tuple[str, str]) -> None:
    assert k8s_tools.target(system, machine) == expected


def test_every_tool_comes_from_its_official_host_over_https() -> None:
    hosts = {tool.url.split("/")[2] for tool in k8s_tools.tools("linux", "amd64")}
    assert hosts == {"github.com", "get.helm.sh", "dl.k8s.io"}
    for tool in k8s_tools.tools("windows", "amd64"):
        assert tool.url.startswith("https://") and tool.checksum_url.startswith(tool.url)
        assert tool.version in tool.url


def test_a_wrong_checksum_is_refused() -> None:
    digest = hashlib.sha256(b"good").hexdigest()
    assert k8s_tools.published_sha256(f"{digest}  kind-linux-amd64\n") == digest
    k8s_tools.verify(b"good", digest, "kind")
    with pytest.raises(SystemExit, match="mismatch"):
        k8s_tools.verify(b"bad", digest, "kind")
    with pytest.raises(SystemExit, match="SHA-256"):
        k8s_tools.published_sha256("<html>not found</html>")


def test_extract_reads_one_member() -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("linux-amd64/helm")
        info.size = 4
        archive.addfile(info, io.BytesIO(b"helm"))
    assert k8s_tools.extract(buffer.getvalue(), "linux-amd64/helm") == b"helm"
