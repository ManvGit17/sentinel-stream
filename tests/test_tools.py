import tarfile
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from eval.ingest.check_ingest import out_of_order_share
from scripts.fetch_data import extract, is_unsafe_member


@pytest.mark.parametrize("name", ["/etc/passwd", "../x", "a/../../x", "C:\\x", "\\x", "a\\..\\x"])
def test_unsafe_archive_paths(name: str) -> None:
    assert is_unsafe_member(name)


def test_extract_zip_and_reject_traversal(tmp_path: Path) -> None:
    good, bad = tmp_path / "good.zip", tmp_path / "bad.zip"
    with zipfile.ZipFile(good, "w") as zf:
        zf.writestr("a.csv", "x")
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("../evil", "x")
    assert extract(good, tmp_path / "out") == ["a.csv"]
    with pytest.raises(SystemExit):
        extract(bad, tmp_path / "out")
    assert not (tmp_path / "evil").exists()


def test_extract_tar(tmp_path: Path) -> None:
    source = tmp_path / "s.log"
    source.write_text("x", encoding="utf-8")
    with tarfile.open(tmp_path / "s.tar.gz", "w:gz") as tf:
        tf.add(source, arcname="s.log")
    assert extract(tmp_path / "s.tar.gz", tmp_path / "out") == ["s.log"]


def test_out_of_order_share_is_per_partition() -> None:
    t = datetime(2026, 1, 1, tzinfo=UTC)
    second = timedelta(seconds=1)
    assert out_of_order_share({0: [t, t + 2 * second, t + second], 1: [t]}) == 0.25
