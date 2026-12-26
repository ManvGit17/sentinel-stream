"""The correlator memory measurement: parsing, the live-data rule and the limit rules."""

from __future__ import annotations

from pathlib import Path

import pytest

from eval.correlation import memory

MIB = 1024 * 1024
METRICS = """\
# HELP jvm_memory_used_bytes The amount of used memory
# TYPE jvm_memory_used_bytes gauge
jvm_memory_used_bytes{area="heap",id="Eden Space"} 1000.0
jvm_memory_used_bytes{area="heap",id="Tenured Gen"} 5000.0
jvm_memory_used_bytes{area="nonheap",id="Metaspace"} 700.0
jvm_memory_committed_bytes{area="heap",id="Eden Space"} 2000.0
jvm_memory_committed_bytes{area="heap",id="Tenured Gen"} 6000.0
jvm_memory_committed_bytes{area="nonheap",id="Metaspace"} 800.0
jvm_gc_live_data_size_bytes 4500.0
jvm_buffer_memory_used_bytes{id="direct"} 300.0
jvm_buffer_memory_used_bytes{id="mapped"} 9.0
jvm_gc_pause_seconds_count{action="end of minor GC",cause="Allocation Failure",gc="Copy"} 4
jvm_gc_pause_seconds_count{action="end of major GC",cause="x",gc="MarkSweepCompact"} 2
jvm_gc_pause_seconds_sum{action="end of minor GC",cause="Allocation Failure",gc="Copy"} 0.5
jvm_gc_pause_seconds_sum{action="end of major GC",cause="x",gc="MarkSweepCompact"} 0.25
correlator_evicted_incidents_total 3.0
"""


def test_the_jvm_metrics_are_read() -> None:
    jvm = memory.parse_metrics(METRICS)
    assert (jvm.heap_used, jvm.heap_committed, jvm.old_used) == (6000.0, 8000.0, 5000.0)
    assert (jvm.nonheap_used, jvm.direct, jvm.live_data) == (700.0, 300.0, 4500.0)
    assert (jvm.gc_pause_s, jvm.major_gcs, jvm.evicted, jvm.merges) == (0.75, 2.0, 3.0, 0.0)


def test_the_g1_old_generation_is_found_too() -> None:
    text = METRICS.replace("Tenured Gen", "G1 Old Gen")
    assert memory.parse_metrics(text).old_used == 5000.0


def test_missing_jvm_metrics_stop_the_run() -> None:
    with pytest.raises(memory.MissingMetrics, match="jvm_gc_live_data_size_bytes"):
        memory.parse_metrics(METRICS.replace("jvm_gc_live_data_size_bytes 4500.0\n", ""))


def test_the_cgroup_files_are_read() -> None:
    assert memory.parse_cgroup("1048576\n2097152\n") == (1048576, 2097152)


def sample(at: float, pause: float, live: float, old: float) -> memory.Sample:
    jvm = memory.Jvm(old, old, old, 1.0, 1.0, live, pause, 0.0, 0.0, 0.0)
    return memory.Sample(at, 100, 200, jvm)


def test_a_stage_reports_the_share_of_time_spent_pausing() -> None:
    stage = memory.summarise("x", [sample(0, 1.0, 0, 10), sample(100, 7.0, 0, 30)])
    assert stage["gc_pause_share"] == 0.06 and stage["seconds"] == 100
    assert (stage["min_old_used_bytes"], stage["max_old_used_bytes"]) == (10, 30)


def test_live_data_is_the_most_that_survived_a_full_collection() -> None:
    stages = [
        {"stage": "a", "max_live_data_bytes": 40, "min_old_used_bytes": 1},
        {"stage": "quiet", "max_live_data_bytes": 30, "min_old_used_bytes": 2},
    ]
    assert memory.live_data_bytes(stages)[0] == 40


def test_without_a_full_collection_the_old_generation_low_stands_in() -> None:
    stages = [
        {"stage": "a", "max_live_data_bytes": 0, "min_old_used_bytes": 50},
        {"stage": "quiet", "max_live_data_bytes": 0, "min_old_used_bytes": 20},
    ]
    live, how = memory.live_data_bytes(stages)
    assert live == 20 and "no old-generation collection" in how


@pytest.mark.parametrize(("live", "heap"), [(10, 256), (128, 256), (129, 320), (200, 448)])
def test_the_heap_is_twice_the_live_data_rounded_up(live: int, heap: int) -> None:
    assert memory.heap_mib(live * MIB) == heap


@pytest.mark.parametrize(("peak", "limit"), [(512, 640), (500, 640), (520, 704)])
def test_the_limit_is_the_peak_plus_a_quarter_rounded_up(peak: int, limit: int) -> None:
    assert memory.limit_mib(peak * MIB) == limit


def test_the_replay_does_not_inherit_the_outer_make_arguments(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # `make correlator-memory ARGS=...` passes ARGS down to any make started below it.
    commands: list[list[str]] = []
    monkeypatch.setattr(memory, "run", lambda command: commands.append(list(command)))
    monkeypatch.setattr(memory, "drain", dict)
    memory.replay(tmp_path)
    assert "ARGS=" in commands[0] and commands[0][:2] == ["make", "replay-hour"]
