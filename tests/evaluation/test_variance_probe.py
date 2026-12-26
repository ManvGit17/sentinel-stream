"""The arithmetic of the flow scorer's speed sampler."""

from __future__ import annotations

from eval.load import variance_probe


def test_a_batch_is_split_into_its_parts() -> None:
    first = dict.fromkeys(variance_probe.SERIES, 0.0)
    last = first | {
        "events": 640.0,
        "alerts": 64.0,
        "batches": 10.0,
        "batch_messages": 640.0,
        "processing_s": 1.5,
        "handler_s": 0.5,
        "onnx_s": 0.1,
        "shap_s": 0.2,
        "shap_batches": 5.0,
        "cpu_s": 6.0,
    }
    found = variance_probe.breakdown(first, last, 2.0)
    assert found["events_per_s"] == 320
    assert found["batch_mean"] == 64
    assert found["cpu_cores"] == 3
    assert found["share_of_batches_with_shap"] == 0.5
    assert found["ms_per_batch"] == {
        "decode and contract check": 100.0,
        "ONNX": 10.0,
        "SHAP": 20.0,
        "rest of the handler": 20.0,
        "outside processing (poll, commit)": 50.0,
    }


def test_the_host_counters_are_read_from_typeperf_csv() -> None:
    text = (
        '"(PDH-CSV 4.0)","\\\\HOST\\performance","\\\\HOST\\time"\n'
        '"12/25/2026 13:00:01.000","101.94","89.51"\n'
        '"12/25/2026 13:00:06.000"," "," "\n'
        "Exiting, please wait...\n"
    )
    assert variance_probe.host_samples(text) == [[101.9, 89.5]]
